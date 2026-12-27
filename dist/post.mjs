import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function parseIdList(raw) {
  if (!raw) {
    return [];
  }
  return raw
    .split(/[\s,]+/)
    .map((token) => Number.parseInt(token.trim(), 10))
    .filter((num) => Number.isInteger(num) && num > 1);
}

function parseLineList(raw) {
  if (!raw) {
    return [];
  }
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function loadManifest(filePath, target) {
  if (!filePath || !fs.existsSync(filePath)) {
    return;
  }
  let raw;
  try {
    raw = fs.readFileSync(filePath, "utf8").trim();
  } catch {
    return;
  }
  if (!raw) {
    return;
  }
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object") {
      for (const p of parsed.work_dirs || []) {
        if (typeof p === "string" && p.trim()) target.workDirs.add(p.trim());
      }
      for (const p of parsed.mount_points || []) {
        if (typeof p === "string" && p.trim()) target.mountPoints.add(p.trim());
      }
      for (const p of parsed.scrub_paths || []) {
        if (typeof p === "string" && p.trim()) target.scrubPaths.add(p.trim());
      }
      for (const id of parsed.pids || []) {
        const n = Number.parseInt(String(id), 10);
        if (Number.isInteger(n) && n > 1) target.pids.add(n);
      }
      for (const id of parsed.pgids || []) {
        const n = Number.parseInt(String(id), 10);
        if (Number.isInteger(n) && n > 1) target.pgids.add(n);
      }
      return;
    }
  } catch {
    // Fallback to plain line-delimited scrub paths.
  }

  for (const line of parseLineList(raw)) {
    target.scrubPaths.add(line);
  }
}

function terminatePidOrGroup(id, isGroup) {
  if (!Number.isInteger(id) || id <= 1 || id === process.pid || id === process.ppid) {
    return;
  }
  if (process.platform === "win32") {
    try {
      process.kill(id);
    } catch {
      // Process already exited or inaccessible.
    }
    return;
  }

  if (isGroup) {
    try {
      process.kill(-id, "SIGKILL");
    } catch {
      // Group may already be gone; try direct PID fallback below.
    }
  }
  try {
    process.kill(id, "SIGKILL");
  } catch {
    // Process already exited.
  }
}

function scanAndKillLinuxProc(workDirs) {
  if (process.platform !== "linux" || !fs.existsSync("/proc")) {
    return;
  }
  let entries;
  try {
    entries = fs.readdirSync("/proc");
  } catch {
    return;
  }

  const workDirList = Array.from(workDirs).filter(Boolean);
  for (const entry of entries) {
    if (!/^\d+$/.test(entry)) {
      continue;
    }
    const pid = Number.parseInt(entry, 10);
    if (pid <= 1 || pid === process.pid || pid === process.ppid) {
      continue;
    }
    let comm = "";
    let cmdline = "";
    try {
      comm = fs.readFileSync(`/proc/${pid}/comm`, "utf8").trim();
    } catch {
      continue;
    }
    try {
      cmdline = fs
        .readFileSync(`/proc/${pid}/cmdline`, "utf8")
        .replace(/\0+/g, " ")
        .trim();
    } catch {
      cmdline = "";
    }

    const isIkernel =
      comm === "ikernel" ||
      /(?:^|\s|\/)ikernel(?:\s|$)/.test(cmdline);
    const isGuestLaunchd =
      (comm === "launchd" || /(?:^|\s|\/)launchd(?:\s|$)/.test(cmdline)) &&
      workDirList.some((wd) => cmdline.includes(wd));

    if (!isIkernel && !isGuestLaunchd) {
      continue;
    }

    let pgid = null;
    try {
      const stat = fs.readFileSync(`/proc/${pid}/stat`, "utf8");
      const closeIdx = stat.lastIndexOf(")");
      if (closeIdx !== -1) {
        const fields = stat.slice(closeIdx + 2).trim().split(/\s+/);
        // fields[0] = state, fields[1] = ppid, fields[2] = pgrp
        const parsedPgid = Number.parseInt(fields[2], 10);
        if (Number.isInteger(parsedPgid) && parsedPgid > 1) {
          pgid = parsedPgid;
        }
      }
    } catch {
      // Ignore stat read failure.
    }

    if (pgid && pgid !== process.pid && pgid !== process.ppid) {
      terminatePidOrGroup(pgid, true);
    }
    terminatePidOrGroup(pid, false);
  }
}

function isLinuxMountPoint(targetPath) {
  if (process.platform !== "linux" || !targetPath || !fs.existsSync("/proc/self/mountinfo")) {
    return false;
  }
  try {
    const resolved = fs.realpathSync(targetPath);
    const content = fs.readFileSync("/proc/self/mountinfo", "utf8");
    for (const line of content.split("\n")) {
      if (!line.trim()) continue;
      const fields = line.split(" ");
      if (fields.length >= 5) {
        const mountPoint = fields[4].replace(/\\040/g, " ");
        if (mountPoint === resolved || mountPoint === targetPath) {
          return true;
        }
      }
    }
  } catch {
    return false;
  }
  return false;
}

