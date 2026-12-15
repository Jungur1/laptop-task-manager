# -*- coding: utf-8 -*-
"""하이브리드 자동 완료 감지기 및 결과 자동 업로더.

설계 원칙:
- 백그라운드 서비스·스레드·상시 감시 없음.
- 커스텀 앱 창이 열려 있고 추적 중인 작업이 있을 때만 UI 루프(after)에서 poll_once()를 호출한다.
- 네이티브 앱(agy·Claude)에서 작업이 완료되면 파일 변경 또는 알림 파일 생성을 감지해
  요청 파일 frontmatter(status·처리·started_at·completed_at·duration_min),
  뮤이 앞 알림 파일, 볼트 AI 작업 기록, 로컬 이력을 자동으로 업로드한다.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .config import sanitize_queue_name
from .frontmatter import (
    append_result_line,
    append_vault_work_log,
    calc_duration_min,
    create_alert_file,
    detect_result_status_in_body,
    extract_result_summary,
    find_existing_alert,
    has_result_section,
    list_recent_alert_files,
    parse_frontmatter,
    read_alert_text_cached,
    read_utf8,
    set_frontmatter_values,
    write_utf8,
)
from .history import HistoryEntry, append_history
from .inbox import InboxRequest

TERMINAL_STATUSES = {"완료", "확인필요", "실패"}


@dataclass
class TrackedTask:
    req_path: Path
    req_name: str
    req_stem: str
    summary: str
    tool: str
    queue_name: str
    work_dir: str
    started_at: str
    started_dt: datetime
    started_monotonic: float
    initial_mtime: float
    initial_body_len: int
    auto_alert: bool = True
    auto_work_log: bool = True
    uploaded: bool = False


class CompletionWatcher:
    """앱이 열려 있는 동안 추적 중인 요청의 완료를 자동 감지하고 결과를 업로드한다."""

    def __init__(
        self,
        cfg: Dict,
        on_log: Optional[Callable[[str], None]] = None,
        history_path: Path | None = None,
        session_id_resolver: Optional[Callable[[Path], str]] = None,
    ) -> None:
        self.cfg = cfg
        self.on_log = on_log or (lambda _msg: None)
        self.history_path = history_path
        self._session_id_resolver = session_id_resolver
        self._tracked: Dict[Path, TrackedTask] = {}

    def update_config(self, cfg: Dict) -> None:
        self.cfg = cfg

    def active_tasks(self) -> List[TrackedTask]:
        return [t for t in self._tracked.values() if not t.uploaded]

    def is_tracking(self, req_path: Path) -> bool:
        t = self._tracked.get(req_path)
        return bool(t and not t.uploaded)

    def untrack(self, req_path: Path) -> bool:
        removed = self._tracked.pop(req_path, None)
        if removed:
            self.on_log(f"[추적 해제] {removed.req_name}\n")
            return True
        return False

    def check_in_progress_conflict(self, req_path: Path, tool: str) -> Optional[Dict[str, str]]:
        """쓰기 직전 디스크에서 요청 파일을 다시 읽어 처리중·다른 담당 충돌 여부를 점검한다."""
        queue_name = sanitize_queue_name(str(self.cfg.get("queueName", "laptop")))
        expected_owner = f"{tool}-{queue_name}"
        try:
            raw_text = read_utf8(req_path)
            fm, _ = parse_frontmatter(raw_text)
        except Exception:
            return None
        if not fm:
            return None
        cur_status = (fm.get("status") or "").strip()
        cur_owner = (fm.get("담당") or "").strip()
        if cur_status == "처리중" and cur_owner.lower() != expected_owner.lower():
            return {
                "status": cur_status,
                "owner": cur_owner or "(미지정)",
                "expectedOwner": expected_owner,
            }
        return None

    def start_tracking(
        self,
        req: InboxRequest,
        tool: str,
        work_dir: Path,
        mark_in_progress: bool = True,
        auto_alert: bool = True,
        auto_work_log: bool = True,
        force_overwrite: bool = False,
    ) -> TrackedTask:
        """선택한 요청을 완료 자동 감지 대상에 등록한다."""
        queue_name = sanitize_queue_name(str(self.cfg.get("queueName", "laptop")))
        owner_tag = f"{tool}-{queue_name}"
        now_dt = datetime.now()
        started_str = now_dt.strftime("%Y-%m-%d %H:%M")

        raw_text = ""
        body_after = req.body
        try:
            raw_text = read_utf8(req.path)
            fm_before, body_before = parse_frontmatter(raw_text)
            body_after = body_before
            if fm_before and fm_before.get("started_at"):
                started_str = fm_before["started_at"]
                try:
                    now_dt = datetime.strptime(started_str, "%Y-%m-%d %H:%M")
                except Exception:
                    pass

            if mark_in_progress:
                cur_status = (fm_before or {}).get("status", "").strip()
                cur_owner = (fm_before or {}).get("담당", "").strip()
                if cur_status == "처리중" and cur_owner.lower() != owner_tag.lower() and not force_overwrite:
                    self.on_log(
                        f"[덮어쓰기 방지] {req.name} · 이미 '{cur_owner or '다른 담당'}'이(가) 처리중이라 상태를 유지합니다.\n"
                    )
                elif cur_status not in TERMINAL_STATUSES:
                    updated = set_frontmatter_values(
                        raw_text,
                        {
                            "status": "처리중",
                            "담당": owner_tag,
                            "started_at": started_str,
                        },
                    )
                    write_utf8(req.path, updated)
        except Exception as exc:
            self.on_log(f"[경고] 요청 파일 시작 기록 중 오류: {exc}\n")

        try:
            mtime = req.path.stat().st_mtime
        except OSError:
            mtime = 0.0

        task = TrackedTask(
            req_path=req.path,
            req_name=req.name,
            req_stem=req.stem,
            summary=req.summary,
            tool=tool,
            queue_name=queue_name,
            work_dir=str(work_dir),
            started_at=started_str,
            started_dt=now_dt,
            started_monotonic=time.monotonic(),
            initial_mtime=mtime,
            initial_body_len=len(body_after),
            auto_alert=auto_alert,
            auto_work_log=auto_work_log,
            uploaded=False,
        )
        self._tracked[req.path] = task
        self.on_log(
            f"[추적 시작] {req.name} · 도구={tool} · 큐={queue_name} · 시작={started_str}\n"
        )
        return task

    def adopt_in_progress(
        self,
        requests: List[InboxRequest],
        default_work_dir: Path,
        auto_alert: bool = True,
        auto_work_log: bool = True,
    ) -> List[TrackedTask]:
        """동기화 시 이미 이 노트북 큐에서 '처리중'인 요청이 있으면 자동으로 감시 목록에 편입한다."""
        queue_name = sanitize_queue_name(str(self.cfg.get("queueName", "laptop")))
        suffix = f"-{queue_name}"
        adopted: List[TrackedTask] = []

        for req in requests:
            if req.path in self._tracked:
                continue
            if req.status != "처리중":
                continue
            owner_low = (req.owner or "").strip().lower()
            if not (owner_low.endswith(suffix) or req.is_laptop_target):
                continue

            tool = "claude" if "claude" in owner_low or req.recommended_tool == "claude" else "agy"
            wd = Path(req.work_folder) if req.work_folder else default_work_dir
            started_str = req.started_at or datetime.now().strftime("%Y-%m-%d %H:%M")
            try:
                started_dt = datetime.strptime(started_str, "%Y-%m-%d %H:%M")
            except Exception:
                started_dt = datetime.now()
            try:
                mtime = req.path.stat().st_mtime
            except OSError:
                mtime = 0.0

            task = TrackedTask(
                req_path=req.path,
                req_name=req.name,
                req_stem=req.stem,
                summary=req.summary,
                tool=tool,
                queue_name=queue_name,
                work_dir=str(wd),
                started_at=started_str,
                started_dt=started_dt,
                started_monotonic=time.monotonic(),
                initial_mtime=mtime,
                initial_body_len=len(req.body),
                auto_alert=auto_alert,
                auto_work_log=auto_work_log,
                uploaded=False,
            )
            self._tracked[req.path] = task
            adopted.append(task)
            self.on_log(f"[자동 이어받기] 진행 중인 노트북 요청 감지 등록: {req.name}\n")
        return adopted

    def poll_once(self) -> List[HistoryEntry]:
        """추적 중인 요청 파일들의 완료 여부를 1회 점검하고, 완료된 건은 즉시 자동 업로드한다."""
        completed_entries: List[HistoryEntry] = []
        inbox_dir = Path(str(self.cfg.get("inbox", "")))
        active = [t for t in self._tracked.values() if not t.uploaded]
        if not active:
            return completed_entries

        # 여러 작업을 추적 중이어도 알림 폴더 스캔은 1회만 수행한다.
        recent_alerts_cache = None

        for task in active:
            if task.uploaded:
                continue
            if not task.req_path.is_file():
                continue

            detected_status: Optional[str] = None
            detect_source = ""
            cur_text = ""
            cur_fm: Dict[str, str] = {}
            cur_body = ""
            existing_alert: Optional[Path] = None

            try:
                cur_mtime = task.req_path.stat().st_mtime
            except OSError:
                continue

            # 1. 요청 파일 변경 검사 (status 변경 또는 ## 결과 섹션 완료 줄 추가)
            if cur_mtime != task.initial_mtime:
                try:
                    cur_text = read_utf8(task.req_path)
                    fm_parsed, cur_body = parse_frontmatter(cur_text)
                    cur_fm = fm_parsed or {}
                except Exception:
                    continue

                cur_status = (cur_fm.get("status") or "").strip()
                if cur_status in TERMINAL_STATUSES:
                    detected_status = cur_status
                    detect_source = f"요청 파일 status({cur_status}) 감지"
                else:
                    body_status = detect_result_status_in_body(cur_body, task.initial_body_len)
                    if body_status in TERMINAL_STATUSES:
                        detected_status = body_status
                        detect_source = f"## 결과 섹션({body_status}) 감지"
                    else:
                        # 아직 작업 중 수정(예: 메모 저장)이면 mtime만 갱신하고 계속 대기
                        task.initial_mtime = cur_mtime

            # 2. 요청 파일은 그대로인데 네이티브 AI가 알림 파일을 먼저 만든 경우 감지
            if not detected_status and inbox_dir.is_dir():
                if recent_alerts_cache is None:
                    earliest_dt = min(t.started_dt for t in active)
                    recent_alerts_cache = list_recent_alert_files(inbox_dir, earliest_dt)
                existing_alert = find_existing_alert(
                    inbox_dir,
                    task.req_stem,
                    task.started_dt,
                    recent_alerts=recent_alerts_cache,
                )
                if existing_alert:
                    try:
                        alert_fm, _ = parse_frontmatter(read_alert_text_cached(existing_alert))
                        sit = ((alert_fm or {}).get("상황") or "완료").strip()
                        detected_status = sit if sit in TERMINAL_STATUSES else "완료"
                    except Exception:
                        detected_status = "완료"
                    detect_source = f"알림 파일({existing_alert.name}) 감지"
                    try:
                        cur_text = read_utf8(task.req_path)
                        fm_parsed, cur_body = parse_frontmatter(cur_text)
                        cur_fm = fm_parsed or {}
                    except Exception:
                        continue

            if detected_status:
                entry = self._finalize_and_upload(
                    task=task,
                    final_status=detected_status,
                    detect_source=detect_source,
                    cur_text=cur_text,
                    cur_fm=cur_fm,
                    cur_body=cur_body,
                    existing_alert=existing_alert,
                )
                completed_entries.append(entry)

        return completed_entries

    def manual_complete(
        self,
        req: InboxRequest,
        tool: str,
        work_dir: Path,
        final_status: str = "완료",
        result_note: str = "",
        auto_alert: bool = True,
        auto_work_log: bool = True,
    ) -> HistoryEntry:
        """파일 쓰기 권한이 없는 채팅 등에서 끝냈을 때 사용하는 보조 완료 처리."""
        task = self._tracked.get(req.path)
        if not task or task.uploaded:
            task = self.start_tracking(
                req=req,
                tool=tool,
                work_dir=work_dir,
                mark_in_progress=False,
                auto_alert=auto_alert,
                auto_work_log=auto_work_log,
            )
        cur_text = read_utf8(req.path)
        if result_note.strip():
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            cur_text = append_result_line(
                cur_text,
                f"- {now_str} · {final_status} · {result_note.strip()}",
            )
            write_utf8(req.path, cur_text)
        fm_parsed, cur_body = parse_frontmatter(cur_text)
        return self._finalize_and_upload(
            task=task,
            final_status=final_status,
            detect_source="사용자 수동 완료 보정",
            cur_text=cur_text,
            cur_fm=fm_parsed or {},
            cur_body=cur_body,
            existing_alert=None,
        )

    def _finalize_and_upload(
        self,
        task: TrackedTask,
        final_status: str,
        detect_source: str,
        cur_text: str,
        cur_fm: Dict[str, str],
        cur_body: str,
        existing_alert: Optional[Path],
    ) -> HistoryEntry:
        vault_dir = Path(str(self.cfg.get("vault", "")))
        inbox_dir = Path(str(self.cfg.get("inbox", "")))
        owner_tag = (cur_fm.get("담당") or "").strip() or f"{task.tool}-{task.queue_name}"

        end_dt = datetime.now()
        completed_str = (cur_fm.get("completed_at") or "").strip() or end_dt.strftime("%Y-%m-%d %H:%M")
        started_str = (cur_fm.get("started_at") or "").strip() or task.started_at
        dur_min = calc_duration_min(started_str, completed_str)
        if dur_min is None:
            dur_min = max(0, int(round((end_dt - task.started_dt).total_seconds() / 60.0)))

        # 1. 원본 요청 파일 frontmatter(status·담당·시간 기록) 자동 갱신
        updates: Dict[str, str] = {
            "status": final_status,
            "담당": owner_tag,
            "started_at": started_str,
        }
        if final_status in {"완료", "실패"}:
            updates["처리"] = (cur_fm.get("처리") or "").strip() or completed_str
            updates["completed_at"] = completed_str
            updates["duration_min"] = (cur_fm.get("duration_min") or "").strip() or str(dur_min)

        updated_text = set_frontmatter_values(cur_text, updates)
        if not has_result_section(updated_text):
            updated_text = append_result_line(
                updated_text,
                f"- {completed_str} · {final_status} · 노트북 네이티브 앱({owner_tag}) 작업 완료 (소요 {dur_min}분)",
            )
        try:
            write_utf8(task.req_path, updated_text)
        except Exception as exc:
            self.on_log(f"[경고] 요청 파일 최종 갱신 오류: {exc}\n")

        _, final_body = parse_frontmatter(updated_text)
        result_summary = extract_result_summary(
            final_body,
            fallback=f"노트북 네이티브 앱({owner_tag})에서 '{task.summary[:60]}' 작업을 {final_status} 처리함 (소요 {dur_min}분)",
        )

        # 2. 알림 파일 자동 업로드 (중복 방지)
        alert_file_str = ""
        if task.auto_alert and final_status in TERMINAL_STATUSES and inbox_dir.is_dir():
            found_alert = existing_alert or find_existing_alert(inbox_dir, task.req_stem, task.started_dt)
            if found_alert:
                alert_file_str = str(found_alert)
                self.on_log(f"[알림 유지] 네이티브 앱이 이미 생성한 알림 확인: {found_alert.name}\n")
            else:
                notify_mode = "묶음" if final_status == "완료" else "즉시"
                todo = (
                    "결과 확인"
                    if final_status == "완료"
                    else "요청 파일의 ## 결과 내용을 확인한 뒤 후속 조치"
                )
                try:
                    alert_path = create_alert_file(
                        inbox_dir=inbox_dir,
                        req_stem=task.req_stem,
                        tool=task.tool,
                        queue_name=task.queue_name,
                        situation=final_status,
                        notify_mode=notify_mode,
                        title_hint=task.req_stem.split("-")[-1][:18],
                        summary=result_summary,
                        todo=todo,
                        started_at=started_str,
                        completed_at=completed_str if final_status in {"완료", "실패"} else "",
                        duration_min=dur_min if final_status in {"완료", "실패"} else None,
                    )
                    alert_file_str = str(alert_path)
                    self.on_log(f"[자동 업로드] 알림 파일 생성 완료: {alert_path.name}\n")
                except Exception as exc:
                    self.on_log(f"[경고] 알림 파일 생성 오류: {exc}\n")

        # 3. 볼트 AI 작업 기록 자동 업로드
        work_log_str = ""
        if task.auto_work_log and final_status == "완료" and vault_dir.is_dir():
            try:
                wl = append_vault_work_log(
                    vault_dir=vault_dir,
                    tool=task.tool,
                    req_stem=task.req_stem,
                    summary=f"노트북 하이브리드 앱에서 '{task.summary[:55]}' 완료 (소요 {dur_min}분)",
                    queue_name=task.queue_name,
                )
                if wl:
                    work_log_str = str(wl)
                    self.on_log(f"[자동 업로드] 볼트 작업 기록 반영: {wl.name}\n")
            except Exception as exc:
                self.on_log(f"[경고] 볼트 작업 기록 반영 오류: {exc}\n")

        # 4. 로컬 이력 저장 및 추적 완료 처리
        task.uploaded = True
        try:
            task.initial_mtime = task.req_path.stat().st_mtime
        except OSError:
            pass

        resolved_sid = ""
        if self._session_id_resolver is not None:
            try:
                resolved_sid = self._session_id_resolver(task.req_path) or ""
            except Exception:
                resolved_sid = ""

        entry = HistoryEntry(
            run_id=end_dt.strftime("%Y%m%d-%H%M%S"),
            request_name=task.req_name,
            request_path=str(task.req_path),
            summary=task.summary,
            tool=task.tool,
            queue_name=task.queue_name,
            work_dir=task.work_dir,
            status=final_status,
            detect_source=detect_source,
            started_at=started_str,
            completed_at=completed_str,
            duration_min=dur_min,
            result_summary=result_summary,
            alert_file=alert_file_str,
            work_log_file=work_log_str,
            session_id=resolved_sid,
        )
        append_history(entry, path=self.history_path)
        self.on_log(
            f"[자동 완료] {task.req_name} · 상태={final_status} · 소요={dur_min}분 · 경로={detect_source}\n"
        )
        return entry
