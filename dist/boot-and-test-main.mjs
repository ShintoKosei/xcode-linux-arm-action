import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, "..");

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
  const block = `${key}<<${delimiter}\n${value}\n${delimiter}\n`;
  try {
    fs.appendFileSync(stateFile, block, "utf8");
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

function seedScrubManifest(workDir, manifestPath) {
  let state = { work_dirs: [], mount_points: [], scrub_paths: [], pids: [], pgids: [] };
  try {
    if (fs.existsSync(manifestPath)) {
      const parsed = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
      if (parsed && typeof parsed === "object") {
        state = {
          work_dirs: Array.isArray(parsed.work_dirs) ? parsed.work_dirs : [],
          mount_points: Array.isArray(parsed.mount_points) ? parsed.mount_points : [],
          scrub_paths: Array.isArray(parsed.scrub_paths) ? parsed.scrub_paths : [],
          pids: Array.isArray(parsed.pids) ? parsed.pids : [],
          pgids: Array.isArray(parsed.pgids) ? parsed.pgids : [],
        };
      }
    }
  } catch {
    // Re-initialize malformed manifest.
  }

  if (workDir && !state.work_dirs.includes(workDir)) {
    state.work_dirs.push(workDir);
  }

  try {
    fs.mkdirSync(path.dirname(manifestPath), { recursive: true });
    fs.writeFileSync(manifestPath, JSON.stringify(state, null, 2), "utf8");
  } catch {
    // Best-effort manifest creation.
  }
}

function resolvePythonBinary() {
  const candidates =
    process.platform === "win32"
      ? ["python", "python3", "py"]
      : ["python3", "python"];

  for (const candidate of candidates) {
    const args = candidate === "py" ? ["-3", "--version"] : ["--version"];
    const probe = spawnSync(candidate, args, { stdio: "ignore" });
    if (!probe.error && probe.status === 0) {
      return candidate === "py" ? { bin: "py", prefix: ["-3"] } : { bin: candidate, prefix: [] };
    }
  }
  throw new Error("Python 3 interpreter not found on PATH (tried python3 and python).");
}

function main() {
  const workDir = getInput("work-dir", "/tmp/idroid-work");
  const manifestPath = resolveManifestPath();

  appendGithubState("WORK_DIR", workDir);
  appendGithubState("SCRUB_MANIFEST", manifestPath);
  seedScrubManifest(workDir, manifestPath);

  const python = resolvePythonBinary();
  const env = { ...process.env };
  env.XCODE_LINUX_ARM_ACTION_ROOT = REPO_ROOT;
  env.XCODE_ACTION_SCRUB_MANIFEST = manifestPath;
  env.PYTHONPATH = env.PYTHONPATH
    ? `${REPO_ROOT}${path.delimiter}${env.PYTHONPATH}`
    : REPO_ROOT;

  const child = spawn(
    python.bin,
    [...python.prefix, "-m", "src.runtime_testing", "boot-and-test"],
    {
      cwd: process.cwd(),
      env,
      stdio: "inherit",
    }
  );

  const forwardSignal = (signal) => {
    try {
      child.kill(signal);
    } catch {
      // Child may already have exited.
    }
  };

  process.on("SIGINT", () => forwardSignal("SIGINT"));
  process.on("SIGTERM", () => forwardSignal("SIGTERM"));

  child.on("error", (err) => {
    console.error(`[xcode-linux-arm-action/boot-and-test] Failed to launch Python runtime: ${err.message}`);
    process.exit(1);
  });

  child.on("close", (code, signal) => {
    if (signal) {
      console.error(`[xcode-linux-arm-action/boot-and-test] Terminated by signal ${signal}`);
      process.exit(128);
    }
    process.exit(code ?? 1);
  });
}

main();
