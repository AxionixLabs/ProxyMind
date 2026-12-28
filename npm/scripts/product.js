import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const descriptions = {
  mind: "command line launcher.",
  "mind-win32": "Windows runtime package.",
  "mind-darwin": "macOS runtime package."
};

// 仅发布工作区读取 Python 元数据，已安装的启动器只依赖自己的 package.json。
export function syncProduct(checkOnly = false) {
  const { name, version } = JSON.parse(execFileSync("python", [
    "-c",
    "import json; from metadata import const; print(json.dumps(dict(name=const.APP_DESC, version=const.APP_VERSION)))"
  ], { cwd: path.dirname(root), encoding: "utf8" }));
  for (const [directory, description] of Object.entries(descriptions)) {
    const file = path.join(root, "packages", directory, "package.json");
    const source = readFileSync(file, "utf8");
    const pkg = JSON.parse(source);
    pkg.version = version;
    pkg.description = `${name} ${description}`;
    if (directory === "mind") {
      pkg.displayName = name;
      for (const platform of ["win32", "darwin"]) {
        pkg.optionalDependencies[`@craftline/mind-${platform}`] = version;
      }
    }
    const next = JSON.stringify(pkg, null, 2) + "\n";
    if (next === source) continue;
    if (checkOnly) throw new Error(`Stale product metadata: ${file}. Run npm run sync:product.`);
    writeFileSync(file, next);
  }
  return name;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  syncProduct(process.argv.includes("--check"));
}
