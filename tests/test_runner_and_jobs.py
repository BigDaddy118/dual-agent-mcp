"""Tests for CodexRunner sync/async execution, circuit breaker, and UTF-8 audit logging."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

from dual_agent_mcp.audit import RoundTracker
from dual_agent_mcp.codex_runner import CodexRunner, build_codex_command
from dual_agent_mcp.config import BridgeConfig


def _create_fake_codex(tmp_path: Path, script_body: str) -> str:
    """Create a cross-platform fake Codex executable powered by the current Python interpreter."""
    py_script = tmp_path / "fake_codex.py"
    py_script.write_text(script_body, encoding="utf-8")

    if os.name == "nt":
        wrapper = tmp_path / "fake_codex.cmd"
        wrapper.write_text(
            f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n',
            encoding="utf-8",
        )
        return str(wrapper)

    wrapper = tmp_path / "fake_codex.sh"
    wrapper.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{py_script}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return str(wrapper)


def test_build_codex_command_modes(tmp_path: Path) -> None:
    ro = build_codex_command(
        "codex",
        workspace=tmp_path,
        writable=False,
        writable_args=["--sandbox", "workspace-write"],
        extra_args=["--model", "o3"],
    )
    assert ro == [
        "codex",
        "exec",
        "--sandbox",
        "read-only",
        "--color",
        "never",
        "--skip-git-repo-check",
        "-c",
        'approval_policy="never"',
        "-C",
        str(tmp_path),
        "--model",
        "o3",
        "-",
    ]

    rw = build_codex_command(
        "codex",
        writable=True,
        writable_args=["--sandbox", "workspace-write"],
        extra_args=[],
        skip_git_repo_check=False,
        non_interactive_approval=False,
    )
    assert rw == ["codex", "exec", "--sandbox", "workspace-write", "--color", "never", "-"]


def test_round_tracker_persistence_and_reset(tmp_path: Path) -> None:
    tracker = RoundTracker(tmp_path)
    assert tracker.check_and_increment("TASK-01", max_rounds=2) == (True, 1)
    assert tracker.check_and_increment("TASK-01", max_rounds=2) == (True, 2)
    assert tracker.check_and_increment("TASK-01", max_rounds=2) == (False, 2)

    # New instance sees persisted count
    tracker2 = RoundTracker(tmp_path)
    assert tracker2.get_count("TASK-01") == 2
    assert tracker2.reset("TASK-01") == 2
    assert tracker2.check_and_increment("TASK-01", max_rounds=2) == (True, 1)


def test_codex_sync_run_logging_and_circuit_breaker(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fake_bin = _create_fake_codex(
        tmp_path,
        """
import sys
prompt = sys.stdin.read()
print("ARGS:", " ".join(sys.argv[1:]))
print("PROMPT_HAS_GUARD:", "[DUAL-AGENT-MCP SAFETY CONSTRAINTS" in prompt)
print("中文审查通过：OK")
""".strip(),
    )

    cfg = BridgeConfig(
        workspace=workspace,
        state_dir=tmp_path / "state",
        logs_dir=tmp_path / "logs",
        max_rounds=2,
        codex_bin=fake_bin,
        allowed_write_paths=["docs/reviews/"],
        forbidden_paths=["data/raw/"],
    )
    runner = CodexRunner(cfg)

    r1 = runner.run_sync("T-100", "Check docs.", writable=False, timeout_sec=30)
    assert r1["status"] == "ok"
    assert r1["round"] == 1
    assert r1["exit_code"] == 0
    assert "--sandbox read-only" in r1["output"]
    assert "PROMPT_HAS_GUARD: True" in r1["output"]
    assert "中文审查通过：OK" in r1["output"]
    log_path = Path(r1["log_path"])
    assert log_path.is_file()
    assert "中文审查通过：OK" in log_path.read_text(encoding="utf-8")

    r2 = runner.run_sync("T-100", "Second check.", writable=True, timeout_sec=30)
    assert r2["status"] == "ok"
    assert r2["round"] == 2
    assert "--sandbox workspace-write" in r2["output"]

    # 3rd call must be blocked by circuit breaker
    r3 = runner.run_sync("T-100", "Third check.", writable=False, timeout_sec=30)
    assert r3["status"] == "blocked"
    assert "[BLOCKED]" in r3["message"]

    # Reset unlocks
    reset_res = runner.reset_rounds("T-100")
    assert reset_res["previous_count"] == 2
    r4 = runner.run_sync("T-100", "Post-reset check.", writable=False, timeout_sec=30)
    assert r4["status"] == "ok"
    assert r4["round"] == 1


def test_codex_sync_detects_git_boundary_violation(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    subprocess.run(["git", "-C", str(workspace), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(workspace), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(workspace), "config", "user.name", "T"], check=True)
    (workspace / "data" / "raw").mkdir(parents=True)
    (workspace / "data" / "raw" / "input.txt").write_text("clean\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(workspace), "add", "."], check=True)
    subprocess.run(["git", "-C", str(workspace), "commit", "-m", "init"], check=True, capture_output=True)

    fake_bin = _create_fake_codex(
        tmp_path,
        """
