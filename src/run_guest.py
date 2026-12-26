# SPDX-License-Identifier: GPL-3.0-only
"""Headless iDroid guest launcher, command executor, and reusable runner generator."""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Mapping, Sequence

from src.preflight import register_guest_process

GUEST_XCODE_PATH = (
    "/Applications/Xcode.app/Contents/Developer/usr/bin:"
    "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
)
GUEST_DEVELOPER_DIR = "/Applications/Xcode.app/Contents/Developer"
_IKERNEL_DEFAULT_ENV_KEYS = frozenset({"PATH", "HOME", "TMPDIR"})

DEFAULT_HEADLESS_XCODEBUILD_FLAGS = (
    "-skipMacroValidation",
    "-skipPackagePluginValidation",
    "CODE_SIGNING_ALLOWED=NO",
    "CODE_SIGNING_REQUIRED=NO",
    'CODE_SIGN_IDENTITY=""',
)

_XCODEBUILD_CMD_RE = re.compile(r"(^|[;&|\n]\s*|\s)(xcodebuild)(?=\s|$)")


def inject_xcodebuild_defaults(
    command: str,
    extra_flags: Sequence[str] = (),
) -> str:
    """Inject headless/ext4 xcodebuild flags (and optional SwiftPM offline flags)."""
    if not _XCODEBUILD_CMD_RE.search(command):
        return command

    desired_flags: list[str] = []
    for flag in DEFAULT_HEADLESS_XCODEBUILD_FLAGS:
        key = flag.split("=", 1)[0]
        if key not in command:
            desired_flags.append(flag)

    idx = 0
    extra_list = list(extra_flags)
    while idx < len(extra_list):
        token = extra_list[idx]
        if token == "-clonedSourcePackagesDirPath" and idx + 1 < len(extra_list):
            if "-clonedSourcePackagesDirPath" not in command:
                desired_flags.extend([token, shlex.quote(extra_list[idx + 1])])
            idx += 2
            continue
        if token not in command:
            desired_flags.append(token)
        idx += 1

    if not desired_flags:
        return command

    flag_str = " ".join(desired_flags)

    def _repl(match: re.Match[str]) -> str:
        return f"{match.group(1)}{match.group(2)} {flag_str}"

    return _XCODEBUILD_CMD_RE.sub(_repl, command)


