"""Persistent round tracking, async job metadata store, and UTF-8 audit logging."""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sanitize_id(raw: str, *, label: str = "task_id", max_len: int = 64) -> str:
    """Normalize an identifier so it is safe for JSON keys and filenames."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError(f"{label} must not be empty.")
    safe = _SAFE_ID_RE.sub("_", cleaned).strip("._-")
    if not safe:
        raise ValueError(f"{label} contains no valid alphanumeric characters: {raw!r}")
    return safe[:max_len]


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else dict(default)
    except (OSError, json.JSONDecodeError):
        return dict(default)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path.write_text(content, encoding="utf-8")
    last_err: OSError | None = None
    for attempt in range(5):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.05 * (attempt + 1))
    tmp_path.unlink(missing_ok=True)
    if last_err is not None:
        raise last_err


class RoundTracker:
    """Tracks per-task automated Codex invocations for circuit breaking."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.path = state_dir / "rounds.json"

    def _load(self) -> dict[str, Any]:
        data = _read_json(self.path, {"tasks": {}})
        if not isinstance(data.get("tasks"), dict):
            data["tasks"] = {}
        return data

    def get_count(self, task_id: str) -> int:
        key = sanitize_id(task_id, label="task_id")
        tasks = self._load()["tasks"]
        entry = tasks.get(key)
        if isinstance(entry, dict):
            return int(entry.get("count", 0))
        if isinstance(entry, int):
            return entry
        return 0

    def check_and_increment(self, task_id: str, max_rounds: int) -> tuple[bool, int]:
        """Increment counter if below max_rounds; otherwise block without incrementing."""
        key = sanitize_id(task_id, label="task_id")
        data = self._load()
        tasks: dict[str, Any] = data["tasks"]
        current = 0
        entry = tasks.get(key)
        if isinstance(entry, dict):
            current = int(entry.get("count", 0))
        elif isinstance(entry, int):
            current = entry

        if current >= max_rounds:
            return False, current

        new_count = current + 1
        tasks[key] = {
            "count": new_count,
            "updated_at": utc_now_iso(),
        }
        _atomic_write_json(self.path, data)
        return True, new_count

    def reset(self, task_id: str) -> int:
        """Reset round counter for task_id to zero and return previous count."""
        key = sanitize_id(task_id, label="task_id")
        data = self._load()
        tasks: dict[str, Any] = data["tasks"]
        previous = 0
        entry = tasks.get(key)
        if isinstance(entry, dict):
            previous = int(entry.get("count", 0))
        elif isinstance(entry, int):
            previous = entry

        tasks[key] = {
            "count": 0,
            "reset_at": utc_now_iso(),
            "previous_count": previous,
        }
        _atomic_write_json(self.path, data)
        return previous


class JobStore:
    """Persists metadata for asynchronous Codex jobs across processes."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.path = state_dir / "jobs.json"

    def _load(self) -> dict[str, Any]:
        data = _read_json(self.path, {"jobs": {}})
        if not isinstance(data.get("jobs"), dict):
            data["jobs"] = {}
        return data

    def create_job(self, job_id: str, record: dict[str, Any]) -> None:
        data = self._load()
        data["jobs"][job_id] = dict(record)
        _atomic_write_json(self.path, data)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        key = sanitize_id(job_id, label="job_id", max_len=96)
        job = self._load()["jobs"].get(key)
        return dict(job) if isinstance(job, dict) else None

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any]:
        key = sanitize_id(job_id, label="job_id", max_len=96)
        data = self._load()
        current = data["jobs"].get(key)
        if not isinstance(current, dict):
            current = {"job_id": key}
        current.update(fields)
        data["jobs"][key] = current
        _atomic_write_json(self.path, data)
        return dict(current)


class AuditLogger:
    """Writes UTF-8 audit logs to disk without touching stdout."""

    def __init__(self, logs_dir: Path) -> None:
        self.logs_dir = logs_dir

    def _append_jsonl(self, filename: str, payload: dict[str, Any]) -> Path:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        path = self.logs_dir / filename
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        return path

    def build_log_path(self, task_id: str, suffix: str = "codex") -> Path:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        safe_task = sanitize_id(task_id, label="task_id", max_len=40)
        token = uuid.uuid4().hex[:6]
        return self.logs_dir / f"{stamp}_{safe_task}_{suffix}_{token}.log"

    def write_codex_log(
        self,
        *,
        log_path: Path,
        task_id: str,
        mode: str,
        cwd: Path,
        command: list[str],
        exit_code: int | None,
        duration_sec: float,
        stdout: str,
        stderr: str,
        boundary_violations: list[str] | None = None,
        round_num: int | None = None,
        max_rounds: int | None = None,
        job_id: str | None = None,
    ) -> Path:
        """Persist complete Codex execution record and append compact index entry."""
        log_path.parent.mkdir(parents=True, exist_ok=True)
        violations = boundary_violations or []
        header_lines = [
            f"timestamp_utc: {utc_now_iso()}",
            f"task_id: {task_id}",
            f"job_id: {job_id or '-'}",
            f"round: {round_num}/{max_rounds}" if round_num is not None else "round: -",
            f"mode: {mode}",
            f"cwd: {cwd}",
            f"command: {json.dumps(command, ensure_ascii=False)}",
            f"exit_code: {exit_code}",
            f"duration_sec: {duration_sec:.2f}",
            f"boundary_violations: {len(violations)}",
        ]
        if violations:
            header_lines.append("violations_detail:")
            header_lines.extend(f"  - {item}" for item in violations)

        body = (
            "\n".join(header_lines)
            + "\n\n=== STDOUT ===\n"
            + (stdout or "")
            + "\n\n=== STDERR ===\n"
            + (stderr or "")
            + "\n"
        )
        log_path.write_text(body, encoding="utf-8", errors="replace")

        self._append_jsonl(
            "audit_index.jsonl",
            {
                "timestamp_utc": utc_now_iso(),
                "kind": "codex",
                "task_id": task_id,
                "job_id": job_id,
                "mode": mode,
                "round": round_num,
                "max_rounds": max_rounds,
                "exit_code": exit_code,
                "duration_sec": round(duration_sec, 2),
                "boundary_violations": violations,
                "log_path": str(log_path),
            },
        )
        return log_path

    def write_polish_summary(
        self,
        *,
        goal: str,
        model: str,
        base_url: str,
        input_chars: int,
        output_chars: int,
        duration_sec: float,
        status: str,
        detail: str = "",
    ) -> Path:
        """Record sanitized metadata ONLY for polish calls (never persists raw text)."""
        return self._append_jsonl(
            "polish_audit.jsonl",
            {
                "timestamp_utc": utc_now_iso(),
                "kind": "polish",
                "goal": goal,
                "model": model,
                "base_url": base_url,
                "input_chars": input_chars,
                "output_chars": output_chars,
                "duration_sec": round(duration_sec, 2),
                "status": status,
                "detail": detail,
            },
        )
