---
name: dual-agent-relay
description: >-
  Single-UI dual-agent orchestration SOP for pairing a foreground agent
  (Antigravity / Cursor / Claude) with an independent Codex auditor and an
  optional sanitized text/math specialist via dual-agent-mcp (MCP or CLI).
---

# Dual-Agent Relay SOP (`dual-agent-mcp`)

Use this workflow to complete engineering or research tasks in a single chat
interface while maintaining independent code/data verification and strict data
isolation.

## Transport Selection

- **Local workspace (MCP mode)**: Call the registered `dual-agent-mcp` tools
  directly (`codex_run`, `codex_start_job`, `codex_check_job`,
  `codex_reset_rounds`, `text_polish`).
- **Remote / Cloud container (CLI mode)**: Invoke the identical commands via
  terminal (`dual-agent-mcp run`, `start`, `check`, `reset`, `polish`) with
  `--json` if structured parsing is preferred.

## Standard 5-Step Closed Loop

1. **Scope & Specification (Optional for small tasks)**
   - Before major refactors or new experiments, run a read-only `codex_run`
     (`writable=False`) to validate acceptance criteria, edge cases, and
     calculation definitions.
2. **Foreground Execution**
   - Perform data analysis, simulation, figure inspection, implementation, and
     local tests in the foreground agent.
   - Summarize modified files, verification commands, and open questions cleanly.
3. **Independent Verification**
   - Automatically call `codex_run` (for 1–4 minute audits) or
     `codex_start_job` + `codex_check_job` (for heavy test/verification scripts)
     so Codex independently re-runs checks and records review findings inside
     its allowed write scope.
4. **Bounded Rework (Max 1 Auto-Fix Round, Circuit Breaker at 2)**
   - If Codex identifies substantive defects, fix them once in the foreground
     and run one re-audit.
   - Never bypass the circuit breaker (`max_rounds=2`). If `[BLOCKED]` is
     returned, stop immediately and present the remaining disagreement to the
     project owner. Only call `codex_reset_rounds` after explicit approval.
5. **Single Consolidated Delivery**
   - Deliver outputs, figures, file paths, Codex audit conclusions, and any
     items requiring human decisions in one clear summary.

## Optional Sanitized Text & Math Specialist (`text_polish`)

- Invoke `text_polish` **only on demand** (outside the automated audit loop) for:
  - `academic_polish`: Polishing sanitized academic paper excerpts.
  - `patent_cn`: Refining sanitized Chinese patent disclosures.
  - `math_check`: Reviewing pure mathematical models, equations, and control derivations.
  - `technical_en`: Polishing sanitized English technical prose.
- **Strict data red line**: NEVER pass local file paths, raw CSV/Excel/telemetry
  tables, proprietary raw datasets, or credentials to `text_polish`. Always
  sanitize into plain prose or symbolic equations first.
