import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const repo = path.dirname(root);
const workspace = path.join(root, "package.json");
const { workspaces } = JSON.parse(readFileSync(workspace, "utf8"));
const platforms = ["win32", "darwin"];

function syncFile(file, source, next, checkOnly) {
  if (next === source) return;
  if (checkOnly) throw new Error(`Stale product metadata: ${file}. Run npm run sync:product.`);
  writeFileSync(file, next);
}

// 只迁移代码示例中的命令和安装标识，保留正文、链接及同名普通单词。
function exampleMigration(command, previous, product) {
  const archive = name => "./" + name.slice(1).replace("/", "-");
  const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const tokens = new Map([
    ...platforms.map(os => [`${previous.name}-${os}`, `${product.package}-${os}`]),
    [previous.name, product.package],
    [`~/.${command}`, `~/.${product.command}`],
    [`.${command}`, `.${product.command}`],
    ...["HOME", "STATE_HOME", "CLOUD_TOKEN", "NO_UPDATE_CHECK", "TUI_DISABLE_KEYBOARD_ENHANCEMENT"].map(
      key => [`${command.toUpperCase()}_${key}`, `${product.command.toUpperCase()}_${key}`]
    )
  ]);
  const identifier = new RegExp(`(?<![\\w./-])(?:${[...tokens.keys()].map(escape).join("|")})(?![\\w-])`, "g");
  const tarball = new RegExp(`${escape(archive(previous.name))}(?=-(?:(?:${platforms.join("|")})-)?(?:<版本>|\\d))`, "g");
  const binary = new RegExp(`(^[ \\t]*|\\|[ \\t]+|--(?:client)?[ \\t]+|"command":\\s*")${escape(command)}(?=\\s|"|$)`, "gm");
  return source => source.replace(/(```|`)([\s\S]*?)\1/g, (_, fence, code) => {
    const value = code
      .replace(identifier, token => tokens.get(token))
      .replace(tarball, () => archive(product.package))
      .replace(binary, (_, prefix) => prefix + product.command);
    return fence + value + fence;
  });
}

function syncDocs(previous, product, checkOnly) {
  const readme = path.join(repo, "README.md");
  const commands = Object.keys(previous.bin);
  const [command] = commands;
  if (commands.length !== 1 || !command || !previous.name.endsWith("/" + command)) {
    throw new Error("Expected the previous launcher manifest with one matching command.");
  }
  const changed = command !== product.command || previous.name !== product.package;
  const migrate = changed ? exampleMigration(command, previous, product) : null;
  const files = [readme];
  if (changed) {
    files.push(path.join(repo, "ARCHITECTURE.md"), path.join(repo, "sidecars/helix/compile.md"));
    for (const directory of ["docs", "website/docs/src/content/docs", "npm", ...workspaces.map(p => `npm/${p}`)]) {
      const folder = path.join(repo, directory);
      if (!existsSync(folder)) continue;
      for (const entry of readdirSync(folder, { withFileTypes: true })) {
        if (entry.isFile() && entry.name.endsWith(".md")) files.push(path.join(folder, entry.name));
      }
    }
  }
  for (const file of files) {
    if (!existsSync(file)) continue;
    const source = readFileSync(file, "utf8");
    let next = migrate ? migrate(source) : source;
    if (file === readme) {
      if (!next.startsWith("# ")) throw new Error("Missing product heading in README.md");
      next = next.replace(/^# [^\r\n]+/, () => `# ${product.name} · ${product.nameZh}`);
    }
    syncFile(file, source, next, checkOnly);
  }
}

// 仅发布工作区读取 Python 元数据，已安装的启动器只依赖自己的 package.json。
export function syncProduct(checkOnly = false) {
  const product = JSON.parse(execFileSync("python", [
    "-B", "-c",
    "import json; from metadata import const; print(json.dumps(dict(" +
      "name=const.APP_DESC, version=const.APP_VERSION, command=const.APP_NAME, " +
      "nameZh=const.APP_CN, scope=const.NPM_SCOPE, package=const.NPM_PACKAGE, " +
      "engine=const.WINDOWS_ENGINE)))"
  ], { cwd: repo, encoding: "utf8" }));
  if (!/^@[a-z0-9][a-z0-9._-]*$/.test(product.scope) || !/^[a-z][a-z0-9_-]{0,63}$/.test(product.command)) {
    throw new Error("Check NPM_SCOPE (@scope) and APP_NAME (lowercase CLI and Zyra client ID).");
  }
  const launcher = path.join(root, "packages/launcher/package.json");
  syncDocs(JSON.parse(readFileSync(launcher, "utf8")), product, checkOnly);
  for (const directory of ["", ...workspaces]) {
    const file = path.join(root, directory, "package.json");
    const source = readFileSync(file, "utf8");
    const pkg = JSON.parse(source);
    if (directory) pkg.version = product.version;
    if (!directory) {
      pkg.name = `${product.scope}/workspace`;
    } else if (file === launcher) {
      pkg.name = product.package;
      pkg.bin = { [product.command]: "bin/cli.js" };
      pkg.optionalDependencies = Object.fromEntries(
        platforms.map(platform => [`${pkg.name}-${platform}`, product.version])
      );
    } else {
      pkg.name = `${product.package}-${pkg.os[0]}`;
    }
    const next = JSON.stringify(pkg, null, 2) + "\n";
    syncFile(file, source, next, checkOnly);
  }
  return product;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  syncProduct(process.argv.includes("--check"));
}
