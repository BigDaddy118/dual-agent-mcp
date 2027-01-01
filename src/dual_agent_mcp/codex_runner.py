"""Cross-platform Codex CLI runner with sync/async execution, circuit breaker, and boundary guards."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .audit import AuditLogger, JobStore, RoundTracker, sanitize_id, utc_now_iso
from .config import BridgeConfig
from .safety import (
    build_guarded_instruction,
    snapshot_git_workspace,
    validate_workspace,
    verify_git_boundaries,
)


def resolve_codex_binary(configured: str) -> str:
    """Locate the Codex CLI executable across Windows (.cmd/.exe) and POSIX systems."""
    raw = configured.strip() or "codex"
    explicit = Path(raw).expanduser()
    if explicit.is_file():
        return str(explicit.resolve())

    candidates = [raw]
    if os.name == "nt" and not raw.lower().endswith((".cmd", ".exe", ".bat")):
        candidates.extend([f"{raw}.cmd", f"{raw}.exe"])

    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return found

    if os.name == "nt":
        for env_var in ("APPDATA", "LOCALAPPDATA"):
            base = os.environ.get(env_var)
            if not base:
                continue
            for name in ("codex.cmd", "codex.exe"):
                fallback = Path(base) / "npm" / name
                if fallback.is_file():
                    return str(fallback)

    raise FileNotFoundError(
        f"Codex CLI executable {raw!r} was not found on PATH. "
        "Install it with `npm install -g @openai/codex` or set DUAL_AGENT_CODEX_BIN."
    )


def build_codex_command(
    codex_bin: str,
    *,
    workspace: Path | None = None,
    writable: bool,
    writable_args: list[str],
    extra_args: list[str],
    skip_git_repo_check: bool = True,
    non_interactive_approval: bool = True,
    prompt_via_stdin: bool = True,
    prompt_text: str | None = None,
) -> list[str]:
    """Assemble the `codex exec` argv list for read-only or controlled writable mode."""
    cmd = [codex_bin, "exec"]
    if writable:
        cmd.extend(writable_args)
    else:
        cmd.extend(["--sandbox", "read-only"])
    cmd.extend(["--color", "never"])
    if skip_git_repo_check:
        cmd.append("--skip-git-repo-check")
    if non_interactive_approval:
        cmd.extend(["-c", 'approval_policy="never"'])
    if workspace is not None:
        cmd.extend(["-C", str(workspace)])
    cmd.extend(extra_args)
    if prompt_via_stdin:
        cmd.append("-")
    elif prompt_text is not None:
        cmd.append(prompt_text)
    return cmd


def _build_worker_env() -> dict[str, str]:
    """Environment for bridge-owned helper processes (keeps bridge venv intact)."""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def build_codex_subprocess_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build clean UTF-8 env for `codex exec`, stripping the bridge's own venv from PATH.

    When dual-agent-mcp runs via `uv run`, `VIRTUAL_ENV` and `<bridge>/.venv/Scripts` (or `/bin`)
    are prepended to PATH. Inside Codex's workspace sandbox, invoking that external uv trampoline
    can fail with permission denied; stripping it lets Codex use the host or target project Python.
    """
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"

    venv_roots: list[str] = []
    raw_venv = env.pop("VIRTUAL_ENV", None)
    if raw_venv:
        venv_roots.append(os.path.normcase(os.path.normpath(raw_venv)))
    if sys.prefix != sys.base_prefix:
        venv_roots.append(os.path.normcase(os.path.normpath(sys.prefix)))

    if venv_roots:
        path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
        raw_path = env.get(path_key, "")
        if raw_path:
            kept: list[str] = []
            for entry in raw_path.split(os.pathsep):
                if not entry:
                    continue
                norm_entry = os.path.normcase(os.path.normpath(entry))
                inside_bridge_venv = any(
                    norm_entry == root or norm_entry.startswith(root + os.sep)
                    for root in venv_roots
                )
                if not inside_bridge_venv:
                    kept.append(entry)
            env[path_key] = os.pathsep.join(kept)

    return env


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate a process and all child processes cleanly across Windows and POSIX."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
            return
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    with contextlib.suppress(OSError):
        proc.kill()


def run_process_with_timeout(
    cmd: list[str],
    *,
    prompt: str,
    cwd: Path,
    env: dict[str, str],
    timeout_sec: int,
) -> tuple[int | None, str, str, bool]:
    """Run a subprocess with stdin prompt and full process-tree cleanup on timeout.

    Returns (exit_code, stdout, stderr, timed_out).
    """
    popen_kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "env": env,
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=timeout_sec)
        return proc.returncode, stdout or "", stderr or "", False
    except subprocess.TimeoutExpired:
        _terminate_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            stdout, stderr = "", ""
        return None, stdout or "", stderr or "", True


