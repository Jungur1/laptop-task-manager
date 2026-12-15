# -*- coding: utf-8 -*-
"""볼트 00 요청함 마크다운 frontmatter 파싱·수정·결과·알림·작업 기록 유틸.

기존 요청함 규칙(README-양식과상태.md)을 그대로 따른다:
- BOM 없는 UTF-8 읽기/쓰기
- status / 담당 / 처리 / started_at / completed_at / duration_min 갱신
- ## 결과 섹션 추출 및 덧붙이기
- 알림 파일 생성(YYYYMMDD-HHMM-<tool>-<queue>-알림-<짧은제목>.md)
- AI 작업 기록/<도구> 작업 기록.md 한 줄 덧붙이기
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_FRONT_RE = re.compile(r"\A(\ufeff?---\r?\n)(.*?)(\r?\n---)", re.DOTALL)
_KV_RE = re.compile(r"^([^:#\s][^:]*):\s*(.*)$")
_RESULT_HEAD_RE = re.compile(r"(?m)^## 결과\s*$")
_RESULT_STATUS_LINE_RE = re.compile(
    r"^[-*]\s*(?:\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}\s*[·|]\s*)?(완료|실패|확인필요)\s*[·|:]\s*(.+)$"
)


def read_utf8(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def write_utf8(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")


def parse_frontmatter(text: str) -> Tuple[Optional[Dict[str, str]], str]:
    """frontmatter 딕셔너리와 본문을 반환한다."""
    m = _FRONT_RE.match(text)
    if not m:
        return None, text
    fm: Dict[str, str] = {}
    for line in re.split(r"\r?\n", m.group(2)):
        km = _KV_RE.match(line)
        if km:
            val = re.sub(r"\s+#.*$", "", km.group(2)).strip()
            fm[km.group(1).strip()] = val
    body = text[m.end():].lstrip("\r\n")
    return fm, body


def set_frontmatter_value(text: str, key: str, value: str) -> str:
    """frontmatter의 특정 키를 갱신하거나, 없으면 status 아래에 삽입한다."""
    m = _FRONT_RE.match(text)
    if not m:
        return text
    nl = "\r\n" if "\r\n" in text else "\n"
    head, body, tail = m.group(1), m.group(2), m.group(3)
    pat = re.compile(rf"(?m)^{re.escape(key)}:[^\r\n]*")
    replacement = f"{key}: {value}" if value != "" else f"{key}:"
    if pat.search(body):
        new_body = pat.sub(lambda _: replacement, body, count=1)
    else:
        status_pat = re.compile(r"(?m)^(status:[^\r\n]*)")
        if status_pat.search(body):
            new_body = status_pat.sub(lambda mm: f"{mm.group(1)}{nl}{replacement}", body, count=1)
        else:
            new_body = f"{body}{nl}{replacement}"
    return head + new_body + tail + text[m.end():]


def set_frontmatter_values(text: str, updates: Dict[str, str]) -> str:
    out = text
    for k, v in updates.items():
        out = set_frontmatter_value(out, k, v)
    return out


def has_result_section(text: str) -> bool:
    return bool(_RESULT_HEAD_RE.search(text))


def append_result_line(text: str, line: str) -> str:
    nl = "\r\n" if "\r\n" in text else "\n"
    trimmed = text.rstrip()
    if not _RESULT_HEAD_RE.search(trimmed):
        trimmed += f"{nl}{nl}## 결과"
    return f"{trimmed}{nl}{line}{nl}"


def extract_task_summary(body: str, fallback: str = "") -> str:
    """요청 본문에서 '- 할 일:' 줄을 추출한다."""
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("- 할 일:") or s.startswith("할 일:"):
            return s.split(":", 1)[1].strip()
    for line in body.splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            return s.lstrip("- ").strip()[:100]
    return fallback


def extract_result_summary(body: str, fallback: str = "") -> str:
    """본문 ## 결과 섹션에서 가장 핵심적인 첫 줄 요약을 추출한다."""
    m = _RESULT_HEAD_RE.search(body)
    if not m:
        return fallback
    after = body[m.end():]
    lines = [ln.strip() for ln in after.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return fallback
    first = lines[0].lstrip("-* ").strip()
    return first[:160] if first else fallback


def detect_result_status_in_body(body: str, prev_body_len: int) -> Optional[str]:
    """frontmatter가 아직 처리중이더라도 ## 결과 섹션에 새 완료·실패·확인필요 줄이 추가됐는지 감지한다."""
    if len(body) <= prev_body_len:
        return None
    m = _RESULT_HEAD_RE.search(body)
    if not m:
        return None
    after = body[m.end():]
    for raw_line in after.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        sm = _RESULT_STATUS_LINE_RE.match(s)
        if sm:
            return sm.group(1)
    return None


def extract_work_folder(fm: Dict[str, str], body: str) -> str:
    """frontmatter 작업폴더 또는 본문에서 지정된 로컬 폴더 경로를 찾는다."""
    raw = (fm.get("작업폴더") or "").strip()
    if raw and raw not in {"없음", "none", "None", "-"}:
        return raw.strip("`\"'")
    m = re.search(r"(?:작업폴더|작업 폴더)\s*:\s*`?([A-Za-z]:\\[^`\r\n]+)`?", body)
    if m:
        return m.group(1).strip()
    return ""


def calc_duration_min(started_at: str, completed_at: str) -> Optional[int]:
    try:
        t0 = datetime.strptime(started_at.strip(), "%Y-%m-%d %H:%M")
        t1 = datetime.strptime(completed_at.strip(), "%Y-%m-%d %H:%M")
        mins = int(round((t1 - t0).total_seconds() / 60.0))
        return max(0, mins)
    except Exception:
        return None


def _sanitize_filename_part(title: str, max_len: int = 24) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "", title).strip()
    cleaned = re.sub(r"\s+", "", cleaned)
    return (cleaned or "작업완료")[:max_len]


