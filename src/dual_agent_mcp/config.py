"""Configuration loader for dual-agent-mcp (TOML + environment overrides)."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_POLISH_GOALS: dict[str, str] = {
    "academic_polish": (
        "You are an expert academic editor. Polish the provided sanitized manuscript excerpt "
        "in clear, natural, publication-grade Chinese (or the input's language). Eliminate "
        "translationese, tighten technical logic, preserve exact terminology, and NEVER "
        "invent numbers, citations, or experimental results."
    ),
    "patent_cn": (
        "You are a senior Chinese patent drafting specialist. Refine the provided sanitized "
        "patent disclosure excerpt (background, technical solution, or beneficial effects) "
        "into rigorous, clear Chinese patent style with well-bounded technical claims and "
        "no fabricated parameters or undisclosed implementations."
    ),
    "math_check": (
        "You are a rigorous applied mathematics and control-theory reviewer. Check the "
        "provided mathematical formulation, equations, error definitions, or control/optimization "
        "derivations step by step for symbol consistency, dimensional correctness, hidden "
        "assumptions, boundary conditions, and algebraic errors. Report issues concretely."
    ),
    "technical_en": (
        "You are a senior technical editor. Polish the provided sanitized technical text "
        "into crisp, idiomatic English suitable for engineering documentation or peer-reviewed "
        "papers without altering quantitative facts or adding unverified claims."
    ),
}

DEFAULT_CODEX_WRITABLE_ARGS: list[str] = ["--sandbox", "workspace-write"]


def _parse_bool(value: str | bool | None, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    norm = value.strip().lower()
    if norm in {"1", "true", "yes", "on"}:
        return True
    if norm in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(value: str | int | None, default: int, *, minimum: int, maximum: int) -> int:
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _parse_path_list(value: str | list[str] | None, default: list[str]) -> list[str]:
    if value is None:
        return list(default)
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    parts = [p.strip() for p in value.replace(";", ",").split(",")]
    return [p for p in parts if p]


def _resolve_path(raw: str | Path, base_dir: Path) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


@dataclass(slots=True)
class BridgeConfig:
    """Resolved runtime configuration for dual-agent-mcp."""

    workspace: Path
    state_dir: Path
    logs_dir: Path
    max_rounds: int = 2
    default_timeout_sec: int = 240
    codex_bin: str = "codex"
    codex_extra_args: list[str] = field(default_factory=list)
    codex_writable_args: list[str] = field(default_factory=lambda: list(DEFAULT_CODEX_WRITABLE_ARGS))
    codex_skip_git_repo_check: bool = True
    codex_non_interactive_approval: bool = True
    allowed_write_paths: list[str] = field(default_factory=list)
    forbidden_paths: list[str] = field(default_factory=list)
    enforce_git_boundary_check: bool = True
    polish_base_url: str = "https://api.deepseek.com"
    polish_model: str = "deepseek-chat"
    polish_api_key_env: str = "DEEPSEEK_API_KEY"
    polish_max_chars: int = 12000
    polish_timeout_sec: int = 90
    polish_goals: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_POLISH_GOALS))
    config_source: str = "defaults/environment"

    def get_polish_api_key(self, env: Mapping[str, str] | None = None) -> str:
        """Read the polish API key strictly from environment variables."""
        environ = os.environ if env is None else env
        for var_name in (self.polish_api_key_env, "DUAL_AGENT_POLISH_API_KEY"):
            if var_name:
                val = environ.get(var_name, "").strip()
                if val:
                    return val
        return ""

    def is_local_polish_endpoint(self) -> bool:
        """Return True when polish_base_url targets loopback (Ollama/vLLM/LM Studio)."""
        host = (urlparse(self.polish_base_url).hostname or "").lower()
        return host in {"localhost", "127.0.0.1", "::1"}

    def ensure_runtime_dirs(self) -> None:
        """Create state and log directories if missing."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)


