import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function getInput(name, defaultValue = "") {
  const upperHyphen = `INPUT_${name.toUpperCase()}`;
  const upperUnderscore = `INPUT_${name.toUpperCase().replace(/-/g, "_")}`;
  const raw = process.env[upperUnderscore] ?? process.env[upperHyphen];
  if (raw === undefined || raw === "") {
    return defaultValue;
  }
  return raw.trim();
}

function appendGithubState(key, value) {
  const stateFile = process.env.GITHUB_STATE;
  if (!stateFile) {
    return;
  }
  const delimiter = `EOF_${process.pid}_${Date.now()}`;
  try {
    fs.appendFileSync(stateFile, `${key}<<${delimiter}\n${value}\n${delimiter}\n`, "utf8");
  } catch {
    // Best-effort state persistence.
  }
}

function resolveManifestPath() {
  if (process.env.XCODE_ACTION_SCRUB_MANIFEST) {
    return process.env.XCODE_ACTION_SCRUB_MANIFEST;
  }
  const baseDir = process.env.RUNNER_TEMP || os.tmpdir();
  return path.join(baseDir, ".xcode-linux-arm-scrub.json");
}

function main() {
  const accept = getInput("accept-apple-license", "false").toLowerCase();
  if (accept !== "true") {
    console.error(
      "ERROR: 'accept-apple-license' must be set to 'true' before staging Apple Xcode software.\n" +
        "  Apple Xcode SLA: https://www.apple.com/legal/sla/docs/xcode.pdf"
    );
    process.exit(1);
  }

  const manifestPath = resolveManifestPath();
  let state = { work_dirs: [], mount_points: [], scrub_paths: [], pids: [], pgids: [] };
  try {
    if (fs.existsSync(manifestPath)) {
      const parsed = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
      if (parsed && typeof parsed === "object") {
        for (const key of Object.keys(state)) {
          if (Array.isArray(parsed[key])) {
            state[key] = parsed[key];
          }
        }
      }
    }
  } catch {
    // Re-initialize a malformed manifest.
  }

  const workspaceBase = process.env.GITHUB_WORKSPACE || process.cwd();
  const extra = getInput("scrub-paths", "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map((p) => (path.isAbsolute(p) ? p : path.resolve(workspaceBase, p)));
  for (const p of extra) {
    if (!state.scrub_paths.includes(p)) {
      state.scrub_paths.push(p);
    }
  }

  try {
    fs.mkdirSync(path.dirname(manifestPath), { recursive: true });
    fs.writeFileSync(manifestPath, JSON.stringify(state, null, 2), "utf8");
  } catch {
    // Best-effort manifest creation.
  }
  appendGithubState("SCRUB_MANIFEST", manifestPath);
  if (extra.length) {
    appendGithubState("SCRUB_PATHS", extra.join("\n"));
  }
}

main();
