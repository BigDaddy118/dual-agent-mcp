"""Unified CLI for dual-agent-mcp (MCP server + terminal commands for remote/cloud agents)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .codex_runner import CodexRunner, resolve_codex_binary
from .config import load_config
from .polish_client import PolishClient
from .server import (
    format_codex_sync_result,
    format_job_started,
    format_job_status,
    format_polish_result,
    run_stdio_server,
)


def _read_text_arg(inline: str | None, use_stdin: bool, *, label: str) -> str:
    if use_stdin:
        return sys.stdin.read()
    if inline is not None:
        return inline
    raise SystemExit(f"Error: provide {label} as an argument or pass --stdin.")


def _emit(payload: dict[str, Any], formatted: str, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(formatted)
    status = payload.get("status", "ok")
    return 0 if status in {"ok", "started", "completed", "running", "reset"} else 1


def _cmd_doctor(config_path: str | None, as_json: bool) -> int:
    cfg = load_config(config_path)
    codex_resolved: str | None = None
    codex_error: str | None = None
    try:
        codex_resolved = resolve_codex_binary(cfg.codex_bin)
    except FileNotFoundError as exc:
        codex_error = str(exc)

    has_polish_key = bool(cfg.get_polish_api_key())
    local_polish = cfg.is_local_polish_endpoint()
    polish_ready = has_polish_key or local_polish

    report: dict[str, Any] = {
        "status": "ok" if (codex_resolved and cfg.workspace.is_dir()) else "degraded",
        "version": __version__,
        "config_source": cfg.config_source,
        "workspace": str(cfg.workspace),
        "workspace_exists": cfg.workspace.is_dir(),
        "state_dir": str(cfg.state_dir),
        "logs_dir": str(cfg.logs_dir),
        "max_rounds": cfg.max_rounds,
        "codex_bin": codex_resolved or cfg.codex_bin,
        "codex_available": codex_resolved is not None,
        "codex_error": codex_error,
        "allowed_write_paths": cfg.allowed_write_paths,
        "forbidden_paths": cfg.forbidden_paths,
        "enforce_git_boundary_check": cfg.enforce_git_boundary_check,
        "polish_base_url": cfg.polish_base_url,
        "polish_model": cfg.polish_model,
        "polish_api_key_env": cfg.polish_api_key_env,
        "polish_ready": polish_ready,
        "polish_goals": sorted(cfg.polish_goals.keys()),
    }

    lines = [
        f"dual-agent-mcp v{__version__} doctor ({report['status']})",
        f"  config_source : {report['config_source']}",
        f"  workspace     : {report['workspace']} (exists={report['workspace_exists']})",
        f"  state_dir     : {report['state_dir']}",
        f"  logs_dir      : {report['logs_dir']}",
        f"  max_rounds    : {report['max_rounds']}",
        f"  codex_cli     : {report['codex_bin']} (available={report['codex_available']})",
    ]
    if codex_error:
        lines.append(f"  codex_hint    : {codex_error}")
    lines.extend(
        [
            f"  write_allowed : {report['allowed_write_paths'] or ['(task-explicit only)']}",
            f"  write_blocked : {report['forbidden_paths'] or ['(none configured)']}",
            f"  git_check     : {report['enforce_git_boundary_check']}",
            f"  polish        : {report['polish_model']} @ {report['polish_base_url']} (ready={polish_ready})",
            f"  polish_goals  : {', '.join(report['polish_goals'])}",
        ]
    )
    return _emit(report, "\n".join(lines), as_json=as_json)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dual-agent-mcp",
        description="Single-UI dual-agent MCP bridge & CLI with configurable safety valves.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser, *, include_json: bool = True) -> None:
        p.add_argument("--config", default=None, help="Path to bridge TOML config file.")
        if include_json:
            p.add_argument("--json", action="store_true", help="Output structured JSON.")

    p_serve = sub.add_parser("serve", help="Run the Stdio MCP server.")
    add_common(p_serve, include_json=False)

    p_run = sub.add_parser("run", help="Run a synchronous guarded Codex audit/task.")
    add_common(p_run)
    p_run.add_argument("--task-id", required=True, help="Task identifier for round tracking.")
    p_run.add_argument("--writable", action="store_true", help="Allow controlled workspace writes.")
    p_run.add_argument("--timeout", type=int, default=None, help="Timeout in seconds.")
    p_run.add_argument("--stdin", action="store_true", help="Read instruction from stdin.")
    p_run.add_argument("instruction", nargs="?", default=None, help="Instruction text for Codex.")

    p_start = sub.add_parser("start", help="Start an asynchronous background Codex job.")
    add_common(p_start)
    p_start.add_argument("--task-id", required=True, help="Task identifier for round tracking.")
    p_start.add_argument("--read-only", action="store_true", help="Force read-only sandbox.")
    p_start.add_argument("--timeout", type=int, default=1800, help="Async timeout in seconds.")
    p_start.add_argument("--stdin", action="store_true", help="Read instruction from stdin.")
    p_start.add_argument("instruction", nargs="?", default=None, help="Instruction text for Codex.")

    p_check = sub.add_parser("check", help="Check status and output tail of an async Codex job.")
    add_common(p_check)
    p_check.add_argument("--job-id", required=True, help="Job ID returned by `start`.")
    p_check.add_argument("--tail", type=int, default=4000, help="Max tail characters to return.")

    p_reset = sub.add_parser("reset", help="Reset automated round counter for a task_id.")
    add_common(p_reset)
    p_reset.add_argument("--task-id", required=True, help="Task identifier to reset.")

    p_polish = sub.add_parser(
        "polish", help="Polish sanitized plain text or check pure equations via OpenAI-compatible API."
    )
    add_common(p_polish)
    p_polish.add_argument("--goal", default="academic_polish", help="Prompt goal name.")
    p_polish.add_argument("--notes", default="", help="Optional sanitized instructions.")
    p_polish.add_argument("--stdin", action="store_true", help="Read draft text from stdin.")
    p_polish.add_argument("draft_text", nargs="?", default=None, help="Sanitized text to process.")

    p_doctor = sub.add_parser("doctor", help="Inspect config, workspace, Codex CLI, and polish readiness.")
    add_common(p_doctor)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        run_stdio_server(Path(args.config) if args.config else None)
        return

    if args.command == "doctor":
        raise SystemExit(_cmd_doctor(args.config, args.json))

    cfg = load_config(args.config)

    if args.command == "run":
        instruction = _read_text_arg(args.instruction, args.stdin, label="instruction")
        result = CodexRunner(cfg).run_sync(
            task_id=args.task_id,
            instruction=instruction,
            writable=args.writable,
            timeout_sec=args.timeout,
        )
        raise SystemExit(_emit(result, format_codex_sync_result(result), as_json=args.json))

    if args.command == "start":
        instruction = _read_text_arg(args.instruction, args.stdin, label="instruction")
        result = CodexRunner(cfg).start_job(
            task_id=args.task_id,
            instruction=instruction,
            writable=not args.read_only,
            timeout_sec=args.timeout,
        )
        raise SystemExit(_emit(result, format_job_started(result), as_json=args.json))

    if args.command == "check":
        result = CodexRunner(cfg).check_job(job_id=args.job_id, tail_chars=args.tail)
        raise SystemExit(_emit(result, format_job_status(result), as_json=args.json))

    if args.command == "reset":
        result = CodexRunner(cfg).reset_rounds(task_id=args.task_id)
        formatted = (
            f"[RESET] task_id={result['task_id']} | previous_count={result['previous_count']} "
            f"| current_count=0/{result['max_rounds']}"
        )
        raise SystemExit(_emit(result, formatted, as_json=args.json))

    if args.command == "polish":
        text = _read_text_arg(args.draft_text, args.stdin, label="draft_text")
        result = PolishClient(cfg).polish(
            draft_text=text,
            goal=args.goal,
            extra_notes=args.notes,
        )
        raise SystemExit(_emit(result, format_polish_result(result), as_json=args.json))


if __name__ == "__main__":
    main()
