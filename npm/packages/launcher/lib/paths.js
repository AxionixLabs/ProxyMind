import os from "node:os";
import path from "node:path";

function stateHome() {
  return path.resolve(
    process.env.PIKA_STATE_HOME ||
    process.env.PIKA_HOME ||
    path.join(os.homedir(), ".pika")
  );
}

function versionPath() {
  return path.join(stateHome(), "version.json");
}

export {
  stateHome,
  versionPath
};
