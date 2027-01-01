# dual-agent-mcp

[English](README.md) | [简体中文](README_CN.md)

**Single-UI multi-agent MCP bridge & CLI** for pairing your foreground AI workspace (**Antigravity, Cursor, Claude Desktop, Windsurf, Cline**, etc.) with an **independent Codex CLI auditor** and an **on-demand sanitized text/math specialist** (DeepSeek or any OpenAI-compatible endpoint) — guarded by 5 configurable safety valves.

Stop copy-pasting between AI desktop apps and eliminate single-model confirmation bias while keeping proprietary raw data strictly protected.

<p align="center">
  <img src="assets/architecture.svg" alt="dual-agent-mcp architecture" width="100%" />
</p>

---

## Why `dual-agent-mcp`?

| Problem | How `dual-agent-mcp` solves it |
|---|---|
| Manual copy-pasting between Antigravity, Codex, and DeepSeek | Orchestrate the entire plan → build → independent audit → polish loop from **one chat UI**. |
| Single-model confirmation bias ("I wrote the code and I say it's right") | Automatically invokes **Codex CLI** as an independent auditor to re-run verification scripts and review diffs. |
| Runaway agent-to-agent loops & token burn | Persistent per-task **circuit breaker** (`max_rounds=2` default) stops automatically with `[BLOCKED]` until a human approves and calls `codex_reset_rounds`. |
| Heavy verification scripts timing out MCP calls | Async background worker (`codex_start_job` + `codex_check_job`) persists state & full UTF-8 logs across processes. |
| Accidental writes to raw datasets or secret files | Defaults to `--sandbox read-only`; writable mode injects hard scope constraints + verifies post-run `git status` diffs. |
| Leaking local paths or proprietary tables to external text APIs | `text_polish` has **zero filesystem access** and blocks file paths, raw CSV/TSV/JSONL dumps, secrets, and oversized inputs before any HTTP request. |
| Local `stdio` MCP doesn't transfer into cloud containers | **Same-core dual entrypoints**: Stdio **MCP Server** locally + **CLI** (`dual-agent-mcp run/start/check/polish`) inside cloud/remote containers (e.g., Antigravity Remote). |

---

## The 5 Tools (Exposed via Both MCP & CLI)

1. **`codex_run(task_id, instruction, writable=False, timeout_sec=240)`**  
   Synchronous guarded `codex exec` call. Ideal for 1–4 minute scoping, code/math review, and updating review notes. Defaults to `--sandbox read-only`.
2. **`codex_start_job(task_id, instruction, writable=True)`**  
   Launches a detached background worker for long-running verification scripts and returns `job_id` + `log_path` immediately.
3. **`codex_check_job(job_id)`**  
   Polls job status, exit code, duration, post-run git boundary warnings, and UTF-8 log tail.
4. **`codex_reset_rounds(task_id)`**  
   Resets the circuit-breaker round count for `task_id` after explicit human sign-off.
5. **`text_polish(draft_text, goal="academic_polish", extra_notes="")`**  
   On-demand sanitized plain-text specialist for DeepSeek or any OpenAI-compatible endpoint (Ollama / vLLM / LM Studio). Built-in goals:
   - `academic_polish` — publication-grade academic editing without fabricating data
   - `patent_cn` — Chinese invention / utility-model patent disclosure refinement
   - `math_check` — step-by-step mathematical & control-theory derivation review
   - `technical_en` — crisp English engineering prose editing
   - Extensible via `[polish.goals]` in TOML

---

## Quick Start (3 Minutes)

### Prerequisites

