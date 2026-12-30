"""Bounded subprocess output and local logs for daily jobs."""
from __future__ import annotations

import os
from pathlib import Path
import re
import signal
import subprocess
import uuid


def _tail(path: Path) -> str:
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 65536))
        return stream.read().decode("utf-8", errors="replace")


def run_stage(command, home, script, *, run_id=None, timeout=None):
    name = Path(script).stem
    key = run_id or os.environ.get("OKRA_ANALYSIS_RUN_ID") or uuid.uuid4().hex
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", key):
        raise ValueError("invalid analysis run id")
    folder = Path(home) / "logs" / "pipeline" / key
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefix = f"{name}_{uuid.uuid4().hex[:10]}"
    out, err = [folder / f"{prefix}.{kind}.log" for kind in ("stdout", "stderr")]
    limits = {"run_daily_pipeline": 7200, "run_promoted_advice_chain": 3600,
              "run_long_memory_analysis": 3600, "run_learning_cycle": 3600}
    limit = timeout or int(os.environ.get(f"OKRA_TIMEOUT_{name.upper()}", limits.get(name, 1200)))
    if limit <= 0:
        raise ValueError("timeout must be positive")
    env = dict(os.environ, OKRA_ANALYSIS_RUN_ID=key, PYTHONUNBUFFERED="1")
    expired = False
    with out.open("xb") as stdout, err.open("xb") as stderr:
        proc = subprocess.Popen(command, stdout=stdout, stderr=stderr, env=env,
                                start_new_session=os.name != "nt")
        try:
            code = proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            expired, code = True, 124
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
                                   capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
    detail = _tail(err)
    if expired:
        detail = f"{name} timed out after {limit}s. See {err.name}\n{detail}"
    return subprocess.CompletedProcess(command, code, _tail(out), detail)