_ALERT_CONTENT_CACHE: Dict[str, Tuple[int, int, str]] = {}
_ALERT_LAST_STAT: Dict[str, Tuple[int, int]] = {}
_ALERT_CACHE_MAX = 256


def clear_alert_cache() -> None:
    """알림 파일 내용 캐시를 초기화한다."""
    _ALERT_CONTENT_CACHE.clear()
    _ALERT_LAST_STAT.clear()


def read_alert_text_cached(
    path: Path,
    stat_sig: Optional[Tuple[int, int]] = None,
) -> str:
    """알림 파일 내용을 (mtime_ns, size) 기준으로 캐시해 변경 없는 파일의 반복 오픈을 방지한다."""
    key = str(path)
    sig = stat_sig
    if sig is None:
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size)
    cached = _ALERT_CONTENT_CACHE.get(key)
    if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
        return cached[2]
    text = read_utf8(path)
    if len(_ALERT_CONTENT_CACHE) >= _ALERT_CACHE_MAX:
        for old_k in list(_ALERT_CONTENT_CACHE.keys())[: _ALERT_CACHE_MAX // 2]:
            _ALERT_CONTENT_CACHE.pop(old_k, None)
    _ALERT_CONTENT_CACHE[key] = (sig[0], sig[1], text)
    return text


def list_recent_alert_files(inbox_dir: Path, since_dt: datetime) -> List[Tuple[Path, float]]:
    """since_dt 이후에 생성/수정된 알림 파일 후보만 os.scandir 1회로 수집한다."""
    if not inbox_dir.is_dir():
        return []
    cutoff_ts = since_dt.timestamp() - 2.0
    min_day_prefix = (since_dt - timedelta(days=1)).strftime("%Y%m%d")
    out: List[Tuple[Path, float]] = []
    try:
        with os.scandir(inbox_dir) as it:
            for entry in it:
                name = entry.name
                if "-알림-" not in name or not name.endswith(".md"):
                    continue
                if len(name) >= 8 and name[:8].isdigit() and name[:8] < min_day_prefix:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if st.st_mtime < cutoff_ts:
                    continue
                p = Path(entry.path)
                _ALERT_LAST_STAT[str(p)] = (st.st_mtime_ns, st.st_size)
                out.append((p, st.st_mtime))
    except OSError:
        return []
    out.sort(key=lambda item: item[1], reverse=True)
    return out


def find_existing_alert(
    inbox_dir: Path,
    req_stem: str,
    since_dt: datetime,
    recent_alerts: Optional[List[Tuple[Path, float]]] = None,
) -> Optional[Path]:
    """작업 시작 이후 네이티브 앱의 AI가 이미 해당 요청의 알림 파일을 만들었는지 확인한다."""
    if not inbox_dir.is_dir():
        return None
    target_link = f"[[{req_stem}]]"
    cutoff_ts = since_dt.timestamp() - 2.0
    use_cached_stat = recent_alerts is not None
    candidates = recent_alerts if recent_alerts is not None else list_recent_alert_files(inbox_dir, since_dt)
    for p, mtime in candidates:
        if mtime < cutoff_ts:
            continue
        try:
            sig = _ALERT_LAST_STAT.get(str(p)) if use_cached_stat else None
            txt = read_alert_text_cached(p, stat_sig=sig)
            if target_link in txt:
                return p
        except Exception:
            continue
    return None


def create_alert_file(
    inbox_dir: Path,
    req_stem: str,
    tool: str,
    queue_name: str,
    situation: str,
    notify_mode: str,
    title_hint: str,
    summary: str,
    todo: str,
    started_at: str = "",
    completed_at: str = "",
    duration_min: Optional[int] = None,
) -> Path:
    """00 요청함 규칙에 맞는 알림 파일을 생성한다."""
    now = datetime.now()
    short_title = _sanitize_filename_part(title_hint)
    base_name = f"{now.strftime('%Y%m%d-%H%M')}-{tool}-{queue_name}-알림-{short_title}.md"
    path = inbox_dir / base_name
    counter = 2
    while path.exists():
        path = inbox_dir / f"{now.strftime('%Y%m%d-%H%M')}-{tool}-{queue_name}-알림-{short_title}-{counter}.md"
        counter += 1

    dur_str = str(duration_min) if duration_min is not None else ""
    lines = [
        "---",
        "type: 알림",
        f"from: {tool}",
        "to: 뮤이",
        "status: 대기",
        f"상황: {situation}",
        f"알림: {notify_mode}",
        f"관련: [[{req_stem}]]",
        f"created: {now.strftime('%Y-%m-%d %H:%M')}",
        "처리:",
        f"started_at: {started_at}" if started_at else "started_at:",
        f"completed_at: {completed_at}" if completed_at else "completed_at:",
        f"duration_min: {dur_str}" if dur_str != "" else "duration_min:",
        "---",
        "",
        "## 한 줄 요약",
        summary,
        "",
        "## 결과 위치",
        f"- 원래 요청: [[{req_stem}]]",
        f"- 처리 방식: 노트북 하이브리드 앱({tool}-{queue_name}) 자동 완료 감지 및 업로드",
        "",
        "## 할 일",
        f"- {todo}",
        "",
    ]
    write_utf8(path, "\n".join(lines))
    return path


def append_vault_work_log(
    vault_dir: Path,
    tool: str,
    req_stem: str,
    summary: str,
    queue_name: str,
) -> Optional[Path]:
    """AI 작업 기록/<도구> 작업 기록.md 맨 아래에 한 줄 덧붙인다."""
    log_dir = vault_dir / "AI 작업 기록"
    if not log_dir.is_dir():
        return None

    low = tool.strip().lower()
    if low == "claude-code":
        log_file = log_dir / "Claude Code 작업 기록.md"
        tool_label = f"Claude Code({queue_name})"
    elif low == "claude":
        log_file = log_dir / "Claude 작업 기록.md"
        tool_label = f"Claude({queue_name})"
    elif low == "codex":
        log_file = log_dir / "Codex 작업 기록.md"
        tool_label = f"Codex({queue_name})"
    else:
        log_file = log_dir / "agy 작업 기록.md"
        tool_label = f"agy({queue_name})"

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    line = f"- {now_str} · {tool_label} · [[{req_stem}]] · {summary}"

    if log_file.is_file():
        existing = read_utf8(log_file)
        # 같은 날짜에 동일 요청 링크가 이미 기록되어 있으면 중복 추가하지 않는다.
        recent_lines = existing.splitlines()[-10:]
        if any(f"[[{req_stem}]]" in ln and now_str[:10] in ln for ln in recent_lines):
            return log_file
        nl = "\r\n" if "\r\n" in existing else "\n"
        updated = existing.rstrip() + nl + line + nl
        write_utf8(log_file, updated)
    else:
        header = (
            "---\n"
            f"title: {log_file.stem}\n"
            "type: note\n"
            "tags: [규칙, 기록]\n"
            f"created: {now_str[:10]}\n"
            f"updated: {now_str[:10]}\n"
            "---\n\n"
            f"# {log_file.stem}\n\n"
            f"{line}\n"
        )
        write_utf8(log_file, header)
    return log_file
