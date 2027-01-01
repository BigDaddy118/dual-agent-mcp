"""Tests for PolishClient, CLI commands, and FastMCP tool registration."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from dual_agent_mcp.cli import main as cli_main
from dual_agent_mcp.config import BridgeConfig
from dual_agent_mcp.polish_client import PolishClient, build_chat_completions_url
from dual_agent_mcp.server import create_server


def test_build_chat_completions_url() -> None:
    assert (
        build_chat_completions_url("https://api.deepseek.com")
        == "https://api.deepseek.com/chat/completions"
    )
    assert (
        build_chat_completions_url("http://127.0.0.1:11434/v1/")
        == "http://127.0.0.1:11434/v1/chat/completions"
    )
    assert (
        build_chat_completions_url("https://api.deepseek.com/v1/chat/completions")
        == "https://api.deepseek.com/v1/chat/completions"
    )


def test_polish_graceful_degradation_when_unconfigured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DUAL_AGENT_POLISH_API_KEY", raising=False)

    cfg = BridgeConfig(
        workspace=tmp_path,
        state_dir=tmp_path / "state",
        logs_dir=tmp_path / "logs",
        polish_base_url="https://api.deepseek.com",
    )
    res = PolishClient(cfg).polish("这是一段脱敏后的中文学术实验分析段落。")
    assert res["status"] == "not_configured"
    assert "[NOT_CONFIGURED]" in res["message"]
    assert "Codex audit tools continue working unaffected" in res["message"]

    # Ensure raw text is NOT written into polish_audit.jsonl
    audit_file = tmp_path / "logs" / "polish_audit.jsonl"
    assert audit_file.is_file()
    content = audit_file.read_text(encoding="utf-8")
    assert "这是一段脱敏后的中文学术实验分析段落" not in content
    entry = json.loads(content.strip().splitlines()[-1])
    assert entry["status"] == "not_configured"
    assert entry["input_chars"] > 0


def test_polish_blocks_file_path_before_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-test-key")
    cfg = BridgeConfig(
        workspace=tmp_path,
        state_dir=tmp_path / "state",
        logs_dir=tmp_path / "logs",
    )
    res = PolishClient(cfg).polish("请润色 C:\\Users\\bob\\raw_telemetry.csv 里的结果。")
    assert res["status"] == "blocked"
    assert "[BLOCKED]" in res["message"]


def test_polish_success_and_local_keyless_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    captured: dict[str, Any] = {}

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "choices": [
                    {"message": {"content": "润色后的中文技术表达更加凝练准确。"}}
                ]
            }

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, url: str, headers: dict[str, str], json: dict[str, Any]) -> _FakeResponse:
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return _FakeResponse()

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    # Local loopback endpoint should work without API key
    cfg = BridgeConfig(
        workspace=tmp_path,
        state_dir=tmp_path / "state",
        logs_dir=tmp_path / "logs",
        polish_base_url="http://127.0.0.1:11434/v1",
        polish_model="deepseek-r1:14b",
    )
    draft = "该控制策略能够有效降低直流母线电压波动。"
    res = PolishClient(cfg).polish(draft, goal="academic_polish")
    assert res["status"] == "ok"
    assert res["text"] == "润色后的中文技术表达更加凝练准确。"
    assert captured["url"] == "http://127.0.0.1:11434/v1/chat/completions"
    assert "Authorization" not in captured["headers"]

    # Confirm raw text body is NOT persisted to audit log
    audit_text = (tmp_path / "logs" / "polish_audit.jsonl").read_text(encoding="utf-8")
    assert draft not in audit_text
    assert "润色后的中文技术表达" not in audit_text


def test_mcp_server_registers_all_five_tools(tmp_path: Path) -> None:
    cfg = BridgeConfig(
        workspace=tmp_path,
        state_dir=tmp_path / "state",
        logs_dir=tmp_path / "logs",
    )
    server = create_server(cfg)
    tools = server.list_tools()
    if inspect.isawaitable(tools):
        tools = asyncio.run(tools)
    tool_names = {tool.name for tool in tools}
    assert tool_names == {
        "codex_run",
        "codex_start_job",
        "codex_check_job",
        "codex_reset_rounds",
        "text_polish",
    }


def test_cli_doctor_and_reset_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_file = tmp_path / "bridge.toml"
    cfg_file.write_text(
        f"""
[bridge]
workspace = "{tmp_path.as_posix()}"
state_dir = "{(tmp_path / 'state').as_posix()}"
logs_dir = "{(tmp_path / 'logs').as_posix()}"
max_rounds = 2
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(SystemExit):
        cli_main(["doctor", "--config", str(cfg_file), "--json"])
    doctor_out = json.loads(capsys.readouterr().out)
    assert doctor_out["workspace_exists"] is True
    assert doctor_out["max_rounds"] == 2

    with pytest.raises(SystemExit) as exc_info:
        cli_main(["reset", "--config", str(cfg_file), "--task-id", "DEMO-1", "--json"])
    assert exc_info.value.code == 0
    reset_out = json.loads(capsys.readouterr().out)
    assert reset_out["status"] == "reset"
    assert reset_out["task_id"] == "DEMO-1"
