import { readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const manifest = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
const [command] = Object.keys(manifest.bin);
const prefix = command.toUpperCase();

function stateHome() {
  return path.resolve(
    process.env[`${prefix}_STATE_HOME`] ||
    process.env[`${prefix}_HOME`] ||
    path.join(os.homedir(), `.${command}`)
  );
}

function versionPath() {
  return path.join(stateHome(), "version.json");
}

export {
  command,
  manifest,
  prefix,
  stateHome,
  versionPath
};