from pathlib import Path
Path("data/raw/input.txt").write_text("modified by rogue agent\\n", encoding="utf-8")
print("done")
""".strip(),
    )

    cfg = BridgeConfig(
        workspace=workspace,
        state_dir=tmp_path / "state",
        logs_dir=tmp_path / "logs",
        codex_bin=fake_bin,
        allowed_write_paths=["docs/"],
        forbidden_paths=["data/raw/"],
        enforce_git_boundary_check=True,
    )
    res = CodexRunner(cfg).run_sync("T-VIOL", "Review.", writable=True, timeout_sec=30)
    assert res["status"] == "ok"
    assert any("FORBIDDEN_PATH_TOUCHED: data/raw/input.txt" in v for v in res["boundary_violations"])


def test_codex_async_job_lifecycle(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fake_bin = _create_fake_codex(
        tmp_path,
        """
import sys, time
_ = sys.stdin.read()
time.sleep(0.2)
print("异步校验完成：无异常")
""".strip(),
    )
    cfg = BridgeConfig(
        workspace=workspace,
        state_dir=tmp_path / "state",
        logs_dir=tmp_path / "logs",
        max_rounds=2,
        codex_bin=fake_bin,
    )
    runner = CodexRunner(cfg)
    started = runner.start_job("ASYNC-1", "Run long verification.", writable=False)
    assert started["status"] == "started"
    job_id = started["job_id"]

    final = None
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        status = runner.check_job(job_id)
        if status["status"] != "running":
            final = status
            break
        time.sleep(0.15)

    assert final is not None
    assert final["status"] == "completed"
    assert final["exit_code"] == 0
    assert "异步校验完成：无异常" in final["output_tail"]

    missing = runner.check_job("nonexistent-job-id")
    assert missing["status"] == "not_found"


def test_codex_sync_timeout_terminates_process_tree(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fake_bin = _create_fake_codex(
        tmp_path,
        """
import sys, time
_ = sys.stdin.read()
print("starting slow task", flush=True)
time.sleep(30)
""".strip(),
    )
    from dual_agent_mcp.codex_runner import run_process_with_timeout

    started = time.monotonic()
    exit_code, _out, _err, timed_out = run_process_with_timeout(
        [fake_bin],
        prompt="hello",
        cwd=workspace,
        env=dict(os.environ),
        timeout_sec=1,
    )
    elapsed = time.monotonic() - started
    assert timed_out is True
    assert exit_code is None
    assert elapsed < 8.0


def test_build_codex_subprocess_env_strips_bridge_venv(tmp_path: Path) -> None:
    from dual_agent_mcp.codex_runner import build_codex_subprocess_env

    fake_venv = tmp_path / "bridge" / ".venv"
    venv_scripts = fake_venv / ("Scripts" if os.name == "nt" else "bin")
    host_bin = tmp_path / "host_python"
    base_env = {
        "VIRTUAL_ENV": str(fake_venv),
        "PATH": os.pathsep.join([str(venv_scripts), str(host_bin)]),
        "OTHER": "keep-me",
    }

    cleaned = build_codex_subprocess_env(base_env)
    assert "VIRTUAL_ENV" not in cleaned
    assert cleaned["PYTHONIOENCODING"] == "utf-8"
    assert cleaned["PYTHONUTF8"] == "1"
    assert cleaned["OTHER"] == "keep-me"
    path_entries = cleaned["PATH"].split(os.pathsep)
    assert str(venv_scripts) not in path_entries
    assert str(host_bin) in path_entries