- Python 3.11+ and [`uv`](https://docs.astral.sh/uv/)
- Node.js + OpenAI Codex CLI:
  ```bash
  npm install -g @openai/codex
  codex --version
  ```
  - **Local desktop usage**: reuses your existing `~/.codex` login (or run `codex login` once).
  - **Headless / cloud usage**: set `OPENAI_API_KEY`.
- *(Optional)* DeepSeek API key (`DEEPSEEK_API_KEY`) or a local OpenAI-compatible endpoint (e.g., Ollama at `http://127.0.0.1:11434/v1`). Leaving it unconfigured gracefully degrades `text_polish` without affecting any Codex tools.

### 1. Clone & Verify

```bash
git clone https://github.com/BigDaddy118/dual-agent-mcp.git
cd dual-agent-mcp
uv sync --extra dev
uv run dual-agent-mcp doctor
```

### 2. Configure Your Project Boundaries (Optional, Recommended)

Copy [bridge.example.toml](bridge.example.toml) to a private location (or `bridge.local.toml`, which is git-ignored) and declare your target workspace, allowed write directories, and forbidden directories:

```toml
[bridge]
workspace = "/path/to/your-project"
state_dir = "./state"
logs_dir = "./logs"
max_rounds = 2

[boundaries]
allowed_write_paths = ["docs/reviews/", "audit/"]
forbidden_paths = ["data/raw/", "secrets/", ".env"]
enforce_git_boundary_check = true

[polish]
base_url = "https://api.deepseek.com"
model = "deepseek-chat"
api_key_env = "DEEPSEEK_API_KEY"
```

### 3. Register as an MCP Server (Antigravity / Cursor / Claude Desktop)

Add `dual_agent_mcp` to your client's `mcp_config.json` (e.g., `~/.gemini/config/mcp_config.json` for Antigravity):

```json
{
  "mcpServers": {
    "dual_agent_mcp": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/dual-agent-mcp",
        "run",
        "dual-agent-mcp",
        "serve"
      ],
      "env": {
        "DUAL_AGENT_CONFIG": "/path/to/your-private-config.toml"
      }
    }
  }
}
```

> **Security Tip**: Store `DEEPSEEK_API_KEY` (and `OPENAI_API_KEY` if used) in your OS user environment variables rather than plaintext inside `mcp_config.json`.

---

## Using in Antigravity Remote / Cloud Containers (CLI Mode)

Local `stdio` MCP servers do not automatically attach to isolated cloud containers. Because `dual-agent-mcp` ships an identical **CLI entrypoint** sharing the exact same safety engine, you can run the full dual-agent audit loop inside cloud workspaces (such as Antigravity **Remote**) with zero extra hosting:

1. Copy [templates/antigravity/environment.json](templates/antigravity/environment.json) into your repository's `.agents/environment.json` (or run `/env-setup`).
2. Add `OPENAI_API_KEY` (and optional `DEEPSEEK_API_KEY`) in **Project Settings → Environment / Network Secrets**.
3. Copy [templates/skills/dual-agent-relay/SKILL.md](templates/skills/dual-agent-relay/SKILL.md) into your skills folder so your foreground agent knows the SOP.
4. Invoke via terminal:
   ```bash
   dual-agent-mcp doctor --json
   dual-agent-mcp run --task-id PR-42 "Verify unit test coverage and check edge cases."
   dual-agent-mcp start --task-id PR-42 "Run the full benchmark suite and write review notes."
   dual-agent-mcp check --job-id <job_id>
   dual-agent-mcp polish --goal math_check "Verify J = sum(a*e_k^2 + b*u_k^2) ..."
   ```

---

## Built-in Safety Valves

1. **Circuit Breaker (`state/rounds.json`)**: Hard limit per `task_id` (default `2`) prevents infinite back-and-forth loops.
2. **Write-Boundary Injection + Post-Run Git Verification**: Every prompt carries explicit read-only or allowed/forbidden path constraints; writable runs snapshot `git status --porcelain=v1 -z` before and after to flag any `FORBIDDEN_PATH_TOUCHED` or `OUTSIDE_ALLOWED_SCOPE` changes.
3. **Locked Workspace `cwd`**: Subprocesses always run inside the configured workspace root.
4. **Sanitized Text-Only Polish Guard**: Blocks Windows/POSIX/UNC paths, raw data/secret extensions (`.csv`, `.xlsx`, `.parquet`, `.env`, `.pem`, ...), dense multi-row CSV/TSV/JSONL telemetry dumps, secret key patterns, and oversized text (`> 12,000` chars). Audit logs for polish calls store **metadata only** (never raw text bodies).
5. **Cross-Platform & Stdio Purity**: Auto-resolves `codex.cmd` on Windows, forces UTF-8 I/O, passes prompts over stdin (avoiding Windows command-line length and escaping pitfalls), and keeps `stdout` strictly clean for MCP JSON-RPC frames.

---

## Development & Tests

```bash
uv sync --extra dev
uv run ruff check .
uv run pytest -v
```

## License

[MIT](LICENSE)
