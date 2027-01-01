"""Tests for config loading, write-boundary injection, git boundary checks, and polish guards."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from dual_agent_mcp.config import load_config
from dual_agent_mcp.safety import (
    build_guarded_instruction,
    snapshot_git_workspace,
    validate_polish_input,
    verify_git_boundaries,
)


def test_load_config_toml_and_env_overrides(tmp_path: Path) -> None:
    ws_dir = tmp_path / "target_repo"
    ws_dir.mkdir()
    cfg_file = tmp_path / "bridge.toml"
    cfg_file.write_text(
        """
[bridge]
workspace = "./target_repo"
state_dir = "./my_state"
logs_dir = "./my_logs"
max_rounds = 3
default_timeout_sec = 180

[codex]
bin = "custom-codex"
writable_args = ["--full-auto"]

[boundaries]
allowed_write_paths = ["docs/reviews/", "audit/"]
forbidden_paths = ["data/raw/", ".env"]
enforce_git_boundary_check = true

[polish]
base_url = "http://127.0.0.1:11434/v1"
model = "qwen2.5:14b"
max_chars = 6000

[polish.goals]
custom_goal = "Rewrite concisely."
""".strip(),
        encoding="utf-8",
    )

    cfg = load_config(
        cfg_file,
        env={"BRIDGE_MAX_ROUNDS": "4", "DEEPSEEK_MODEL": "deepseek-reasoner"},
        cwd=tmp_path,
    )
    assert cfg.workspace == ws_dir.resolve()
    assert cfg.state_dir == (tmp_path / "my_state").resolve()
    assert cfg.logs_dir == (tmp_path / "my_logs").resolve()
    assert cfg.max_rounds == 4  # env override wins
    assert cfg.codex_bin == "custom-codex"
    assert cfg.codex_writable_args == ["--full-auto"]
    assert cfg.allowed_write_paths == ["docs/reviews/", "audit/"]
    assert cfg.forbidden_paths == ["data/raw/", ".env"]
    assert cfg.polish_model == "deepseek-reasoner"  # env override wins
    assert cfg.is_local_polish_endpoint() is True
    assert "custom_goal" in cfg.polish_goals


def test_build_guarded_instruction_modes(tmp_path: Path) -> None:
    ro_prompt = build_guarded_instruction(
        "Check README consistency.",
        workspace=tmp_path,
        writable=False,
        allowed_write_paths=["docs/"],
        forbidden_paths=["data/raw/"],
    )
    assert "READ-ONLY AUDIT" in ro_prompt
    assert "MUST NOT create, edit, rename, or delete" in ro_prompt
    assert "Check README consistency." in ro_prompt

    rw_prompt = build_guarded_instruction(
        "Write review notes.",
        workspace=tmp_path,
        writable=True,
        allowed_write_paths=["docs/reviews/"],
        forbidden_paths=["data/raw/", "secrets/"],
    )
    assert "CONTROLLED WRITABLE" in rw_prompt
    assert "docs/reviews/" in rw_prompt
    assert "data/raw/, secrets/" in rw_prompt


def test_git_boundary_verification_detects_forbidden_and_allows_permitted(tmp_path: Path) -> None:
    def run_git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    run_git("init")
    run_git("config", "user.email", "test@example.com")
    run_git("config", "user.name", "Test User")

    (tmp_path / "docs" / "reviews").mkdir(parents=True)
    (tmp_path / "data" / "raw").mkdir(parents=True)
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "docs" / "reviews" / "report.md").write_text("init\n", encoding="utf-8")
    (tmp_path / "data" / "raw" / "sensor.txt").write_text("raw\n", encoding="utf-8")
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    run_git("add", ".")
    run_git("commit", "-m", "initial")

    # Pre-existing dirty file should NOT be blamed on Codex if untouched during the run.
    (tmp_path / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    before = snapshot_git_workspace(tmp_path)
    assert before is not None

    # Allowed edit passes cleanly
    (tmp_path / "docs" / "reviews" / "report.md").write_text("updated review\n", encoding="utf-8")
    violations_ok = verify_git_boundaries(
        tmp_path,
        before,
        allowed_write_paths=["docs/reviews/"],
        forbidden_paths=["data/raw/"],
    )
    assert violations_ok == []

    # Touching a forbidden path AND an outside-allowed path both trigger violations
    (tmp_path / "data" / "raw" / "sensor.txt").write_text("tampered!\n", encoding="utf-8")
    (tmp_path / "src" / "extra.py").write_text("y = 3\n", encoding="utf-8")
    violations_bad = verify_git_boundaries(
        tmp_path,
        before,
        allowed_write_paths=["docs/reviews/"],
        forbidden_paths=["data/raw/"],
    )
    assert any("FORBIDDEN_PATH_TOUCHED: data/raw/sensor.txt" in v for v in violations_bad)
    assert any("OUTSIDE_ALLOWED_SCOPE: src/extra.py" in v for v in violations_bad)


@pytest.mark.parametrize(
    "safe_text",
    [
        "本文提出一种基于分层能量管理策略的控制方法，在典型工况下综合能效提升约 4.2%。",
        "Let J = sum_{k=0}^{N-1} (a * e_k^2 + b * u_k^2), subject to P_min <= P_e <= P_max and SOC(k+1) = SOC(k) - eta * P_b / Q_nom.",
        "Compared with baseline rule-based control, the proposed MPC controller reduces peak bus current oscillation by 18.5%.",
    ],
)
def test_polish_guard_accepts_sanitized_prose_and_math(safe_text: str) -> None:
    assert validate_polish_input(safe_text) is None


@pytest.mark.parametrize(
    ("bad_text", "expected_fragment"),
    [
        ("", "empty"),
        ("Please read C:\\Users\\alice\\data\\log.txt and summarize.", "Windows file path"),
        ("Check D:/projects/secret/input.txt please.", "Windows file path"),
        ("Shared file at \\\\fileserver\\raw\\report.docx", "UNC path"),
        ("Inspect /Users/alice/private/notes.md", "local filesystem path"),
        ("Attached dataset telemetry_2026.csv for analysis.", "raw data/secret filename"),
        ("Here is the spreadsheet rig_summary.xlsx", "raw data/secret filename"),
        ("My token is sk-1234567890abcdefghijklmnop", "private key or API token"),
        (
            "\n".join(
                f"2026-01-01 00:00:{i:02d}, 12.3, 45.6, 78.9, 101.2"
                for i in range(8)
            ),
            "raw tabular/telemetry data dump",
        ),
        ("A" * 12050, "exceeds maximum allowed limit"),
    ],
)
def test_polish_guard_blocks_unsafe_inputs(bad_text: str, expected_fragment: str) -> None:
    reason = validate_polish_input(bad_text, max_chars=12000)
    assert reason is not None
    assert expected_fragment.lower() in reason.lower()
