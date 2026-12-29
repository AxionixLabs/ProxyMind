#!/usr/bin/env node

import { cpSync, existsSync, mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { syncProduct } from "./product.js";
import { checkBundleLayout, checkRuntimeLayout } from "./require-runtime.js";

const workspaceRoot = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const sourceApplications = path.join(path.dirname(workspaceRoot), "artifacts", "client");
const product = syncProduct();
const bundle = `${product.name}.app`;
const launcher = `${product.command}.bat`;

const syncTargets = [
  {
    platform: "win32",
    entries: [
      [product.engine, product.engine],
      [launcher, launcher]
    ]
  },
  {
    platform: "darwin",
    // npm 不保留应用资源的 macOS 签名扩展属性，仅分发 CLI 所需目录。
    entries: [[path.join(bundle, "Contents", "MacOS"), product.engine]]
  }
];

let synced = 0;
for (const { platform, entries } of syncTargets) {
  if (process.argv.includes("--current") && platform !== process.platform) continue;
  const sources = entries.map(([source, target]) => [path.join(sourceApplications, source), target]);
  const missing = sources.filter(([source]) => !existsSync(source));
  if (missing.length) {
    for (const [source] of missing) {
      console.warn(`Skipped ${platform}: source not found: ${source}`);
    }
    continue;
  }

  if (platform === "darwin") checkBundleLayout(path.join(sourceApplications, bundle));
  checkRuntimeLayout(sources[0][0], platform);
  const destination = path.join(workspaceRoot, "packages", `runtime-${platform}`, "applications");
  rmSync(destination, { recursive: true, force: true });
  mkdirSync(destination, { recursive: true });
  for (const [source, target] of sources) {
    const output = path.join(destination, target);
    const finderLauncher = path.join(source, `${product.command}.sh`);
    cpSync(source, output, { recursive: true, filter: file => platform !== "darwin" || file !== finderLauncher });
    console.log(`Synced ${platform}: ${source} -> ${output}`);
  }
  synced += 1;
}

if (synced === 0) {
  console.error("No platform applications were synced.");
  process.exit(1);
}