def build_guest_env_args(
    proxy_env: Mapping[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> list[str]:
    """Build upstream ikernel -e KEY=VALUE CLI arguments (kernel/main.cpp).

    Upstream kernel/main.cpp prepends PATH, HOME, and TMPDIR before -e arguments, so
    those keys are omitted here to avoid shadowed duplicates and are exported inside
    the guest /bin/sh wrapper instead.
    """
    env_map: dict[str, str] = {
        "DEVELOPER_DIR": GUEST_DEVELOPER_DIR,
        "SSL_CERT_FILE": "/private/etc/ssl/cert.pem",
    }
    if proxy_env:
        for key, val in proxy_env.items():
            if key not in _IKERNEL_DEFAULT_ENV_KEYS:
                env_map[key] = val
    if extra_env:
        for key, val in extra_env.items():
            if key not in _IKERNEL_DEFAULT_ENV_KEYS:
                env_map[key] = val

    args: list[str] = []
    for key, val in env_map.items():
        args.extend(["-e", f"{key}={val}"])
    return args


def build_ikernel_launchd_command(
    ikernel_path: Path,
    root_dir: Path,
    *,
    proxy_env: Mapping[str, str] | None = None,
) -> list[str]:
    """Construct headless /sbin/launchd command matching upstream tiann/iDroid."""
    cmd = [
        str(ikernel_path),
        "--root",
        str(root_dir),
        "--panel-port",
        "0",
    ]
    cmd.extend(build_guest_env_args(proxy_env=proxy_env))
    cmd.append("/sbin/launchd")
    return cmd


def build_ikernel_exec_command(
    ikernel_path: Path,
    root_dir: Path,
    command: str,
    *,
    scratch_dir: Path | None = None,
    guest_workdir: str = "/work/workspace",
    proxy_env: Mapping[str, str] | None = None,
) -> list[str]:
    """Construct ikernel command to execute a shell command inside the guest."""
    cmd = [
        str(ikernel_path),
        "--root",
        str(root_dir),
        "--panel-port",
        "0",
    ]
    if scratch_dir is not None:
        cmd.extend(["--scratch", str(scratch_dir)])
    cmd.extend(build_guest_env_args(proxy_env=proxy_env))
    wrapped = (
        f"export PATH={shlex.quote(GUEST_XCODE_PATH)} "
        f"DEVELOPER_DIR={shlex.quote(GUEST_DEVELOPER_DIR)} && "
        f"cd {shlex.quote(guest_workdir)} && {command}"
    )
    cmd.extend(["/bin/sh", "-c", wrapped])
    return cmd


def _kill_process_group(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "posix":
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            return
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def write_runner_script(
    runner_path: Path,
    *,
    ikernel_path: Path,
    root_dir: Path,
    work_dir: Path,
    guest_workspace: str = "/work/workspace",
    proxy_env: Mapping[str, str] | None = None,
    extra_xcodebuild_flags: Sequence[str] = (),
) -> Path:
    """Write a reusable executable guest command runner script for multi-step workflows."""
    runner_path.parent.mkdir(parents=True, exist_ok=True)
    extra_env: dict[str, str] = {}
    if extra_xcodebuild_flags:
        extra_env["XCODE_SWIFTPM_FLAGS"] = " ".join(
            shlex.quote(f) for f in extra_xcodebuild_flags
        )
    env_args = build_guest_env_args(proxy_env=proxy_env, extra_env=extra_env)
    quoted_env_args = " ".join(shlex.quote(a) for a in env_args)

    guest_shell_bootstrap = (
        f'export PATH={shlex.quote(GUEST_XCODE_PATH)} '
        f'DEVELOPER_DIR={shlex.quote(GUEST_DEVELOPER_DIR)} && '
        'cd "$1" && shift && eval "$*"'
    )

    script_content = f"""#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
# Reusable headless iDroid guest command runner created by xcode-linux-arm-action.
set -euo pipefail

IKERNEL={shlex.quote(str(ikernel_path))}
ROOT_DIR={shlex.quote(str(root_dir))}
WORK_DIR={shlex.quote(str(work_dir))}
GUEST_WORKSPACE={shlex.quote(guest_workspace)}

if [[ $# -eq 0 ]]; then
  echo "Usage: $(basename "$0") <guest shell command...>" >&2
  exit 2
fi

GUEST_CMD="$*"
SCRATCH_DIR="$(mktemp -d "$WORK_DIR/run-scratch.XXXXXX")"
LAUNCHD_LOG="$SCRATCH_DIR/launchd.log"
LAUNCHD_PID=""

cleanup() {{
  if [[ -n "$LAUNCHD_PID" ]]; then
    kill -9 "-$LAUNCHD_PID" 2>/dev/null || kill -9 "$LAUNCHD_PID" 2>/dev/null || true
    wait "$LAUNCHD_PID" 2>/dev/null || true
  fi
  rm -rf "$SCRATCH_DIR"
}}
trap cleanup EXIT INT TERM

setsid "$IKERNEL" --root "$ROOT_DIR" --panel-port 0 {quoted_env_args} /sbin/launchd >"$LAUNCHD_LOG" 2>&1 </dev/null &
LAUNCHD_PID=$!
sleep 2

rc=0
"$IKERNEL" --root "$ROOT_DIR" --scratch "$SCRATCH_DIR" --panel-port 0 \\
  {quoted_env_args} \\
  /bin/sh -c {shlex.quote(guest_shell_bootstrap)} _ "$GUEST_WORKSPACE" "$GUEST_CMD" || rc=$?
exit "$rc"
"""
    runner_path.write_text(script_content, encoding="utf-8", newline="\n")
    try:
        os.chmod(runner_path, 0o755)
    except OSError:
        pass
    return runner_path


def _pump_stream(stream, log_file=None) -> None:
    try:
        for line in iter(stream.readline, ""):
            sys.stdout.write(line)
            sys.stdout.flush()
            if log_file is not None:
                try:
                    log_file.write(line)
                    log_file.flush()
                except OSError:
                    pass
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def run_guest_command(
    *,
    ikernel_path: Path,
    root_dir: Path,
    work_dir: Path,
    command: str,
    timeout_minutes: float = 60.0,
    guest_workspace: str = "/work/workspace",
    proxy_env: Mapping[str, str] | None = None,
    extra_xcodebuild_flags: Sequence[str] = (),
    boot_launchd: bool = True,
    launchd_warmup_seconds: float = 2.0,
    log_output_path: Path | None = None,
) -> int:
    """Boot headless launchd under setsid ikernel, run command, stream logs, and return exit code."""
    effective_command = inject_xcodebuild_defaults(command, extra_flags=extra_xcodebuild_flags)
    timeout_seconds = max(0.1, float(timeout_minutes) * 60.0)
    scratch_dir = work_dir / f"scratch-{os.getpid()}-{int(time.time())}"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    launchd_log_path = scratch_dir / "launchd.log"

    launchd_proc: subprocess.Popen | None = None
    cmd_proc: subprocess.Popen | None = None
    reader_thread: threading.Thread | None = None
    launchd_log_fh = None
    cmd_log_fh = None

    try:
        if log_output_path is not None:
            log_output_path.parent.mkdir(parents=True, exist_ok=True)
            cmd_log_fh = open(log_output_path, "w", encoding="utf-8")

        if boot_launchd:
            launchd_cmd = build_ikernel_launchd_command(
                ikernel_path, root_dir, proxy_env=proxy_env
            )
            launchd_log_fh = open(launchd_log_path, "wb")
            popen_kwargs: dict = {
                "stdin": subprocess.DEVNULL,
                "stdout": launchd_log_fh,
                "stderr": subprocess.STDOUT,
            }
            if os.name == "posix":
                popen_kwargs["start_new_session"] = True
            launchd_proc = subprocess.Popen(launchd_cmd, **popen_kwargs)
            launchd_pgid = (
                os.getpgid(launchd_proc.pid) if os.name == "posix" else launchd_proc.pid
            )
            register_guest_process(
                pid=launchd_proc.pid, pgid=launchd_pgid, work_dir=work_dir
            )
            if launchd_warmup_seconds > 0:
                time.sleep(launchd_warmup_seconds)

        exec_cmd = build_ikernel_exec_command(
            ikernel_path,
            root_dir,
            effective_command,
            scratch_dir=scratch_dir if boot_launchd else None,
            guest_workdir=guest_workspace,
            proxy_env=proxy_env,
        )
        print(f"[run_guest] Executing in headless guest: {effective_command}", flush=True)
        cmd_kwargs: dict = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "bufsize": 1,
        }
        if os.name == "posix":
            cmd_kwargs["start_new_session"] = True

        cmd_proc = subprocess.Popen(exec_cmd, **cmd_kwargs)
        cmd_pgid = os.getpgid(cmd_proc.pid) if os.name == "posix" else cmd_proc.pid
        register_guest_process(pid=cmd_proc.pid, pgid=cmd_pgid, work_dir=work_dir)

        assert cmd_proc.stdout is not None
        reader_thread = threading.Thread(
            target=_pump_stream, args=(cmd_proc.stdout, cmd_log_fh), daemon=True
        )
        reader_thread.start()

        try:
            exit_code = int(cmd_proc.wait(timeout=timeout_seconds))
        except subprocess.TimeoutExpired:
            sys.stderr.write(
                f"[run_guest] ERROR: Guest command exceeded timeout ({timeout_minutes} minutes); "
                "killing process group.\n"
            )
            _kill_process_group(cmd_proc)
            reader_thread.join(timeout=2.0)
            return 124

        reader_thread.join(timeout=2.0)
        return exit_code
    finally:
        if cmd_proc is not None:
            _kill_process_group(cmd_proc)
        if reader_thread is not None and reader_thread.is_alive():
            reader_thread.join(timeout=1.0)
        if launchd_proc is not None:
            _kill_process_group(launchd_proc)
        if cmd_log_fh is not None:
            try:
                cmd_log_fh.close()
            except OSError:
                pass
        if launchd_log_fh is not None:
            try:
                launchd_log_fh.close()
            except OSError:
                pass
