# Contributing to `dual-agent-mcp`

Contributions, bug reports, and ideas are welcome!

## Development Setup

```bash
git clone https://github.com/BigDaddy118/dual-agent-mcp.git
cd dual-agent-mcp
uv sync --extra dev
```

## Running Checks Locally

```bash
uv run ruff check .
uv run pytest -v
```

## Guidelines

- Keep the repository 100% generic — never commit personal paths, local logs (`logs/`), runtime state (`state/`), or API keys.
- Preserve Stdio MCP purity: never print debug logs to `stdout` when running in MCP server mode (use `stderr` or log files).
- Add unit tests for any new safety rule, runner option, or CLI/MCP behavior.
- Ensure cross-platform compatibility (Windows `.cmd`/UTF-8, macOS, and Linux).
