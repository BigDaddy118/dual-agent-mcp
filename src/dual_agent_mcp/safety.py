"""Safety valves: write-boundary injection, git boundary verification, and polish input guards."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

# Local filesystem path patterns
_WIN_DRIVE_PATH_RE = re.compile(r"""(?:^|[\s"'(\[=:,;])([A-Za-z]:[\\/][^\s"'\])<>]+)""")
_UNC_PATH_RE = re.compile(r"""(?:^|[\s"'(\[=:,;])(\\\\[A-Za-z0-9._-]+\\[^\s"'\])<>]+)""")
_POSIX_ABS_PATH_RE = re.compile(
    r"""(?:^|[\s"'(\[=:,;])(/(?:Users|home|etc|var|tmp|opt|mnt|Volumes|root|srv|proc)/[^\s"'\])<>]+)"""
)
_DATA_FILE_EXT_RE = re.compile(
    r"""(?i)(?:^|[\s"'(\[=:,;/\\])[\w.\-]+\.(?:csv|tsv|xlsx|xls|xlsm|parquet|feather|hdf5|h5|mat|sqlite|sqlite3|db|env|pem|key|p12)(?:$|[\s"')\],;:])"""
)

# Obvious secret patterns
_SECRET_RE = re.compile(
    r"(?:-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{20,}\b|\bgh[po]_[A-Za-z0-9]{20,}\b)"
)

# Tabular numeric cell pattern (numbers, timestamps, hex/IDs, NaN)
_NUMERIC_CELL_RE = re.compile(
    r"^(?:[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?|nan|null|none|na|-|)$",
    re.IGNORECASE,
)


def _normalize_rel_prefix(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _matches_prefix(rel_path: str, prefix: str) -> bool:
    norm_path = _normalize_rel_prefix(rel_path).lower()
    norm_prefix = _normalize_rel_prefix(prefix).lower()
    if not norm_prefix:
        return False
    if norm_prefix.endswith("/"):
        return norm_path.startswith(norm_prefix) or norm_path == norm_prefix.rstrip("/")
    return norm_path == norm_prefix or norm_path.startswith(norm_prefix + "/")


def validate_workspace(workspace: Path) -> Path:
    """Ensure the locked workspace directory exists and is a directory."""
    resolved = workspace.expanduser().resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"Configured workspace does not exist or is not a directory: {resolved}")
    return resolved


def build_guarded_instruction(
    instruction: str,
    *,
    workspace: Path,
    writable: bool,
    allowed_write_paths: Sequence[str],
    forbidden_paths: Sequence[str],
) -> str:
    """Prepend hard write-boundary constraints to every Codex instruction."""
    cleaned_instruction = instruction.strip()
    if not cleaned_instruction:
        raise ValueError("instruction must not be empty.")

    lines = [
        "[DUAL-AGENT-MCP SAFETY CONSTRAINTS — STRICTLY ENFORCED]",
        f"- Locked workspace root: {workspace}",
        "- Do not access, modify, or reference files outside this workspace.",
    ]
    if not writable:
        lines.extend(
            [
                "- Execution mode: READ-ONLY AUDIT.",
                "- You MUST NOT create, edit, rename, or delete any file in the repository.",
            ]
        )
    else:
        lines.append("- Execution mode: CONTROLLED WRITABLE.")
        if allowed_write_paths:
            allowed_str = ", ".join(allowed_write_paths)
            lines.append(
                f"- Permitted write scope ONLY: {allowed_str} "
                "(and any explicit review target named in the task below)."
            )
        else:
            lines.append(
                "- Modify ONLY the files explicitly required by the task below; keep diffs minimal."
            )
        if forbidden_paths:
            forbidden_str = ", ".join(forbidden_paths)
            lines.append(
                f"- STRICTLY FORBIDDEN (NEVER modify, overwrite, or delete): {forbidden_str}."
            )

    lines.append("[END SAFETY CONSTRAINTS]")
    return "\n".join(lines) + "\n\n" + cleaned_instruction


def snapshot_git_workspace(workspace: Path) -> dict[str, tuple[str, int, int]] | None:
    """Capture git status + (mtime_ns, size) snapshot for boundary checks.

    Returns None when workspace is not a git repository or git is unavailable.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(workspace), "status", "--porcelain=v1", "-z", "-uall"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if proc.returncode != 0:
        return None

    snapshot: dict[str, tuple[str, int, int]] = {}
    entries = proc.stdout.split(b"\x00")
    idx = 0
    while idx < len(entries):
        raw_entry = entries[idx]
        idx += 1
        if len(raw_entry) < 4:
            continue
        status_code = raw_entry[:2].decode("utf-8", errors="replace")
        rel_path = raw_entry[3:].decode("utf-8", errors="replace").replace("\\", "/")
        # For renames/copies (-z format), the next NUL-terminated token is the original path.
        if status_code[0] in {"R", "C"} or status_code[1] in {"R", "C"}:
            idx += 1

        full_path = workspace / rel_path
        mtime_ns = -1
        size = -1
        try:
            st = full_path.stat()
            mtime_ns = st.st_mtime_ns
            size = st.st_size
        except OSError:
            pass
        snapshot[rel_path] = (status_code, mtime_ns, size)

    return snapshot


def verify_git_boundaries(
    workspace: Path,
    before_snapshot: dict[str, tuple[str, int, int]] | None,
    *,
    allowed_write_paths: Sequence[str],
    forbidden_paths: Sequence[str],
) -> list[str]:
    """Compare post-run git status against pre-run snapshot and report boundary violations."""
    if before_snapshot is None:
        return []

    after_snapshot = snapshot_git_workspace(workspace)
    if after_snapshot is None:
        return []

    changed_paths: list[str] = []
    for rel_path, after_meta in after_snapshot.items():
        if before_snapshot.get(rel_path) != after_meta:
            changed_paths.append(rel_path)
    for rel_path in before_snapshot:
        if rel_path not in after_snapshot:
            changed_paths.append(rel_path)

    violations: list[str] = []
    for rel_path in sorted(set(changed_paths)):
        if any(_matches_prefix(rel_path, fp) for fp in forbidden_paths):
            violations.append(f"FORBIDDEN_PATH_TOUCHED: {rel_path}")
        elif allowed_write_paths and not any(
            _matches_prefix(rel_path, ap) for ap in allowed_write_paths
        ):
            violations.append(f"OUTSIDE_ALLOWED_SCOPE: {rel_path}")

    return violations


def _looks_like_raw_table_dump(text: str) -> bool:
    """Detect raw CSV/TSV/semicolon/JSONL numeric telemetry dumps."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 6:
        return False

    # Check consecutive delimited numeric rows
    for delim in (",", "\t", ";", "|"):
        consecutive_numeric_rows = 0
        for line in lines:
            cells = [c.strip().strip('"').strip("'") for c in line.split(delim)]
            if len(cells) >= 4:
                numeric_count = sum(1 for c in cells if _NUMERIC_CELL_RE.match(c))
                if numeric_count / len(cells) >= 0.6:
                    consecutive_numeric_rows += 1
                    if consecutive_numeric_rows >= 6:
                        return True
                    continue
            consecutive_numeric_rows = 0

    # Check consecutive JSONL telemetry records
    consecutive_jsonl = 0
    for line in lines:
        if line.startswith("{") and line.endswith("}") and ":" in line and "," in line:
            consecutive_jsonl += 1
            if consecutive_jsonl >= 6:
                return True
        else:
            consecutive_jsonl = 0

    return False


def validate_polish_input(
    draft_text: str,
    *,
    extra_notes: str = "",
    max_chars: int = 12000,
) -> str | None:
    """Validate that polish input is sanitized plain prose/equations, not paths/tables/secrets.

    Returns None when safe, or a human-readable rejection reason when blocked.
    """
    if not draft_text or not draft_text.strip():
        return "Input draft_text is empty."

    combined = f"{draft_text}\n{extra_notes}" if extra_notes else draft_text
    if len(combined) > max_chars:
        return (
            f"Input length ({len(combined)} chars) exceeds maximum allowed limit ({max_chars} chars). "
            "Split into shorter sanitized paragraphs before sending."
        )

    if _SECRET_RE.search(combined):
        return "Detected potential private key or API token in input. Remove secrets before sending."

    if match := _WIN_DRIVE_PATH_RE.search(combined):
        return (
            f"Detected local Windows file path ({match.group(1)!r}). "
            "This tool accepts sanitized plain text only — never pass file paths."
        )

    if match := _UNC_PATH_RE.search(combined):
        return (
            f"Detected network UNC path ({match.group(1)!r}). "
            "This tool accepts sanitized plain text only."
        )

    if match := _POSIX_ABS_PATH_RE.search(combined):
        return (
            f"Detected local filesystem path ({match.group(1)!r}). "
            "This tool accepts sanitized plain text only."
        )

    if match := _DATA_FILE_EXT_RE.search(combined):
        return (
            f"Detected raw data/secret filename reference ({match.group(0).strip()!r}). "
            "Remove raw dataset/credential references and pass sanitized prose only."
        )

    if _looks_like_raw_table_dump(draft_text):
        return (
            "Detected raw tabular/telemetry data dump (dense multi-row numeric CSV/TSV/JSONL). "
            "Summarize or sanitize the findings into prose before calling the polish tool."
        )

    return None
