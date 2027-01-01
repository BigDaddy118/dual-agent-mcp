"""Sanitized text-only polishing & formula-review client (DeepSeek / OpenAI-compatible)."""

from __future__ import annotations

import time
from typing import Any

import httpx

from .audit import AuditLogger
from .config import BridgeConfig
from .safety import validate_polish_input


def build_chat_completions_url(base_url: str) -> str:
    """Normalize an OpenAI-compatible base URL into a chat completions endpoint."""
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


class PolishClient:
    """Calls a DeepSeek or OpenAI-compatible endpoint strictly on sanitized plain text."""

    def __init__(self, config: BridgeConfig) -> None:
        self.config = config
        self.audit = AuditLogger(config.logs_dir)

    def polish(
        self,
        draft_text: str,
        *,
        goal: str = "academic_polish",
        extra_notes: str = "",
    ) -> dict[str, Any]:
        """Validate safety guards, then call the configured OpenAI-compatible text specialist."""
        self.config.ensure_runtime_dirs()
        started = time.monotonic()

        goal_key = (goal or "academic_polish").strip()
        system_prompt = self.config.polish_goals.get(goal_key)
        if system_prompt is None:
            available = ", ".join(sorted(self.config.polish_goals))
            return {
                "status": "error",
                "message": f"Unknown goal {goal_key!r}. Available goals: {available}",
            }

        block_reason = validate_polish_input(
            draft_text,
            extra_notes=extra_notes,
            max_chars=self.config.polish_max_chars,
        )
        if block_reason is not None:
            self.audit.write_polish_summary(
                goal=goal_key,
                model=self.config.polish_model,
                base_url=self.config.polish_base_url,
                input_chars=len(draft_text or ""),
                output_chars=0,
                duration_sec=time.monotonic() - started,
                status="blocked",
                detail=block_reason,
            )
            return {
                "status": "blocked",
                "goal": goal_key,
                "message": f"[BLOCKED] {block_reason}",
            }

        api_key = self.config.get_polish_api_key()
        is_local = self.config.is_local_polish_endpoint()
        if not api_key and not is_local:
            hint = (
                f"[NOT_CONFIGURED] Text polish endpoint ({self.config.polish_base_url}) requires "
                f"environment variable {self.config.polish_api_key_env!r} (or DUAL_AGENT_POLISH_API_KEY). "
                "Set the key in your user environment, or point DUAL_AGENT_POLISH_BASE_URL to a local "
                "OpenAI-compatible server (e.g. http://127.0.0.1:11434/v1). "
                "Codex audit tools continue working unaffected."
            )
            self.audit.write_polish_summary(
                goal=goal_key,
                model=self.config.polish_model,
                base_url=self.config.polish_base_url,
                input_chars=len(draft_text),
                output_chars=0,
                duration_sec=time.monotonic() - started,
                status="not_configured",
                detail=f"Missing env var {self.config.polish_api_key_env}",
            )
            return {
                "status": "not_configured",
                "goal": goal_key,
                "message": hint,
            }

        user_content = draft_text.strip()
        if extra_notes and extra_notes.strip():
            user_content = f"Additional instructions:\n{extra_notes.strip()}\n\nText:\n{user_content}"

        endpoint = build_chat_completions_url(self.config.polish_base_url)
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload = {
            "model": self.config.polish_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.2 if goal_key == "math_check" else 0.4,
        }

        try:
            with httpx.Client(timeout=self.config.polish_timeout_sec) as client:
                response = client.post(endpoint, headers=headers, json=payload)
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPError as exc:
            duration = time.monotonic() - started
            err_msg = f"HTTP error calling {endpoint}: {exc}"
            self.audit.write_polish_summary(
                goal=goal_key,
                model=self.config.polish_model,
                base_url=self.config.polish_base_url,
                input_chars=len(draft_text),
                output_chars=0,
                duration_sec=duration,
                status="error",
                detail=type(exc).__name__,
            )
            return {
                "status": "error",
                "goal": goal_key,
                "message": f"[ERROR] {err_msg}",
            }

        choices = data.get("choices") or []
        message_obj = choices[0].get("message", {}) if choices else {}
        polished_text = str(message_obj.get("content") or "").strip()
        reasoning_text = str(message_obj.get("reasoning_content") or "").strip()
        duration = time.monotonic() - started

        self.audit.write_polish_summary(
            goal=goal_key,
            model=self.config.polish_model,
            base_url=self.config.polish_base_url,
            input_chars=len(draft_text),
            output_chars=len(polished_text),
            duration_sec=duration,
            status="ok",
        )

        result: dict[str, Any] = {
            "status": "ok",
            "goal": goal_key,
            "model": self.config.polish_model,
            "input_chars": len(draft_text),
            "output_chars": len(polished_text),
            "duration_sec": round(duration, 2),
            "text": polished_text,
        }
        if reasoning_text:
            result["reasoning_excerpt"] = reasoning_text[:1500]
        return result
