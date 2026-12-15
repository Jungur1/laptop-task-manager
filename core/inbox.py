# -*- coding: utf-8 -*-
"""Drive 요청함(00 요청함) 수동 동기화 스캐너.

백그라운드 상시 실행은 없다. 앱 실행 시 1회 및 사용자가 동기화 버튼을 눌렀을 때만 폴더를 읽는다.
"""

from __future__ import annotations

import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .config import DESKTOP_RESERVED_QUEUES
from .frontmatter import extract_task_summary, extract_work_folder, parse_frontmatter, read_utf8

_REQ_NAME_RE = re.compile(r"^\d{8}-")

# 인메모리 파싱 캐시: path_str -> (mtime_ns, size, Optional[InboxRequest])
# 동일 파일의 mtime_ns·size가 그대로면 Drive 재읽기·재파싱을 생략한다.
_CACHE_LOCK = threading.Lock()
_PARSE_CACHE: Dict[str, Tuple[int, int, Optional["InboxRequest"]]] = {}
_CACHE_CFG_KEY: Optional[Tuple[str, Tuple[str, ...], Tuple[str, ...]]] = None


def clear_inbox_cache() -> None:
    """요청함 파싱 캐시를 비운다."""
    with _CACHE_LOCK:
        _PARSE_CACHE.clear()


def invalidate_inbox_entry(path: Path | str) -> None:
    """특정 요청 파일 1건의 캐시만 무효화한다."""
    key = str(path)
    with _CACHE_LOCK:
        _PARSE_CACHE.pop(key, None)


def _cfg_cache_key(cfg: Dict) -> Tuple[str, Tuple[str, ...], Tuple[str, ...]]:
    queue_name = (cfg.get("queueName") or "laptop").strip().lower()
    targets = tuple(sorted({t.strip().lower() for t in cfg.get("laptopTargets", []) if t}))
    qtags = tuple(sorted({t.strip().lower() for t in cfg.get("laptopQueueTags", []) if t}))
    return (queue_name, targets, qtags)


@dataclass
class InboxRequest:
    path: Path
    name: str
    stem: str
    status: str
    from_agent: str
    to_agent: str
    queue_tag: str
    priority: str
    created: str
    deadline: str
    owner: str
    started_at: str
    completed_at: str
    duration_min: str
    summary: str
    work_folder: str
    body: str
    frontmatter: Dict[str, str] = field(default_factory=dict)
    is_laptop_target: bool = False
    is_desktop_queue: bool = False
    recommended_tool: str = "agy"


def _classify_target(fm: Dict[str, str], cfg: Dict) -> tuple[bool, bool, str]:
    """요청이 노트북 대상인지, 데스크탑 큐와 겹치는지, 추천 네이티브 앱이 무엇인지 판별한다."""
    to_val = (fm.get("to") or "").strip().lower()
    q_val = (fm.get("큐") or fm.get("queue") or "").strip().lower()
    queue_name = (cfg.get("queueName") or "laptop").strip().lower()

    laptop_targets = {t.strip().lower() for t in cfg.get("laptopTargets", []) if t}
    laptop_targets.update(
        {
            queue_name,
            f"agy-{queue_name}",
            f"claude-{queue_name}",
            f"claude-code-{queue_name}",
            f"codex-{queue_name}",
        }
    )

    laptop_queues = {t.strip().lower() for t in cfg.get("laptopQueueTags", []) if t}
    laptop_queues.add(queue_name)

    is_laptop = False
    if to_val in laptop_targets:
        is_laptop = True
    elif q_val in laptop_queues:
        is_laptop = True
    elif to_val.endswith("-laptop") or to_val.endswith("-노트북"):
        is_laptop = True

    is_desktop = False
    if not is_laptop:
        if to_val in {"agy", "claude-code", "codex"} and (not q_val or q_val in DESKTOP_RESERVED_QUEUES):
            is_desktop = True
        elif re.match(r"^(agy|claude-code|codex)-[qQ]?[1-3]$", to_val):
            is_desktop = True

    tool = "claude" if "claude" in to_val else "agy"
    return is_laptop, is_desktop, tool


def _parse_single_request(entry_path: Path, cfg: Dict) -> Optional[InboxRequest]:
    """요청 마크다운 파일 1건을 파싱해 InboxRequest를 반환한다(요청이 아니면 None)."""
    try:
        text = read_utf8(entry_path)
    except Exception:
        return None

    fm, body = parse_frontmatter(text)
    if not fm or fm.get("type") != "요청":
        return None
    if str(fm.get("민감", "")).strip().lower() == "true":
        return None

    status = (fm.get("status") or "").strip()
    is_laptop, is_desktop, rec_tool = _classify_target(fm, cfg)
    return InboxRequest(
        path=entry_path,
        name=entry_path.name,
        stem=entry_path.stem,
        status=status,
        from_agent=fm.get("from", ""),
        to_agent=fm.get("to", ""),
        queue_tag=fm.get("큐") or fm.get("queue") or "",
        priority=fm.get("priority", "보통"),
        created=fm.get("created", ""),
        deadline=fm.get("마감", ""),
        owner=fm.get("담당", ""),
        started_at=fm.get("started_at", ""),
        completed_at=fm.get("completed_at", ""),
        duration_min=fm.get("duration_min", ""),
        summary=extract_task_summary(body, fallback=entry_path.stem),
        work_folder=extract_work_folder(fm, body),
        body=body,
        frontmatter=fm,
        is_laptop_target=is_laptop,
        is_desktop_queue=is_desktop,
        recommended_tool=rec_tool,
    )