def _discover_config_file(
    explicit_path: str | Path | None,
    env: Mapping[str, str],
    cwd: Path,
) -> Path | None:
    if explicit_path:
        path = Path(explicit_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Configuration file not found: {path}")
        return path

    env_path = env.get("DUAL_AGENT_CONFIG", "").strip()
    if env_path:
        path = Path(env_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"DUAL_AGENT_CONFIG file not found: {path}")
        return path

    for candidate_name in ("bridge.local.toml", "bridge.toml"):
        candidate = cwd / candidate_name
        if candidate.is_file():
            return candidate.resolve()
    return None


def load_config(
    config_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> BridgeConfig:
    """Load BridgeConfig from optional TOML file merged with environment overrides."""
    environ = os.environ if env is None else env
    work_cwd = (cwd or Path.cwd()).resolve()

    resolved_cfg_file = _discover_config_file(config_path, environ, work_cwd)
    raw: dict[str, Any] = {}
    base_dir = work_cwd
    config_source = "defaults/environment"

    if resolved_cfg_file is not None:
        with resolved_cfg_file.open("rb") as fh:
            raw = tomllib.load(fh)
        base_dir = resolved_cfg_file.parent
        config_source = str(resolved_cfg_file)

    bridge_sec = raw.get("bridge", {}) if isinstance(raw.get("bridge"), dict) else {}
    codex_sec = raw.get("codex", {}) if isinstance(raw.get("codex"), dict) else {}
    bound_sec = raw.get("boundaries", {}) if isinstance(raw.get("boundaries"), dict) else {}
    polish_sec = raw.get("polish", {}) if isinstance(raw.get("polish"), dict) else {}

    workspace_raw = (
        environ.get("DUAL_AGENT_WORKSPACE")
        or environ.get("BRIDGE_WORKSPACE")
        or bridge_sec.get("workspace")
        or "."
    )
    state_raw = (
        environ.get("DUAL_AGENT_STATE_DIR")
        or environ.get("BRIDGE_STATE_DIR")
        or bridge_sec.get("state_dir")
        or "./state"
    )
    logs_raw = (
        environ.get("DUAL_AGENT_LOGS_DIR")
        or environ.get("BRIDGE_LOGS_DIR")
        or bridge_sec.get("logs_dir")
        or "./logs"
    )

    # Resolve relative paths: if set via env var, resolve against work_cwd;
    # if set via TOML, resolve against the TOML file directory.
    ws_base = (
        work_cwd
        if (environ.get("DUAL_AGENT_WORKSPACE") or environ.get("BRIDGE_WORKSPACE"))
        else base_dir
    )
    st_base = (
        work_cwd
        if (environ.get("DUAL_AGENT_STATE_DIR") or environ.get("BRIDGE_STATE_DIR"))
        else base_dir
    )
    lg_base = (
        work_cwd
        if (environ.get("DUAL_AGENT_LOGS_DIR") or environ.get("BRIDGE_LOGS_DIR"))
        else base_dir
    )

    max_rounds = _parse_int(
        environ.get("DUAL_AGENT_MAX_ROUNDS")
        or environ.get("BRIDGE_MAX_ROUNDS")
        or bridge_sec.get("max_rounds"),
        default=2,
        minimum=1,
        maximum=20,
    )
    default_timeout_sec = _parse_int(
        environ.get("DUAL_AGENT_TIMEOUT_SEC") or bridge_sec.get("default_timeout_sec"),
        default=240,
        minimum=10,
        maximum=3600,
    )

    codex_bin = (
        environ.get("DUAL_AGENT_CODEX_BIN")
        or environ.get("CODEX_BIN")
        or str(codex_sec.get("bin", "codex"))
    ).strip() or "codex"

    codex_extra_args = _parse_path_list(codex_sec.get("extra_args"), [])
    codex_writable_args = _parse_path_list(
        codex_sec.get("writable_args"), DEFAULT_CODEX_WRITABLE_ARGS
    )
    codex_skip_git_repo_check = _parse_bool(
        environ.get("DUAL_AGENT_SKIP_GIT_REPO_CHECK"),
        _parse_bool(codex_sec.get("skip_git_repo_check"), True),
    )
    codex_non_interactive_approval = _parse_bool(
        environ.get("DUAL_AGENT_NON_INTERACTIVE_APPROVAL"),
        _parse_bool(codex_sec.get("non_interactive_approval"), True),
    )

    allowed_write_paths = _parse_path_list(
        environ.get("DUAL_AGENT_ALLOWED_WRITE_PATHS"),
        _parse_path_list(bound_sec.get("allowed_write_paths"), []),
    )
    forbidden_paths = _parse_path_list(
        environ.get("DUAL_AGENT_FORBIDDEN_PATHS"),
        _parse_path_list(bound_sec.get("forbidden_paths"), []),
    )
    enforce_git_boundary_check = _parse_bool(
        environ.get("DUAL_AGENT_ENFORCE_GIT_CHECK"),
        _parse_bool(bound_sec.get("enforce_git_boundary_check"), True),
    )

    polish_base_url = (
        environ.get("DUAL_AGENT_POLISH_BASE_URL")
        or environ.get("DEEPSEEK_BASE_URL")
        or str(polish_sec.get("base_url", "https://api.deepseek.com"))
    ).strip().rstrip("/")
    polish_model = (
        environ.get("DUAL_AGENT_POLISH_MODEL")
        or environ.get("DEEPSEEK_MODEL")
        or str(polish_sec.get("model", "deepseek-chat"))
    ).strip() or "deepseek-chat"
    polish_api_key_env = (
        environ.get("DUAL_AGENT_POLISH_API_KEY_ENV")
        or str(polish_sec.get("api_key_env", "DEEPSEEK_API_KEY"))
    ).strip() or "DEEPSEEK_API_KEY"
    polish_max_chars = _parse_int(
        environ.get("DUAL_AGENT_POLISH_MAX_CHARS") or polish_sec.get("max_chars"),
        default=12000,
        minimum=200,
        maximum=100000,
    )
    polish_timeout_sec = _parse_int(
        environ.get("DUAL_AGENT_POLISH_TIMEOUT_SEC") or polish_sec.get("timeout_sec"),
        default=90,
        minimum=5,
        maximum=600,
    )

    goals = dict(DEFAULT_POLISH_GOALS)
    custom_goals = polish_sec.get("goals")
    if isinstance(custom_goals, dict):
        for k, v in custom_goals.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                goals[k.strip()] = v.strip()

    return BridgeConfig(
        workspace=_resolve_path(workspace_raw, ws_base),
        state_dir=_resolve_path(state_raw, st_base),
        logs_dir=_resolve_path(logs_raw, lg_base),
        max_rounds=max_rounds,
        default_timeout_sec=default_timeout_sec,
        codex_bin=codex_bin,
        codex_extra_args=codex_extra_args,
        codex_writable_args=codex_writable_args,
        codex_skip_git_repo_check=codex_skip_git_repo_check,
        codex_non_interactive_approval=codex_non_interactive_approval,
        allowed_write_paths=allowed_write_paths,
        forbidden_paths=forbidden_paths,
        enforce_git_boundary_check=enforce_git_boundary_check,
        polish_base_url=polish_base_url,
        polish_model=polish_model,
        polish_api_key_env=polish_api_key_env,
        polish_max_chars=polish_max_chars,
        polish_timeout_sec=polish_timeout_sec,
        polish_goals=goals,
        config_source=config_source,
    )
