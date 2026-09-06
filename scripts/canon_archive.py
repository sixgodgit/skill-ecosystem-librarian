#!/usr/bin/env python3
"""Persistent skill archive and context-aware revival engine.

The archive is deliberately dependency-free.  It is a catalog, not a second
skill loader: callers use ``recall`` before loading a skill and ``resurrect``
only when a candidate is relevant to the current task.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set


SCHEMA_VERSION = 1
LAYERS = {"hot", "normal", "seed_bank", "archive", "isolation"}
RECOVERABLE_LAYERS = {"seed_bank", "archive"}
STOP_WORDS = {
    "a", "an", "and", "for", "in", "of", "on", "or", "the", "to", "with",
    "skill", "skills", "use", "using", "need", "help", "please", "任务", "需要",
    "技能", "使用", "一个", "进行",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: Optional[datetime] = None) -> str:
    return (value or utc_now()).replace(microsecond=0).isoformat()


def parse_timestamp(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def tokens(value: Any) -> Set[str]:
    """Extract English words and individual CJK characters for small catalogs."""
    text = str(value or "").lower()
    found = set(re.findall(r"[a-z0-9][a-z0-9_-]*|[\u4e00-\u9fff]", text))
    expanded = set(found)
    for item in found:
        expanded.update(part for part in re.split(r"[-_]", item) if part)
    return {item for item in expanded if item not in STOP_WORDS and len(item) > 0}


def flatten_text(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(flatten_text(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return " ".join(flatten_text(item) for item in value)
    return str(value or "")


def layer_for(raw: Dict[str, Any]) -> str:
    layer = raw.get("layer") or raw.get("librarian_layer")
    if not layer:
        action = raw.get("recommended_action")
        layer = {
            "keep": "hot" if raw.get("judgment_score", 0) >= 80 else "normal",
            "probation": "seed_bank",
            "cold_storage": "seed_bank",
            "delete_candidate": "isolation",
        }.get(action, "seed_bank")
    if layer == "seed":
        layer = "seed_bank"
    if layer not in LAYERS:
        return "seed_bank"
    return layer


class CanonArchive:
    """A durable catalog that keeps every skill discoverable without loading it."""

    def __init__(self, path: os.PathLike[str] | str, clock=utc_now):
        self.path = Path(path)
        self.clock = clock
        self.data: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "updated_at": timestamp(self.clock()),
            "skills": {},
            "events": [],
        }
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if not isinstance(loaded, dict) or not isinstance(loaded.get("skills", {}), dict):
            raise ValueError("archive must contain an object with a skills map")
        self.data.update(loaded)
        self.data.setdefault("events", [])
        self.data.setdefault("schema_version", SCHEMA_VERSION)

    def save(self) -> None:
        self.data["updated_at"] = timestamp(self.clock())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(temp_name, self.path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def _event(self, kind: str, skill: Optional[str] = None, **details: Any) -> None:
        event = {"at": timestamp(self.clock()), "type": kind}
        if skill:
            event["skill"] = skill
        event.update(details)
        self.data.setdefault("events", []).append(event)

    def import_classification(self, source: Dict[str, Any], source_name: str = "classification") -> int:
        """Import or refresh records without discarding historical statistics."""
        rows = source.get("skills", source) if isinstance(source, dict) else source
        if not isinstance(rows, list):
            raise ValueError("classification must contain a skills list")
        imported = 0
        now = timestamp(self.clock())
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            name = raw.get("name") or raw.get("skill_name")
            if not name:
                continue
            old = self.data["skills"].get(name, {})
            old_observation = parse_timestamp(old.get("archive", {}).get("observation_until"))
            current_layer = old.get("layer")
            imported_layer = layer_for(raw)
            # A periodic classification refresh must not cancel an active revival.
            effective_layer = (
                current_layer
                if current_layer == "normal" and old_observation and self.clock() < old_observation
                else imported_layer
            )
            record = {
                "name": name,
                "layer": effective_layer,
                "metadata": dict(raw),
                "aliases": raw.get("aliases", []),
                "stats": {
                    "use_count": old.get("stats", {}).get("use_count", raw.get("use_count", 0)),
                    "success_count": old.get("stats", {}).get("success_count", 0),
                    "failure_count": old.get("stats", {}).get("failure_count", 0),
                    "last_used_at": old.get("stats", {}).get("last_used_at", raw.get("last_used")),
                    "last_recalled_at": old.get("stats", {}).get("last_recalled_at"),
                    "last_revival_at": old.get("stats", {}).get("last_revival_at"),
                    "missed_opportunities": old.get("stats", {}).get("missed_opportunities", 0),
                    "revival_attempts": old.get("stats", {}).get("revival_attempts", 0),
                },
                "archive": {
                    "first_seen_at": old.get("archive", {}).get("first_seen_at", now),
                    "archived_at": old.get("archive", {}).get("archived_at", now)
                    if imported_layer == "archive" else old.get("archive", {}).get("archived_at"),
                    "previous_layer": old.get("archive", {}).get("previous_layer"),
                    "observation_until": old.get("archive", {}).get("observation_until"),
                },
                "source": source_name,
            }
            self.data["skills"][name] = record
            imported += 1
        self._event("import", count=imported, source=source_name)
        return imported

    def _search_fields(self, record: Dict[str, Any]) -> Dict[str, str]:
        metadata = record.get("metadata", {})
        return {
            "name": record.get("name", ""),
            "aliases": flatten_text(record.get("aliases", [])),
            "triggers": flatten_text(metadata.get("triggers", [])),
            "tags": flatten_text(metadata.get("tags", [])),
            "category": flatten_text(metadata.get("category", "")),
            "description": flatten_text(metadata.get("description", "")),
            "related_skills": flatten_text(metadata.get("related_skills", [])),
            "content": flatten_text(metadata.get("content", "")),
        }

    def recall(self, task: str, limit: int = 5, include_isolation: bool = True) -> List[Dict[str, Any]]:
        """Find candidates from every layer; this never loads or changes a skill."""
        query = tokens(task)
        if not query:
            return []
        results = []
        for name, record in self.data["skills"].items():
            layer = record.get("layer", "seed_bank")
            if layer == "isolation" and not include_isolation:
                continue
            fields = self._search_fields(record)
            matched: Dict[str, List[str]] = {}
            weighted = 0.0
            for field, value in fields.items():
                overlap = query & tokens(value)
                if overlap:
                    matched[field] = sorted(overlap)
                    field_weight = {"name": 4.0, "aliases": 3.5, "triggers": 3.0, "tags": 2.0}.get(field, 1.0)
                    weighted += field_weight * len(overlap)
            if not matched:
                continue
            score = min(1.0, weighted / max(5.0, len(query) * 2.0))
            if layer == "isolation":
                action = "authorize"
            elif layer in RECOVERABLE_LAYERS:
                action = "resurrect"
            else:
                action = "load"
            results.append({
                "skill": name,
                "layer": layer,
                "score": round(score, 4),
                "matched_on": matched,
                "action": action,
                "requires_authorization": layer == "isolation",
                "reason": "任务上下文命中技能档案，可按需加载。" if action != "authorize" else "命中隔离技能，必须显式授权并审计。",
            })
        results.sort(key=lambda item: (-item["score"], item["skill"]))
        for result in results[:limit]:
            record = self.data["skills"][result["skill"]]
            record["stats"]["last_recalled_at"] = timestamp(self.clock())
        return results[:limit]

    def observe(self, task: str, selected: Iterable[str] = (), threshold: float = 0.35) -> List[Dict[str, Any]]:
        """Record likely missed skills at task start, before the model commits to a plan."""
        selected_names = set(selected)
        results = self.recall(task)
        missed = []
        for result in results:
            if result["score"] < threshold or result["skill"] in selected_names:
                continue
            record = self.data["skills"][result["skill"]]
            record["stats"]["missed_opportunities"] += 1
            missed.append(result)
            self._event("missed_opportunity", result["skill"], task=task, score=result["score"])
        if missed:
            self._event("observe", task=task, missed=[item["skill"] for item in missed])
        return missed

    def preflight(
        self,
        task: str,
        selected: Iterable[str] = (),
        limit: int = 5,
        revive_threshold: float = 0.45,
    ) -> Dict[str, Any]:
        """Always-on task entrypoint used by the host agent before planning."""
        missed = self.observe(task, selected)
        candidates = self.recall(task, limit=limit)
        revived = []
        for candidate in candidates:
            if candidate["action"] != "resurrect" or candidate["score"] < revive_threshold:
                continue
            record = self.resurrect(candidate["skill"], task)
            candidate["action"] = "load"
            candidate["layer"] = record["layer"]
            revived.append(candidate["skill"])
        return {
            "task": task,
            "candidates": candidates,
            "revived": revived,
            "missed_opportunities": [item["skill"] for item in missed],
        }

    def resurrect(self, name: str, task: str = "", observation_days: int = 7) -> Dict[str, Any]:
        record = self.data["skills"].get(name)
        if not record:
            raise KeyError(name)
        layer = record.get("layer")
        if layer == "isolation":
            raise PermissionError("isolation skills require borrow(..., authorized=True)")
        if layer in RECOVERABLE_LAYERS:
            now = self.clock()
            record["archive"]["previous_layer"] = layer
            record["archive"]["observation_until"] = timestamp(now + timedelta(days=observation_days))
            record["layer"] = "normal"
            record["stats"]["last_revival_at"] = timestamp(now)
            record["stats"]["revival_attempts"] += 1
            self._event("resurrect", name, from_layer=layer, task=task, observation_days=observation_days)
        return record

    def borrow(self, name: str, reason: str, authorized: bool = False) -> Dict[str, Any]:
        record = self.data["skills"].get(name)
        if not record:
            raise KeyError(name)
        if record.get("layer") == "isolation" and not authorized:
            raise PermissionError("explicit authorization is required for isolation skills")
        record["stats"]["use_count"] += 1
        self._event("borrow", name, layer=record.get("layer"), reason=reason, authorized=authorized)
        return record

    def outcome(self, name: str, success: bool, task: str = "") -> Dict[str, Any]:
        record = self.data["skills"].get(name)
        if not record:
            raise KeyError(name)
        stats = record["stats"]
        if success:
            stats["success_count"] += 1
        else:
            stats["failure_count"] += 1
        stats["last_used_at"] = timestamp(self.clock())
        observation_until = parse_timestamp(record["archive"].get("observation_until"))
        if observation_until and self.clock() >= observation_until:
            if success:
                record["archive"]["previous_layer"] = None
            else:
                record["layer"] = record["archive"].get("previous_layer") or "seed_bank"
            record["archive"]["observation_until"] = None
            self._event("observation_complete", name, success=success, task=task, layer=record["layer"])
        self._event("outcome", name, success=success, task=task)
        return record

    def revival_cycle(self, limit: int = 5, cooldown_days: int = 30) -> List[Dict[str, Any]]:
        """Select diverse candidates instead of randomly hiding the same tail forever."""
        now = self.clock()
        candidates = []
        for name, record in self.data["skills"].items():
            if record.get("layer") not in RECOVERABLE_LAYERS:
                continue
            stats = record["stats"]
            last_revival = parse_timestamp(stats.get("last_revival_at"))
            if last_revival and now - last_revival < timedelta(days=cooldown_days):
                continue
            metadata = record.get("metadata", {})
            uniqueness = float(metadata.get("uniqueness_score", metadata.get("uniqueness", 0.5)) or 0.5)
            potential = float(metadata.get("potential_value", metadata.get("potential", 0.5)) or 0.5)
            last_used = parse_timestamp(stats.get("last_used_at") or metadata.get("last_used"))
            dormant_days = (now - last_used).days if last_used else 365
            score = uniqueness * 0.45 + potential * 0.35 + min(dormant_days, 365) / 365 * 0.20
            candidates.append((score, name))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        selected = []
        categories: Set[str] = set()
        for score, name in candidates:
            category = str(self.data["skills"][name].get("metadata", {}).get("category", ""))
            if category in categories and len(candidates) > limit:
                continue
            categories.add(category)
            record = self.resurrect(name, task="scheduled_revival")
            selected.append({"skill": name, "score": round(score, 4), "layer": record["layer"], "reason": "主动复兴观察"})
            if len(selected) >= limit:
                break
        if selected:
            self._event("revival_cycle", selected=[item["skill"] for item in selected])
        return selected


def read_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def emit(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Canon persistent skill archive")
    parser.add_argument("--state", default=".canon/archive.json", help="persistent archive path")
    sub = parser.add_subparsers(dest="command", required=True)

    import_cmd = sub.add_parser("import", help="import a classification JSON")
    import_cmd.add_argument("--input", required=True)

    recall_cmd = sub.add_parser("recall", help="search all archived skill metadata")
    recall_cmd.add_argument("task")
    recall_cmd.add_argument("--limit", type=int, default=5)
    recall_cmd.add_argument("--exclude-isolation", action="store_true")

    observe_cmd = sub.add_parser("observe", help="record missed candidates for a task")
    observe_cmd.add_argument("task")
    observe_cmd.add_argument("--selected", nargs="*", default=[])

    preflight_cmd = sub.add_parser("preflight", help="always-on task recall and revival")
    preflight_cmd.add_argument("task")
    preflight_cmd.add_argument("--selected", nargs="*", default=[])
    preflight_cmd.add_argument("--limit", type=int, default=5)
    preflight_cmd.add_argument("--revive-threshold", type=float, default=0.45)

    revive_cmd = sub.add_parser("resurrect", help="move one recoverable skill to observation")
    revive_cmd.add_argument("skill")
    revive_cmd.add_argument("--task", default="manual revival")

    cycle_cmd = sub.add_parser("cycle", help="run a diverse scheduled revival cycle")
    cycle_cmd.add_argument("--limit", type=int, default=5)

    outcome_cmd = sub.add_parser("outcome", help="record a skill result")
    outcome_cmd.add_argument("skill")
    outcome_cmd.add_argument("--success", action="store_true")
    outcome_cmd.add_argument("--task", default="")

    args = parser.parse_args(argv)
    archive = CanonArchive(args.state)
    if args.command == "import":
        result = {"imported": archive.import_classification(read_json(args.input), args.input)}
    elif args.command == "recall":
        result = archive.recall(args.task, args.limit, not args.exclude_isolation)
    elif args.command == "observe":
        result = archive.observe(args.task, args.selected)
    elif args.command == "preflight":
        result = archive.preflight(args.task, args.selected, args.limit, args.revive_threshold)
    elif args.command == "resurrect":
        result = archive.resurrect(args.skill, args.task)
    elif args.command == "cycle":
        result = archive.revival_cycle(args.limit)
    else:
        result = archive.outcome(args.skill, args.success, args.task)
    archive.save()
    emit(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
