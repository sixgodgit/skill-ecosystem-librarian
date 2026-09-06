"""Hermes plugin adapter for Canon's persistent skill archive."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

try:
    # Relative first: Hermes loads this plugin under the hermes_plugins.<slug>
    # namespace (its loader sets __path__), so the package-relative import
    # resolves there.
    from .scripts.canon_archive import CanonArchive
except ImportError:
    # Absolute fallback: when __init__.py is imported standalone (bare module,
    # no parent package) — e.g. `python -m pytest` collecting from the repo
    # root, or ad-hoc `importlib` loads — resolve `scripts` off sys.path.
    from scripts.canon_archive import CanonArchive


LOGGER = logging.getLogger("canon-revival")
DISCOVERY_TOOLS = {
    "skill_view",
    "skills_list",
    "skill_search",
    "skill_manage",
    "memory",
    "session_search",
    "todo",
}
SKILL_VIEW_TOOLS = {"skill_view", "skill_manage"}


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser()


def _skill_name(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    for key in ("name", "skill_name", "skill_id", "skill"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            value = value.strip()
            return value.split(":", 1)[-1] if ":" in value else value
    return ""


def _successful_result(result: Any) -> bool:
    if not isinstance(result, str):
        return True
    try:
        parsed = json.loads(result)
    except (TypeError, ValueError):
        return True
    if not isinstance(parsed, dict):
        return True
    return parsed.get("success") is not False and "error" not in parsed


class CanonHermesRuntime:
    """Bridge Hermes lifecycle hooks to one process-safe Canon archive."""

    def __init__(self, ctx: Any):
        configured = ctx.get_config("state_path", "")
        self.path = Path(configured).expanduser() if configured else _hermes_home() / "canon" / "archive.json"
        self.archive = CanonArchive(self.path)
        self.lock = threading.RLock()
        self.turns: Dict[str, Dict[str, Any]] = {}

    def preflight(self, task: str, task_id: str, session_id: str) -> Dict[str, Any]:
        with self.lock:
            result = self.archive.preflight(task, limit=5)
            top_score = max((item["score"] for item in result["candidates"]), default=0.0)
            candidates = [
                item for item in result["candidates"]
                if (
                    not item.get("requires_authorization")
                    and item["score"] >= 0.45
                    and item["score"] >= top_score * 0.7
                )
            ][:3]
            self.turns[task_id] = {
                "session_id": session_id,
                "candidates": candidates,
                "loaded": set(),
                "used": set(),
            }
            self.archive.save()
            return result

    def mark_loaded(self, task_id: str, name: str) -> None:
        if not name:
            return
        with self.lock:
            turn = self.turns.get(task_id)
            if turn:
                turn["loaded"].add(name)

    def mark_used(self, task_id: str, name: str) -> None:
        if not name:
            return
        with self.lock:
            turn = self.turns.get(task_id)
            if turn:
                turn["used"].add(name)
            try:
                self.archive.borrow(name, reason="hermes skill lifecycle")
            except (KeyError, PermissionError):
                LOGGER.debug("Could not record skill borrow: %s", name, exc_info=True)

    def block_reason(self, task_id: str, tool_name: str) -> Optional[str]:
        if tool_name in DISCOVERY_TOOLS:
            return None
        with self.lock:
            turn = self.turns.get(task_id)
            if not turn:
                return None
            missing = [
                item["skill"] for item in turn["candidates"]
                if item["skill"] not in turn["loaded"]
            ]
        if not missing:
            return None
        names = ", ".join(missing)
        return (
            "Canon skill preflight blocked this tool call. Before using execution tools, "
            f"inspect the relevant skills with skill_view for: {names}. "
            "After loading the applicable skill, retry the tool call."
        )

    def finish(self, task_id: str, success: bool) -> None:
        with self.lock:
            turn = self.turns.pop(task_id, None)
            if not turn:
                return
            for name in turn["used"]:
                try:
                    self.archive.outcome(name, success=success)
                except KeyError:
                    LOGGER.debug("Could not record skill outcome: %s", name, exc_info=True)
            self.archive.save()

    def forget_session(self, session_id: str) -> None:
        with self.lock:
            for task_id, turn in list(self.turns.items()):
                if turn.get("session_id") == session_id:
                    self.turns.pop(task_id, None)

    def finish_session(self, session_id: str, success: bool) -> None:
        with self.lock:
            task_ids = [
                task_id for task_id, turn in self.turns.items()
                if turn.get("session_id") == session_id
            ]
        for task_id in task_ids:
            self.finish(task_id, success=success)


def _format_preflight(result: Dict[str, Any]) -> Optional[str]:
    candidates = result.get("candidates", [])
    if not candidates:
        return None
    lines = [
        "[Canon skill preflight] Relevant skill candidates were found. "
        "Load applicable skills before using execution tools."
    ]
    for item in candidates[:5]:
        status = "requires explicit authorization" if item.get("requires_authorization") else item["action"]
        lines.append(f"- {item['skill']} (layer={item['layer']}, score={item['score']}, action={status})")
    lines.append("Use skill_view(name) for the applicable candidates; do not silently skip them.")
    return "\n".join(lines)


def register(ctx: Any) -> None:
    try:
        runtime = CanonHermesRuntime(ctx)
    except Exception:
        # A broken archive must not disable Hermes; the agent can continue while the
        # operator repairs or reindexes the archive file.
        LOGGER.exception("Canon archive unavailable; plugin is temporarily inactive")
        return

    def pre_llm_call(user_message: str = "", task_id: str = "", session_id: str = "", **kwargs: Any):
        del kwargs
        try:
            result = runtime.preflight(user_message, task_id or session_id, session_id)
            text = _format_preflight(result)
            return {"context": text} if text else None
        except Exception:
            LOGGER.exception("Canon preflight failed open")
            return None

    def pre_tool_call(tool_name: str, args: dict, task_id: str = "", **kwargs: Any):
        del kwargs
        reason = runtime.block_reason(task_id, tool_name)
        return {"action": "block", "message": reason} if reason else None

    def post_tool_call(tool_name: str, args: dict, result: str, task_id: str = "", **kwargs: Any):
        del kwargs
        if tool_name in SKILL_VIEW_TOOLS and _successful_result(result):
            runtime.mark_loaded(task_id, _skill_name(args))

    def on_skill_lifecycle(skill_name: str = "", task_id: str = "", **kwargs: Any):
        del kwargs
        runtime.mark_used(task_id, skill_name.split(":", 1)[-1])

    def post_llm_call(task_id: str = "", **kwargs: Any):
        del kwargs
        runtime.finish(task_id, success=True)

    def on_session_end(session_id: str = "", **kwargs: Any):
        success = bool(kwargs.get("completed")) and not kwargs.get("failed") and not kwargs.get("interrupted")
        runtime.finish_session(session_id, success=success)

    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("post_tool_call", post_tool_call)
    ctx.register_hook("on_skill_lifecycle", on_skill_lifecycle)
    ctx.register_hook("post_llm_call", post_llm_call)
    ctx.register_hook("on_session_end", on_session_end)
