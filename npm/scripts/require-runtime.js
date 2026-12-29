#!/usr/bin/env node

import { lstatSync, readdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { syncProduct } from "./product.js";

// 按平台限定复制和发布的顶层条目，避免把本地工作文件或历史报告带入发布包。
function checkEntries(root, allowed) {
  for (const entry of readdirSync(root)) {
    if (!allowed.includes(entry)) {
      throw new Error(`Unexpected application entry: ${path.join(root, entry)}. Rebuild before publishing.`);
    }
  }
}

export function checkBundleLayout(root) {
  checkEntries(root, ["Contents"]);
  checkEntries(path.join(root, "Contents"), ["Info.plist", "MacOS", "Resources", "Frameworks", "_CodeSignature"]);
}

export function checkRuntimeLayout(runtime, platform) {
  const windows = platform === "win32";
  const supports = path.join(runtime, "schematic", "supports");
  if (lstatSync(supports, { throwIfNoEntry: false })) {
    throw new Error(`External tools must not be bundled: ${supports}. Rebuild before publishing.`);
  }
  const installer = path.join(runtime, windows ? "zyra.exe" : "zyra");
  const binary = lstatSync(installer, { throwIfNoEntry: false });
  if (!binary?.isFile() || binary.size === 0) {
    throw new Error(`Expected the runtime installer: ${installer}. Rebuild before publishing.`);
  }
  const kernel = path.join(runtime, "schematic", "kernel");
  const notices = ["kernel.LICENSE", "kernel.NOTICE"];
  if (!lstatSync(kernel, { throwIfNoEntry: false })?.isDirectory() ||
      readdirSync(kernel).length !== notices.length ||
      !notices.every(name => {
        const file = lstatSync(path.join(kernel, name), { throwIfNoEntry: false });
        return file?.isFile() && file.size > 0;
      })) {
    throw new Error(`Expected only kernel license and notice: ${kernel}. Rebuild before publishing.`);
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const product = syncProduct(true);
  const root = "applications";
  const runtime = path.join(root, product.engine);
  const windows = process.argv[2] === "win32";
  if (!windows && process.argv[2] !== "darwin") throw new Error("Unsupported runtime platform");
  const files = windows
    ? [path.join(runtime, `${product.command}.exe`), path.join(root, `${product.command}.bat`)]
    : [path.join(runtime, product.command)];
  for (const file of files) {
    if (!lstatSync(file, { throwIfNoEntry: false })?.isFile()) {
      throw new Error(`Required runtime file not found: ${file}`);
    }
  }
  checkEntries(root, windows ? [product.engine, `${product.command}.bat`] : [product.engine]);
  checkRuntimeLayout(runtime, process.argv[2]);
}