def load_single_request(path: Path, cfg: Dict, force_reload: bool = False) -> Optional[InboxRequest]:
    """단일 요청 파일을 캐시 우선(또는 강제 재읽기)으로 읽어 반환한다."""
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        invalidate_inbox_entry(key)
        return None

    mtime_ns = st.st_mtime_ns
    size = st.st_size
    if not force_reload:
        with _CACHE_LOCK:
            cached = _PARSE_CACHE.get(key)
            if cached and cached[0] == mtime_ns and cached[1] == size:
                return cached[2]

    req = _parse_single_request(path, cfg)
    with _CACHE_LOCK:
        _PARSE_CACHE[key] = (mtime_ns, size, req)
    return req


def scan_inbox(
    cfg: Dict,
    filter_mode: str = "laptop_pending",
    force_reload: bool = False,
) -> tuple[List[InboxRequest], Optional[str]]:
    """요청함 폴더를 1회 스캔해 요청 목록을 반환한다.

    최적화:
    - os.scandir()로 Windows FindFirstFile stat 정보를 재사용해 별도 stat() 시스템 콜을 없앤다.
    - 파일명 단계에서 '-알림-' / 'conflict' / 비요청 파일명을 즉시 제외해 불필요한 파일 열기를 차단한다.
    - (mtime_ns, size) 인메모리 캐시로 변경 없는 파일은 Drive에서 다시 읽지 않는다.
    """
    global _CACHE_CFG_KEY
    inbox_path = Path(str(cfg.get("inbox", "")))
    if not inbox_path.is_dir():
        return [], f"요청함 폴더를 찾을 수 없습니다: {inbox_path}"

    cfg_key = _cfg_cache_key(cfg)
    with _CACHE_LOCK:
        if force_reload or _CACHE_CFG_KEY != cfg_key:
            _PARSE_CACHE.clear()
            _CACHE_CFG_KEY = cfg_key

    lookback_days = float(cfg.get("lookbackDays", 14))
    cutoff_ts = (datetime.now() - timedelta(days=lookback_days)).timestamp()

    # 1. os.scandir 1회 순회로 후보 수집 (Windows에서 DirEntry.stat()은 추가 syscall 없음)
    candidates: List[Tuple[str, str, int, int]] = []
    seen_paths: set[str] = set()
    try:
        with os.scandir(inbox_path) as it:
            for entry in it:
                name = entry.name
                if not name.endswith(".md"):
                    continue
                if "-알림-" in name or "🔒" in name:
                    continue
                if not _REQ_NAME_RE.match(name) or "conflict" in name.lower():
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                path_str = entry.path
                seen_paths.add(path_str)
                if filter_mode != "laptop_all" and st.st_mtime < cutoff_ts:
                    continue
                candidates.append((name, path_str, st.st_mtime_ns, st.st_size))
    except OSError as exc:
        return [], f"요청함 폴더를 읽을 수 없습니다: {exc}"

    candidates.sort(key=lambda item: item[0], reverse=True)

    # 2. 캐시 조회 및 변경분(미스)만 Drive에서 병렬 읽기 (스캔 종료 즉시 스레드 풀 해제)
    with _CACHE_LOCK:
        snapshot = dict(_PARSE_CACHE)

    misses: List[Tuple[str, int, int]] = []
    for _name, path_str, mtime_ns, size in candidates:
        cached = snapshot.get(path_str)
        if cached is None or cached[0] != mtime_ns or cached[1] != size:
            misses.append((path_str, mtime_ns, size))

    new_cache_entries: Dict[str, Tuple[int, int, Optional[InboxRequest]]] = {}
    if len(misses) >= 12:
        with ThreadPoolExecutor(max_workers=6) as pool:
            parsed_list = list(pool.map(lambda m: _parse_single_request(Path(m[0]), cfg), misses))
        for (path_str, mtime_ns, size), req in zip(misses, parsed_list):
            new_cache_entries[path_str] = (mtime_ns, size, req)
    else:
        for path_str, mtime_ns, size in misses:
            new_cache_entries[path_str] = (mtime_ns, size, _parse_single_request(Path(path_str), cfg))

    items: List[InboxRequest] = []
    for _name, path_str, mtime_ns, size in candidates:
        if path_str in new_cache_entries:
            req = new_cache_entries[path_str][2]
        else:
            req = snapshot[path_str][2]

        if req is None:
            continue

        if filter_mode == "laptop_pending":
            if not req.is_laptop_target or req.status not in {"대기", "처리중", "확인필요", "보류"}:
                continue
        elif filter_mode == "laptop_all":
            if not req.is_laptop_target:
                continue
        elif filter_mode == "all_pending":
            if req.status not in {"대기", "처리중"}:
                continue

        items.append(req)

    # 3. 캐시 갱신 및 삭제된 파일 정리
    with _CACHE_LOCK:
        if _CACHE_CFG_KEY == cfg_key:
            _PARSE_CACHE.update(new_cache_entries)
            stale = [k for k in _PARSE_CACHE if k not in seen_paths and k.startswith(str(inbox_path))]
            for k in stale:
                _PARSE_CACHE.pop(k, None)

    return items, None
