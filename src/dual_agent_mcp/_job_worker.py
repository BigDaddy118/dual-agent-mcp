"""Background worker process for asynchronous Codex jobs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .audit import AuditLogger, JobStore, utc_now_iso
from .safety import verify_git_boundaries


def _run_worker(spec_path: Path) -> int:
    spec: dict[str, Any] = json.loads(spec_path.read_text(encoding="utf-8"))
    job_id: str = spec["job_id"]
    task_id: str = spec["task_id"]
    state_dir = Path(spec["state_dir"])
    logs_dir = Path(spec["logs_dir"])
    log_path = Path(spec["log_path"])
    workspace = Path(spec["workspace"])
    command: list[str] = list(spec["command"])
    prompt: str = spec["prompt"]
    writable: bool = bool(spec["writable"])
    mode: str = spec["mode"]
    round_num: int = int(spec["round_num"])
    max_rounds: int = int(spec["max_rounds"])
    allowed_write_paths: list[str] = list(spec.get("allowed_write_paths", []))
    forbidden_paths: list[str] = list(spec.get("forbidden_paths", []))
    raw_before = spec.get("before_snapshot")
    before_snapshot: dict[str, tuple[str, int, int]] | None = None
    if isinstance(raw_before, dict):
        before_snapshot = {
            k: (str(v[0]), int(v[1]), int(v[2]))
            for k, v in raw_before.items()
            if isinstance(v, list) and len(v) == 3
        }
    timeout_sec = int(spec.get("timeout_sec", 1800))

    jobs = JobStore(state_dir)
    audit = AuditLogger(logs_dir)

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"

    started = time.monotonic()
    exit_code: int | None = None
    stdout = ""
    stderr = ""
    status = "completed"
    error_msg = ""

    try:
        proc = subprocess.run(
            command,
            input=prompt,
            cwd=str(workspace),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        exit_code = proc.returncode
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        if exit_code != 0:
            status = "failed"
    except subprocess.TimeoutExpired as exc:
        status = "timed_out"
        stdout = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        stderr = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        error_msg = f"Async job timed out after {timeout_sec}s."
    except Exception as exc:  # noqa: BLE001
        status = "failed"
        error_msg = f"{type(exc).__name__}: {exc}"

    duration_sec = time.monotonic() - started
    violations = (
        verify_git_boundaries(
            workspace,
            before_snapshot,
            allowed_write_paths=allowed_write_paths,
            forbidden_paths=forbidden_paths,
        )
        if writable
        else []
    )

    audit.write_codex_log(
        log_path=log_path,
        task_id=task_id,
        job_id=job_id,
        mode=mode,
        cwd=workspace,
        command=command,
        exit_code=exit_code,
        duration_sec=duration_sec,
        stdout=stdout,
        stderr=stderr,
        boundary_violations=violations,
        round_num=round_num,
        max_rounds=max_rounds,
    )

    jobs.update_job(
        job_id,
        status=status,
        exit_code=exit_code,
        duration_sec=round(duration_sec, 2),
        finished_at=utc_now_iso(),
        boundary_violations=violations,
        error=error_msg,
    )

    spec_path.unlink(missing_ok=True)
    return 0 if status == "completed" else 1


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(2)
    raise SystemExit(_run_worker(Path(sys.argv[1])))


if __name__ == "__main__":
    main()
