"""Stdio MCP server exposing dual-agent-mcp tools via FastMCP."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ModuleNotFoundError:  # pragma: no cover - mcp 1.x fallback
    from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[no-redef]

from .codex_runner import CodexRunner
from .config import BridgeConfig, load_config
from .polish_client import PolishClient


def _configure_stderr_logging() -> None:
    """Keep stdout strictly reserved for JSON-RPC frames; route all logs to stderr."""
    logging.basicConfig(
        level=logging.WARNING,
        stream=sys.stderr,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )


def format_codex_sync_result(result: dict[str, Any]) -> str:
    """Format a synchronous Codex result into a clear, LLM-friendly report."""
    status = result.get("status", "unknown")
    if status == "blocked":
        return str(result.get("message", "[BLOCKED]"))

    tag = {
        "ok": "[OK]",
        "failed": "[FAILED]",
        "timed_out": "[TIMED_OUT]",
    }.get(status, f"[{status.upper()}]")

    lines = [
        f"{tag} task_id={result.get('task_id')} | round={result.get('round')}/{result.get('max_rounds')} "
        f"| mode={result.get('mode')} | exit_code={result.get('exit_code')} "
        f"| duration={result.get('duration_sec')}s",
        f"log_path: {result.get('log_path')}",
    ]
    if result.get("error"):
        lines.append(f"error: {result['error']}")
    violations = result.get("boundary_violations") or []
    if violations:
        lines.append("[BOUNDARY_VIOLATION] Post-run git check detected out-of-scope file changes:")
        lines.extend(f"  - {v}" for v in violations)
    output = result.get("output") or ""
    if output:
        lines.append("\n--- Codex Output ---\n" + output)
    stderr_tail = result.get("stderr_tail") or ""
    if stderr_tail and status != "ok":
        lines.append("\n--- Stderr Tail ---\n" + stderr_tail)
    return "\n".join(lines)


def format_job_started(result: dict[str, Any]) -> str:
    if result.get("status") == "blocked":
        return str(result.get("message", "[BLOCKED]"))
    return (
        f"[STARTED] job_id={result.get('job_id')} | task_id={result.get('task_id')} "
        f"| round={result.get('round')}/{result.get('max_rounds')} "
        f"| mode={result.get('mode')} | pid={result.get('pid')}\n"
        f"log_path: {result.get('log_path')}\n"
        "Use codex_check_job(job_id) to inspect progress and collect final output."
    )


def format_job_status(result: dict[str, Any]) -> str:
    status = result.get("status", "unknown")
    if status == "not_found":
        return f"[NOT_FOUND] {result.get('message')}"
    lines = [
        f"[{status.upper()}] job_id={result.get('job_id')} | task_id={result.get('task_id')} "
        f"| mode={result.get('mode')} | exit_code={result.get('exit_code')} "
        f"| duration={result.get('duration_sec')}s",
        f"started_at: {result.get('started_at')} | finished_at: {result.get('finished_at')}",
        f"log_path: {result.get('log_path')}",
    ]
    if result.get("error"):
        lines.append(f"error: {result['error']}")
    violations = result.get("boundary_violations") or []
    if violations:
        lines.append("[BOUNDARY_VIOLATION] Post-run git check detected out-of-scope file changes:")
        lines.extend(f"  - {v}" for v in violations)
    tail = result.get("output_tail") or ""
    if tail:
        lines.append("\n--- Log Tail ---\n" + tail)
    return "\n".join(lines)


def format_polish_result(result: dict[str, Any]) -> str:
    status = result.get("status", "unknown")
    if status != "ok":
        return str(result.get("message", f"[{status.upper()}]"))
    lines = [
        f"[OK] goal={result.get('goal')} | model={result.get('model')} "
        f"| chars={result.get('input_chars')}->{result.get('output_chars')} "
        f"| duration={result.get('duration_sec')}s",
        "",
        str(result.get("text", "")),
    ]
    return "\n".join(lines)


def create_server(config: BridgeConfig | None = None) -> Any:
    """Create and wire the MCP server with all 5 dual-agent-mcp tools."""
    cfg = config or load_config()
    runner = CodexRunner(cfg)
    polisher = PolishClient(cfg)

    mcp = _MCPServer("dual-agent-mcp")

    @mcp.tool()
    def codex_run(
        task_id: str,
        instruction: str,
        writable: bool = False,
        timeout_sec: int = 240,
    ) -> str:
        """Run a synchronous Codex CLI audit or planning task inside the locked workspace.

        Defaults to read-only sandbox mode (`writable=False`). Subject to the per-task
        round circuit breaker and configured write-boundary guardrails.
        """
        try:
            result = runner.run_sync(
                task_id=task_id,
                instruction=instruction,
                writable=writable,
                timeout_sec=timeout_sec,
            )
            return format_codex_sync_result(result)
        except Exception as exc:  # noqa: BLE001
            return f"[ERROR] {type(exc).__name__}: {exc}"

    @mcp.tool()
    def codex_start_job(
        task_id: str,
        instruction: str,
        writable: bool = True,
    ) -> str:
        """Start an asynchronous long-running Codex verification job without hitting MCP timeouts.

        Returns immediately with `job_id` and `log_path`. Poll completion with `codex_check_job`.
        """
        try:
            result = runner.start_job(
                task_id=task_id,
                instruction=instruction,
                writable=writable,
            )
            return format_job_started(result)
        except Exception as exc:  # noqa: BLE001
            return f"[ERROR] {type(exc).__name__}: {exc}"

    @mcp.tool()
    def codex_check_job(job_id: str) -> str:
        """Check the status, exit code, boundary checks, and log tail of an async Codex job."""
        try:
            result = runner.check_job(job_id=job_id)
            return format_job_status(result)
        except Exception as exc:  # noqa: BLE001
            return f"[ERROR] {type(exc).__name__}: {exc}"

    @mcp.tool()
    def codex_reset_rounds(task_id: str) -> str:
        """Reset the automated round counter for `task_id` after explicit human approval."""
        try:
            result = runner.reset_rounds(task_id=task_id)
            return (
                f"[RESET] task_id={result['task_id']} | previous_count={result['previous_count']} "
                f"| current_count=0/{result['max_rounds']}"
            )
        except Exception as exc:  # noqa: BLE001
            return f"[ERROR] {type(exc).__name__}: {exc}"

    @mcp.tool()
    def text_polish(
        draft_text: str,
        goal: str = "academic_polish",
        extra_notes: str = "",
    ) -> str:
        """Polish sanitized plain text or check pure mathematical derivations via DeepSeek / OpenAI-compatible API.

        Supported default goals: `academic_polish`, `patent_cn`, `math_check`, `technical_en`.
        Rejects file paths, raw tabular dumps, secrets, and oversized inputs before any network call.
        """
        try:
            result = polisher.polish(
                draft_text=draft_text,
                goal=goal,
                extra_notes=extra_notes,
            )
            return format_polish_result(result)
        except Exception as exc:  # noqa: BLE001
            return f"[ERROR] {type(exc).__name__}: {exc}"

    return mcp


def run_stdio_server(config_path: str | Path | None = None) -> None:
    """Start the dual-agent-mcp Stdio MCP server."""
    _configure_stderr_logging()
    cfg = load_config(config_path)
    server = create_server(cfg)
    server.run(transport="stdio")


def main() -> None:
    """Direct script entry point for `dual-agent-mcp-server`."""
    run_stdio_server()


if __name__ == "__main__":
    main()
