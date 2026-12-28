import os from "node:os";
import path from "node:path";

function stateHome() {
  return path.resolve(
    process.env.MIND_STATE_HOME ||
    process.env.MIND_HOME ||
    path.join(os.homedir(), ".mind")
  );
}

function versionPath() {
  return path.join(stateHome(), "version.json");
}

export {
  stateHome,
  versionPath
};
