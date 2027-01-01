# Security Policy

## Security Model & Guardrails

`dual-agent-mcp` is designed to reduce risks when orchestrating multiple AI agents on local or cloud workspaces:

1. **Read-Only by Default**: Synchronous Codex audits default to `--sandbox read-only`.
2. **Configurable Write Boundaries + Git Verification**: Writable runs inject explicit allowed/forbidden scope constraints and optionally inspect post-run `git status` diffs to flag any out-of-scope or forbidden file modifications.
3. **Locked Workspace Root**: Child processes always run with `cwd` locked to the configured workspace directory.
4. **Circuit Breaker**: Per-task automated invocation limits (`max_rounds`, default `2`) prevent runaway agent loops and token burn.
5. **Sanitized Text-Only Polish Boundary**: `text_polish` has no filesystem access and rejects local paths (Windows/POSIX/UNC), raw data/secret file extensions, dense tabular/JSONL dumps, credential patterns, and oversized inputs before any outbound HTTP call. Audit logs for polish calls record metadata only and never persist raw text bodies.
6. **Zero Hardcoded Secrets**: API keys are loaded strictly from environment variables.

## Important Boundaries

- **Proprietary / Sensitive Raw Data**: If you work with confidential enterprise datasets, keep execution in **local mode** and configure `forbidden_paths` to protect raw data directories. Never upload confidential raw datasets to third-party cloud APIs or public cloud containers.
- **Process Isolation**: In local mode, `codex exec` runs under Codex CLI's own sandbox flags. For multi-tenant or untrusted code execution, always run inside an isolated container or micro-VM.

## Reporting a Vulnerability

Please report security issues privately by opening a GitHub Security Advisory on `BigDaddy118/dual-agent-mcp` rather than posting exploit details in a public issue.
