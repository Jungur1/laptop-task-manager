# -*- coding: utf-8 -*-
"""로컬 작업 이력 저장 및 조회(data/history.json)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List

from .config import DATA_DIR

HISTORY_PATH = DATA_DIR / "history.json"


@dataclass
class HistoryEntry:
    run_id: str
    request_name: str
    request_path: str
    summary: str
    tool: str
    queue_name: str
    work_dir: str
    status: str
    detect_source: str
    started_at: str
    completed_at: str
    duration_min: int
    result_summary: str = ""
    alert_file: str = ""
    work_log_file: str = ""
    session_id: str = ""


def load_history(path: Path | None = None) -> List[HistoryEntry]:
    target = path or HISTORY_PATH
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        valid_fields = set(HistoryEntry.__dataclass_fields__.keys())
        out: List[HistoryEntry] = []
        for item in raw:
            if isinstance(item, dict):
                filtered = {k: v for k, v in item.items() if k in valid_fields}
                out.append(HistoryEntry(**filtered))
        return out
    except Exception:
        return []


def append_history(entry: HistoryEntry, path: Path | None = None, max_items: int = 200) -> Path:
    target = path or HISTORY_PATH
    items = load_history(target)
    items.insert(0, entry)
    items = items[:max_items]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps([asdict(i) for i in items], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target
