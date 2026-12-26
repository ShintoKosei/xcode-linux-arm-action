# SPDX-License-Identifier: GPL-3.0-only
"""Tests for dist/post.mjs process termination and guaranteed secret/temp scrubbing."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
POST_SCRIPT = REPO_ROOT / "dist" / "post.mjs"


def _is_process_alive(proc: subprocess.Popen) -> bool:
    return proc.poll() is None


def test_post_mjs_kills_lingering_process_and_wipes_all_secrets(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node executable not found on PATH")

    work_dir = tmp_path / "fake-idroid-work"
    (work_dir / "root" / "Applications").mkdir(parents=True)
    (work_dir / "root" / "Applications" / "marker.txt").write_text("temp", encoding="utf-8")

    isolated_home = tmp_path / "isolated-home"
    cookies_file = isolated_home / ".config" / "xcfetch" / "cookies.json"
    cookies_file.parent.mkdir(parents=True)
    cookies_file.write_text('{"session":"secret-cookie"}', encoding="utf-8")

    secret_p12 = tmp_path / "signing.p12"
    secret_p12.write_bytes(b"FAKE-P12-SECRET")
    secret_prov = tmp_path / "app.mobileprovision"
    secret_prov.write_bytes(b"FAKE-PROVISION-SECRET")
    secret_pw = tmp_path / "p12-password.txt"
    secret_pw.write_text("super-secret-password", encoding="utf-8")

    manifest = tmp_path / ".xcode-linux-arm-scrub.json"

    popen_kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    dummy_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        **popen_kwargs,
    )

    try:
        assert _is_process_alive(dummy_proc)
        pgid = os.getpgid(dummy_proc.pid) if os.name == "posix" else dummy_proc.pid

        manifest_data = {
            "work_dirs": [str(work_dir)],
            "mount_points": [],
            "scrub_paths": [str(secret_p12), str(secret_prov), str(secret_pw)],
            "pids": [dummy_proc.pid],
            "pgids": [pgid],
        }
        manifest.write_text(json.dumps(manifest_data), encoding="utf-8")

        env = os.environ.copy()
        env["HOME"] = str(isolated_home)
        env["USERPROFILE"] = str(isolated_home)
        env["RUNNER_TEMP"] = str(tmp_path)
        env["STATE_WORK_DIR"] = str(work_dir)
        env["STATE_SCRUB_MANIFEST"] = str(manifest)
        env["STATE_GUEST_PIDS"] = str(dummy_proc.pid)
        env["STATE_GUEST_PGIDS"] = str(pgid)
        env["STATE_SCRUB_PATHS"] = "\n".join(
            [str(secret_p12), str(secret_prov), str(secret_pw)]
        )

        res = subprocess.run(
            [node_bin, str(POST_SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"

        # Wait briefly for OS process table reaping after SIGKILL / TerminateProcess.
        deadline = time.monotonic() + 5.0
        while _is_process_alive(dummy_proc) and time.monotonic() < deadline:
            time.sleep(0.05)

        assert not _is_process_alive(dummy_proc), "Expected dist/post.mjs to kill dummy process"
        assert not work_dir.exists(), "Expected work-dir to be wiped"
        assert "Post scrub verified:" in res.stdout
        assert f"{work_dir} removed=true" in res.stdout
        assert not cookies_file.exists(), "Expected isolated cookies.json to be wiped"
        assert not secret_p12.exists(), "Expected temporary .p12 to be wiped"
        assert not secret_prov.exists(), "Expected temporary .mobileprovision to be wiped"
        assert not secret_pw.exists(), "Expected temporary password file to be wiped"
        assert not manifest.exists(), "Expected scrub manifest to be wiped"
    finally:
        if _is_process_alive(dummy_proc):
            dummy_proc.kill()
            dummy_proc.wait(timeout=5)