def _is_pid_running(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
            return str(pid) in proc.stdout
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_tail(path: Path, max_chars: int = 4000) -> str:
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if len(text) <= max_chars:
        return text
    return f"... [truncated {len(text) - max_chars} chars; see full log] ...\n" + text[-max_chars:]


class CodexRunner:
    """Executes guarded synchronous and asynchronous Codex audits."""

    def __init__(self, config: BridgeConfig) -> None:
        self.config = config
        self.rounds = RoundTracker(config.state_dir)
        self.jobs = JobStore(config.state_dir)
        self.audit = AuditLogger(config.logs_dir)

    def _blocked_payload(self, task_id: str, current_count: int) -> dict[str, Any]:
        return {
            "status": "blocked",
            "task_id": task_id,
            "round": current_count,
            "max_rounds": self.config.max_rounds,
            "message": (
                f"[BLOCKED] Circuit breaker tripped for task_id={task_id!r}: "
                f"reached maximum automated rounds ({current_count}/{self.config.max_rounds}). "
                "Stop the automated loop and ask the project owner to decide. "
                "After approval, call codex_reset_rounds to continue."
            ),
        }

    def run_sync(
        self,
        task_id: str,
        instruction: str,
        *,
        writable: bool = False,
        timeout_sec: int | None = None,
    ) -> dict[str, Any]:
        """Synchronously invoke `codex exec` with safety valves and full UTF-8 logging."""
        safe_task = sanitize_id(task_id, label="task_id")
        workspace = validate_workspace(self.config.workspace)
        self.config.ensure_runtime_dirs()

        effective_timeout = max(
            10,
            min(3600, timeout_sec if timeout_sec is not None else self.config.default_timeout_sec),
        )

        allowed, round_num = self.rounds.check_and_increment(safe_task, self.config.max_rounds)
        if not allowed:
            return self._blocked_payload(safe_task, round_num)

        codex_bin = resolve_codex_binary(self.config.codex_bin)
        guarded_prompt = build_guarded_instruction(
            instruction,
            workspace=workspace,
            writable=writable,
            allowed_write_paths=self.config.allowed_write_paths,
            forbidden_paths=self.config.forbidden_paths,
        )
        cmd = build_codex_command(
            codex_bin,
            workspace=workspace,
            writable=writable,
            writable_args=self.config.codex_writable_args,
            extra_args=self.config.codex_extra_args,
            skip_git_repo_check=self.config.codex_skip_git_repo_check,
            non_interactive_approval=self.config.codex_non_interactive_approval,
            prompt_via_stdin=True,
        )

        mode = "writable" if writable else "read-only"
        log_path = self.audit.build_log_path(safe_task, suffix="sync")
        before_snapshot = (
            snapshot_git_workspace(workspace)
            if (writable and self.config.enforce_git_boundary_check)
            else None
        )

        started = time.monotonic()
        exit_code, stdout, stderr, timed_out = run_process_with_timeout(
            cmd,
            prompt=guarded_prompt,
            cwd=workspace,
            env=build_codex_subprocess_env(),
            timeout_sec=effective_timeout,
        )
        error_msg = ""
        if timed_out:
            status = "timed_out"
            error_msg = (
                f"Timed out after {effective_timeout}s. "
                "Use codex_start_job + codex_check_job for long-running verification scripts."
            )
        elif exit_code != 0:
            status = "failed"
        else:
            status = "ok"

        duration_sec = time.monotonic() - started
        violations = (
            verify_git_boundaries(
                workspace,
                before_snapshot,
                allowed_write_paths=self.config.allowed_write_paths,
                forbidden_paths=self.config.forbidden_paths,
            )
            if writable
            else []
        )

        self.audit.write_codex_log(
            log_path=log_path,
            task_id=safe_task,
            mode=mode,
            cwd=workspace,
            command=cmd,
            exit_code=exit_code,
            duration_sec=duration_sec,
            stdout=stdout,
            stderr=stderr,
            boundary_violations=violations,
            round_num=round_num,
            max_rounds=self.config.max_rounds,
        )

        return {
            "status": status,
            "task_id": safe_task,
            "round": round_num,
            "max_rounds": self.config.max_rounds,
            "mode": mode,
            "exit_code": exit_code,
            "duration_sec": round(duration_sec, 2),
            "log_path": str(log_path),
            "boundary_violations": violations,
            "error": error_msg,
            "output": stdout.strip(),
            "stderr_tail": stderr.strip()[-1500:] if stderr.strip() else "",
        }

    def start_job(
        self,
        task_id: str,
        instruction: str,
        *,
        writable: bool = True,
        timeout_sec: int = 1800,
    ) -> dict[str, Any]:
        """Launch an asynchronous background Codex job and return its job_id immediately."""
        safe_task = sanitize_id(task_id, label="task_id")
        workspace = validate_workspace(self.config.workspace)
        self.config.ensure_runtime_dirs()

        allowed, round_num = self.rounds.check_and_increment(safe_task, self.config.max_rounds)
        if not allowed:
            return self._blocked_payload(safe_task, round_num)

        codex_bin = resolve_codex_binary(self.config.codex_bin)
        guarded_prompt = build_guarded_instruction(
            instruction,
            workspace=workspace,
            writable=writable,
            allowed_write_paths=self.config.allowed_write_paths,
            forbidden_paths=self.config.forbidden_paths,
        )
        cmd = build_codex_command(
            codex_bin,
            workspace=workspace,
            writable=writable,
            writable_args=self.config.codex_writable_args,
            extra_args=self.config.codex_extra_args,
            skip_git_repo_check=self.config.codex_skip_git_repo_check,
            non_interactive_approval=self.config.codex_non_interactive_approval,
            prompt_via_stdin=True,
        )

        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        job_id = sanitize_id(
            f"job_{stamp}_{safe_task[:24]}_{uuid.uuid4().hex[:6]}",
            label="job_id",
            max_len=96,
        )
        mode = "writable" if writable else "read-only"
        log_path = self.audit.build_log_path(safe_task, suffix="async")
        before_snapshot = (
            snapshot_git_workspace(workspace)
            if (writable and self.config.enforce_git_boundary_check)
            else None
        )

        specs_dir = self.config.state_dir / "job_specs"
        specs_dir.mkdir(parents=True, exist_ok=True)
        spec_path = specs_dir / f"{job_id}.json"
        spec_payload = {
            "job_id": job_id,
            "task_id": safe_task,
            "state_dir": str(self.config.state_dir),
            "logs_dir": str(self.config.logs_dir),
            "log_path": str(log_path),
            "workspace": str(workspace),
            "command": cmd,
            "prompt": guarded_prompt,
            "writable": writable,
            "mode": mode,
            "round_num": round_num,
            "max_rounds": self.config.max_rounds,
            "allowed_write_paths": list(self.config.allowed_write_paths),
            "forbidden_paths": list(self.config.forbidden_paths),
            "before_snapshot": before_snapshot,
            "timeout_sec": max(30, min(7200, timeout_sec)),
        }
        spec_path.write_text(
            json.dumps(spec_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        self.jobs.create_job(
            job_id,
            {
                "job_id": job_id,
                "task_id": safe_task,
                "status": "running",
                "mode": mode,
                "round": round_num,
                "max_rounds": self.config.max_rounds,
                "workspace": str(workspace),
                "log_path": str(log_path),
                "started_at": utc_now_iso(),
                "finished_at": None,
                "duration_sec": None,
                "exit_code": None,
                "boundary_violations": [],
                "error": "",
                "pid": None,
            },
        )

        popen_kwargs: dict[str, Any] = {
            "cwd": str(workspace),
            "env": _build_worker_env(),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
            popen_kwargs["creationflags"] = creationflags
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(
            [sys.executable, "-m", "dual_agent_mcp._job_worker", str(spec_path)],
            **popen_kwargs,
        )
        self.jobs.update_job(job_id, pid=proc.pid)

        return {
            "status": "started",
            "job_id": job_id,
            "task_id": safe_task,
            "round": round_num,
            "max_rounds": self.config.max_rounds,
            "mode": mode,
            "pid": proc.pid,
            "log_path": str(log_path),
        }

    def check_job(self, job_id: str, *, tail_chars: int = 4000) -> dict[str, Any]:
        """Inspect status and output tail of an asynchronous Codex job."""
        safe_job = sanitize_id(job_id, label="job_id", max_len=96)
        record = self.jobs.get_job(safe_job)
        if record is None:
            return {
                "status": "not_found",
                "job_id": safe_job,
                "message": f"Unknown job_id: {safe_job!r}",
            }

        if record.get("status") == "running" and not _is_pid_running(record.get("pid")):
            # Re-read once in case worker finished just before PID exited.
            refreshed = self.jobs.get_job(safe_job)
            if refreshed is not None:
                record = refreshed
            if record.get("status") == "running":
                record = self.jobs.update_job(
                    safe_job,
                    status="failed",
                    finished_at=utc_now_iso(),
                    error="Background worker process terminated unexpectedly before writing final status.",
                )

        log_path = Path(str(record.get("log_path", "")))
        result = dict(record)
        result["output_tail"] = _read_tail(log_path, max_chars=tail_chars)
        return result

    def reset_rounds(self, task_id: str) -> dict[str, Any]:
        """Reset circuit-breaker round count for task_id after explicit human approval."""
        safe_task = sanitize_id(task_id, label="task_id")
        self.config.ensure_runtime_dirs()
        previous = self.rounds.reset(safe_task)
        return {
            "status": "reset",
            "task_id": safe_task,
            "previous_count": previous,
            "current_count": 0,
            "max_rounds": self.config.max_rounds,
        }
