#!/usr/bin/env python3
"""Index Hermes SKILL.md files into Canon's persistent archive."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List

try:
    from scripts.canon_archive import CanonArchive
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.canon_archive import CanonArchive


def _frontmatter(text: str) -> Dict[str, object]:
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    header = parts[1]
    result: Dict[str, object] = {}
    for line in header.splitlines():
        match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line.strip())
        if not match:
            continue
        key, value = match.groups()
        value = value.strip().strip("\"'")
        result[key] = value
    lines = header.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^\s*(triggers|tags|related_skills):\s*(.*)$", line)
        if not match:
            continue
        key, inline = match.groups()
        if inline.startswith("[") and inline.endswith("]"):
            result[key] = [item.strip().strip("\"'") for item in inline[1:-1].split(",") if item.strip()]
            continue
        values = []
        for child in lines[index + 1:]:
            item = re.match(r"^\s+-\s*(.+?)\s*$", child)
            if item:
                values.append(item.group(1).strip().strip("\"'"))
                continue
            if child.strip() and not child.startswith((" ", "\t")):
                break
        if values:
            result[key] = values
    return result


def scan(roots: Iterable[Path]) -> List[Dict[str, object]]:
    rows = []
    for root in roots:
        if not root.exists():
            continue
        for path in root.glob("**/SKILL.md"):
            text = path.read_text(encoding="utf-8", errors="replace")
            metadata = _frontmatter(text)
            name = str(metadata.get("name") or path.parent.name)
            category = path.parent.parent.name if path.parent.parent != root else "uncategorized"
            rows.append({
                "skill_name": name,
                "category": category,
                "description": metadata.get("description", ""),
                "triggers": metadata.get("triggers", []),
                "tags": metadata.get("tags", []),
                "related_skills": metadata.get("related_skills", []),
                "content": text,
                "source_path": str(path),
                "librarian_layer": "normal",
            })
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Index Hermes skills into Canon")
    parser.add_argument("--root", action="append", required=True, help="Hermes skills root; repeatable")
    parser.add_argument("--state", default=".canon/archive.json")
    args = parser.parse_args()
    archive = CanonArchive(args.state)
    rows = scan(Path(root).expanduser() for root in args.root)
    imported = archive.import_classification({"skills": rows}, source_name="hermes-skill-scan")
    archive.save()
    print(f"indexed={imported}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
