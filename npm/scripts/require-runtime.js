#!/usr/bin/env node

import { lstatSync, readdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { syncProduct } from "./product.js";

// 只允许构建生成的空目录，避免把本地工作文件或历史报告带入发布包。
export function checkRuntimeLayout(structure, platform, { workspace, service, engine }) {
  const windows = platform === "win32";
  const supports = path.join(path.dirname(structure), windows ? engine : "MacOS", "schematic", "supports",
    windows ? "windows" : "macos");
  const optional = path.join(supports, service + (windows ? ".dist" : ".app"));
  if (lstatSync(optional, { throwIfNoEntry: false })) {
    throw new Error(`Optional service must not be bundled: ${optional}. Rebuild before publishing.`);
  }
  const child = path.join(structure, workspace);
  if (!lstatSync(structure).isDirectory() ||
      readdirSync(structure).length !== 1 ||
      !lstatSync(child, { throwIfNoEntry: false })?.isDirectory() ||
      readdirSync(child).length !== 0) {
    throw new Error(`Expected only an empty ${workspace} directory in ${structure}. Rebuild before publishing.`);
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const product = syncProduct(true);
  const root = "applications";
  const mac = path.join(root, "Client.app", "Contents");
  const windows = process.argv[2] === "win32";
  if (!windows && process.argv[2] !== "darwin") throw new Error("Unsupported runtime platform");
  const files = windows
    ? [path.join(root, product.engine, `${product.command}.exe`), path.join(root, `${product.command}.bat`)]
    : [path.join(mac, "MacOS", product.command)];
  for (const file of files) {
    if (!lstatSync(file, { throwIfNoEntry: false })?.isFile()) {
      throw new Error(`Required runtime file not found: ${file}`);
    }
  }
  checkRuntimeLayout(path.join(windows ? root : mac, product.structure), process.argv[2], product);
}