function unmountIfMounted(mountPath) {
  if (process.platform !== "linux" || !mountPath || !fs.existsSync(mountPath)) {
    return true;
  }
  if (!isLinuxMountPoint(mountPath)) {
    return true;
  }
  for (const cmd of [
    ["umount", mountPath],
    ["sudo", "-n", "umount", mountPath],
    ["umount", "-l", mountPath],
    ["sudo", "-n", "umount", "-l", mountPath],
  ]) {
    try {
      const res = spawnSync(cmd[0], cmd.slice(1), { stdio: "ignore" });
      if (res.status === 0 && !isLinuxMountPoint(mountPath)) {
        return true;
      }
    } catch {
      // Try next unmount strategy.
    }
  }
  return !isLinuxMountPoint(mountPath);
}

function safeRemove(targetPath) {
  if (!targetPath || targetPath === "/" || /^[a-zA-Z]:[\\/]?$/.test(targetPath)) {
    return;
  }
  try {
    fs.rmSync(targetPath, {
      recursive: true,
      force: true,
      maxRetries: 6,
      retryDelay: 100,
    });
  } catch {
    // Never fail post cleanup.
  }
}

function main() {
  const state = {
    workDirs: new Set(),
    mountPoints: new Set(),
    scrubPaths: new Set(),
    pids: new Set(),
    pgids: new Set(),
  };

  // Collect work directories from GitHub state & inputs.
  const workDirCandidates = [
    process.env.STATE_WORK_DIR,
    process.env.INPUT_WORK_DIR,
    process.env["INPUT_WORK-DIR"],
  ].filter(Boolean);
  for (const wd of workDirCandidates) {
    state.workDirs.add(wd.trim());
  }
  if (process.platform === "linux") {
    state.workDirs.add("/tmp/idroid-work");
  }

  // Collect explicit PIDs / PGIDs / scrub paths from GitHub state.
  for (const pid of parseIdList(process.env.STATE_GUEST_PIDS)) {
    state.pids.add(pid);
  }
  for (const pgid of parseIdList(process.env.STATE_GUEST_PGIDS)) {
    state.pgids.add(pgid);
  }
  for (const p of parseLineList(process.env.STATE_SCRUB_PATHS)) {
    state.scrubPaths.add(p);
  }
  for (const m of parseLineList(process.env.STATE_MOUNT_POINTS)) {
    state.mountPoints.add(m);
  }

  // Collect from runner manifest files.
  const manifestCandidates = new Set(
    [
      process.env.STATE_SCRUB_MANIFEST,
      process.env.XCODE_ACTION_SCRUB_MANIFEST,
      path.join(process.env.RUNNER_TEMP || os.tmpdir(), ".xcode-linux-arm-scrub.json"),
    ].filter(Boolean)
  );
  for (const manifest of manifestCandidates) {
    loadManifest(manifest, state);
  }
  // Companion cross-compile manifest (read-only: never deleted here) so staged Xcode caches
  // registered by xcode_cache.py are scrubbed even if only that manifest was advertised.
  if (process.env.MACOS_CROSS_SCRUB_MANIFEST) {
    loadManifest(process.env.MACOS_CROSS_SCRUB_MANIFEST, state);
  }

  // Also inspect per-work-dir runtime state manifest before wiping work-dir.
  for (const wd of Array.from(state.workDirs)) {
    loadManifest(path.join(wd, ".idroid-state.json"), state);
    state.mountPoints.add(path.join(wd, "root", "work", "workspace"));
  }

  // Always wipe xcfetch session cookies in the active user HOME / USERPROFILE.
  const homeDir = process.env.HOME || process.env.USERPROFILE || os.homedir();
  if (homeDir) {
    state.scrubPaths.add(path.join(homeDir, ".config", "xcfetch", "cookies.json"));
  }

  // 1. Kill lingering guest process groups and PIDs.
  for (const pgid of state.pgids) {
    terminatePidOrGroup(pgid, true);
  }
  for (const pid of state.pids) {
    terminatePidOrGroup(pid, false);
  }
  scanAndKillLinuxProc(state.workDirs);

  // 2. Unmount any workspace bind mounts before deleting work-dir trees so host
  //    $GITHUB_WORKSPACE is never traversed by recursive deletion.
  const blockedWorkDirs = new Set();
  for (const mp of state.mountPoints) {
    if (!unmountIfMounted(mp)) {
      for (const wd of state.workDirs) {
        if (mp.startsWith(wd)) {
          blockedWorkDirs.add(wd);
        }
      }
    }
  }

  // 3. Unconditionally wipe temporary secrets, cookies, work directories, and manifest.
  for (const p of state.scrubPaths) {
    safeRemove(p);
  }
  for (const wd of state.workDirs) {
    if (!blockedWorkDirs.has(wd)) {
      safeRemove(wd);
      console.log(`[xcode-linux-arm-action] Post scrub verified: ${wd} removed=${!fs.existsSync(wd)}`);
    } else {
      console.warn(`[xcode-linux-arm-action] Post scrub skipped: ${wd} unmountBlocked=true`);
    }
  }
  for (const manifest of manifestCandidates) {
    safeRemove(manifest);
  }
}

try {
  main();
} catch (err) {
  console.error(`[xcode-linux-arm-action] Post cleanup warning: ${err?.message || err}`);
}
process.exit(0);
