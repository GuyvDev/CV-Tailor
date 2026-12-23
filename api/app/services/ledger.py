"""Learning ledger: remember what the scorer penalized and how it was fixed, per golden family.

Zero model calls. Every scored draft adds its deductions here. Lines penalized repeatedly are fed back
to the generator as "avoid / use this fix", and `scripts/learning_report.py` lists golden or bank
lines the owner should revise.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from app.review_schema import Deduction
from app.services.cv_quality import _norm, _plain

_LOCK = threading.Lock()
REPEAT_THRESHOLD = 2


def ledger_path(data_dir: Path) -> Path:
    return data_dir / "learning" / "ledger.json"


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"version": 1, "scored_drafts": 0, "lines": {}}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
    os.chmod(tmp, 0o644)  # readable by the owner's scripts outside the container
    os.replace(tmp, path)


def record(path: Path, family: str | None, deductions: list[Deduction], *, quality: int) -> None:
    family = family or "none"
    with _LOCK:
        data = load(path)
        data["scored_drafts"] = data.get("scored_drafts", 0) + 1
        for d in deductions:
            key = _norm(d.quote)
            if not key:
                continue
            line = data["lines"].setdefault(key, {"text": _plain(d.quote), "count": 0, "rules": {},
                                                  "families": {}, "fixes": {}, "last_reason": ""})
            line["count"] += 1
            line["rules"][d.rule] = line["rules"].get(d.rule, 0) + 1
            line["families"][family] = line["families"].get(family, 0) + 1
            if d.fix.strip():
                line["fixes"][d.fix.strip()] = line["fixes"].get(d.fix.strip(), 0) + 1
            line["last_reason"] = d.reason[:300]
            line["last_seen"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            line["last_quality"] = quality
        _save(path, data)


def repeated_lines(path: Path, family: str | None, threshold: int = REPEAT_THRESHOLD) -> list[dict]:
    lines = load(path).get("lines", {}).values()
    picked = [line for line in lines
              if line["count"] >= threshold and (family is None or family in line.get("families", {}))]
    return sorted(picked, key=lambda line: line["count"], reverse=True)


def avoid_block(path: Path, family: str | None, limit: int = 8) -> str:
    rows = []
    for line in repeated_lines(path, family)[:limit]:
        fix = max(line["fixes"], key=line["fixes"].get) if line.get("fixes") else ""
        rule = max(line["rules"], key=line["rules"].get)
        rows.append(f'- "{line["text"][:110]}" was penalized {line["count"]}x ({rule})'
                    + (f'; preferred fix: "{fix[:140]}"' if fix else ""))
    return "\n".join(rows)
