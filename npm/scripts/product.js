import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const { workspaces } = JSON.parse(readFileSync(path.join(root, "package.json"), "utf8"));

// 仅发布工作区读取 Python 元数据，已安装的启动器只依赖自己的 package.json。
export function syncProduct(checkOnly = false) {
  const product = JSON.parse(execFileSync("python", [
    "-c",
    "import json; from metadata import const; print(json.dumps(dict(" +
      "name=const.APP_DESC, version=const.APP_VERSION, command=const.APP_NAME, " +
      "engine=const.WINDOWS_ENGINE, structure=const.STRUCTURE, workspace=const.WORKSPACE_DIRECTORY, " +
      "service=const.TOOL_SERVICE_COMPONENT)))"
  ], { cwd: path.dirname(root), encoding: "utf8" }));
  for (const directory of workspaces) {
    const file = path.join(root, directory, "package.json");
    const source = readFileSync(file, "utf8");
    const pkg = JSON.parse(source);
    pkg.version = product.version;
    if (directory === "packages/launcher") {
      for (const platform of ["win32", "darwin"]) {
        pkg.optionalDependencies[`${pkg.name}-${platform}`] = product.version;
      }
    }
    const next = JSON.stringify(pkg, null, 2) + "\n";
    if (next === source) continue;
    if (checkOnly) throw new Error(`Stale product metadata: ${file}. Run npm run sync:product.`);
    writeFileSync(file, next);
  }
  return product;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  syncProduct(process.argv.includes("--check"));
}
