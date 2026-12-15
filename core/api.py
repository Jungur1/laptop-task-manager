# -*- coding: utf-8 -*-
"""PyWebView JS-Python 브리지 API (노트북 하이브리드 작업 관리 대시보드).

설계 원칙 유지:
- 실제 작업은 사용자가 Antigravity(agy)·Claude 네이티브 GUI 앱 또는 cmd 창 없는 백그라운드 CLI로 직접 수행한다.
- 커스텀 앱은 현황판 표시, 작업 시작 보조(복사·폴더 열기·네이티브 앱/CLI 실행),
  그리고 창이 열려 있는 동안의 완료 자동 감지 및 결과 자동 업로드만 담당한다.
- 백그라운드 서비스·상시 감시·자동 시작은 절대 없다.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
import webbrowser
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import (
    APP_DIR,
    DATA_DIR,
    DESKTOP_RESERVED_QUEUES,
    load_config,
    sanitize_queue_name,
    save_config,
)
from .shortcuts import (
    DEFAULT_CLI_START_SHORTCUT,
    DEFAULT_GUI_START_SHORTCUT,
    DEFAULT_SHORTCUT_START_MODE,
    DEFAULT_START_SHORTCUT,
    sanitize_last_start_mode,
    sanitize_shortcut_start_mode,
    validate_shortcut,
    validate_shortcut_pair,
)
from .updater import (
    build_cached_result,
    compare_semver,
    fetch_latest_release,
    is_cache_valid_for_today,
    is_safe_update_url,
    prepare_and_apply_update,
    read_and_consume_update_result,
    sanitize_update_cache,
)
from .version import APP_VERSION, GITHUB_RELEASES_URL, GITHUB_REPO_URL
from .cli_runner import (
    CliProcessManager,
    CliRunRecord,
    detect_installed_clis,
    resolve_cli_target,
)
from .history import HistoryEntry, load_history
from .inbox import (
    InboxRequest,
    clear_inbox_cache,
    invalidate_inbox_entry,
    load_single_request,
    scan_inbox,
)
from .launcher import (
    build_clipboard_prompt,
    launch_native_app,
    open_path_in_explorer,
)
from .watcher import CompletionWatcher

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def copy_to_windows_clipboard(text: str) -> bool:
    """콘솔 창 없이 Win32 Unicode 클립보드에 UTF-16 텍스트를 복사한다."""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_bool
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.EmptyClipboard.restype = ctypes.c_bool
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.restype = ctypes.c_bool

        data = text.encode("utf-16-le") + b"\x00\x00"
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h_mem:
                return False
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                return False
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(h_mem)
            if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                return False
            return True
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


class DashboardAPI:
    """프론트엔드(Apple Liquid Glass UI)에서 호출하는 PyWebView 브리지."""

    def __init__(
        self,
        history_path: Path | None = None,
        cli_manager: Optional[CliProcessManager] = None,
        config_path: Path | None = None,
        update_fetcher: Optional[Callable[[str, float], Tuple[int, str, Dict[str, str]]]] = None,
        app_dir: Path | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self.app_dir: Path = app_dir or APP_DIR
        self.data_dir: Path = data_dir or DATA_DIR
        self.config_path = config_path
        self.cfg: Dict[str, Any] = load_config(config_path)
        self.history_path = history_path
        self._update_fetcher = update_fetcher
        self._update_checking: bool = False
        self._update_manual_last: bool = False
        self._update_installing: bool = False
        self._updating_restart: bool = False
        self._update_install_state: Dict[str, Any] = {
            "active": False,
            "stage": "idle",
            "percent": 0,
            "message": "",
            "fromVersion": APP_VERSION,
            "toVersion": "",
            "assetName": "",
            "downloadedBytes": 0,
            "totalBytes": 0,
            "sha256": "",
            "sha256Verified": False,
            "errorCode": "",
            "errorMessage": "",
            "recoveryGuide": "",
        }
        self._last_update_result: Optional[Dict[str, Any]] = None
        self._update_info: Dict[str, Any] = self._init_update_info_from_cfg(self.cfg)
        self._lock = threading.RLock()
        self.logs: List[str] = []
        self.requests: List[InboxRequest] = []
        self._req_by_path: Dict[str, InboxRequest] = {}
        self._history_cache: List[HistoryEntry] = []
        self._history_sig: Optional[Tuple[int, int]] = None
        self._last_filter_mode: str = "laptop_pending"
        self._last_sync_str: str = ""
        self._last_error: str = ""
        self._env_check_cache: Optional[Dict[str, Any]] = None
        self._env_check_cfg_sig: Optional[Tuple[Any, ...]] = None
        self._window: Any = None
        self._scan_running: bool = False
        self._pending_scan: Optional[Tuple[str, bool]] = None
        self._scan_seq: int = 0
        self._poll_running: bool = False
        self._last_poll_result: Dict[str, Any] = {
            "completedCount": 0,
            "completed": [],
            "watcherStatus": None,
            "logs": [],
            "shouldRefresh": False,
        }
        self.cli_manager = cli_manager or CliProcessManager(
            on_log=self._append_log,
            on_change=self._on_cli_state_change,
            on_output=self._on_cli_output,
        )
        self.watcher = CompletionWatcher(
            cfg=self.cfg,
            on_log=self._append_log,
            history_path=history_path,
            session_id_resolver=self.cli_manager.get_session_id,
        )
        self._consume_startup_update_result()

    def _consume_startup_update_result(self) -> None:
        """직전 자동 업데이트 실행 결과(data/update_result.json)를 읽어 로그·상태에 반영한다."""
        result = read_and_consume_update_result(self.data_dir)
        if not result:
            return
        self._last_update_result = result
        status = str(result.get("status") or "")
        from_ver = str(result.get("fromVersion") or "")
        to_ver = str(result.get("toVersion") or APP_VERSION)
        if status == "success":
            self._append_log(f"[업데이트 완료] v{from_ver} → v{to_ver} 자동 업데이트가 완료되었습니다.")
            # 캐시된 최신 버전이 현재 버전 이하이면 배지가 바로 사라지도록 갱신
            cached = self.cfg.get("updateCheckCache")
            if isinstance(cached, dict):
                cmp_val = compare_semver(APP_VERSION, str(cached.get("latestVersion") or ""))
                if cmp_val is not None and cmp_val <= 0:
                    rebuilt = build_cached_result(cached, current_version=APP_VERSION)
                    self._update_info = rebuilt
                    updated_cfg = dict(self.cfg)
                    updated_cfg["updateCheckCache"] = sanitize_update_cache(rebuilt)
                    self.cfg = updated_cfg
                    try:
                        save_config(updated_cfg, self.config_path)
                    except Exception:
                        pass
        elif status == "failed":
            err_msg = str(result.get("errorMessage") or "교체 실패")
            self._append_log(f"[업데이트 실패] {err_msg} (기존 버전 유지됨)")

    def is_updating_restart(self) -> bool:
        with self._lock:
            return bool(self._updating_restart)

    def _init_update_info_from_cfg(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        cache = cfg.get("updateCheckCache")
        if isinstance(cache, dict) and cache.get("latestVersion"):
            return build_cached_result(cache, current_version=APP_VERSION)
        return {
            "ok": True,
            "status": "idle",
            "hasUpdate": False,
            "currentVersion": APP_VERSION,
            "latestVersion": "",
            "latestTag": "",
            "releaseName": "",
            "publishedAt": "",
            "publishedAtRaw": "",
            "releaseNotes": "",
            "releaseUrl": GITHUB_RELEASES_URL,
            "downloadUrl": GITHUB_RELEASES_URL,
            "assetName": "",
            "repoUrl": GITHUB_REPO_URL,
            "checkedAt": str(cache.get("checkedAt", "")) if isinstance(cache, dict) else "",
            "checkedDate": str(cache.get("checkedDate", "")) if isinstance(cache, dict) else "",
            "fromCache": False,
            "errorCode": str(cache.get("errorCode", "")) if isinstance(cache, dict) else "",
            "errorMessage": str(cache.get("errorMessage", "")) if isinstance(cache, dict) else "",
        }

    def _on_cli_state_change(self, _rec: CliRunRecord) -> None:
        self._notify_js("__onCliEvent")

    def _on_cli_output(self, _rec: CliRunRecord) -> None:
        self._notify_js("__onCliOutput")

    def get_logs(self) -> Dict[str, Any]:
        """실시간 CLI 출력 및 활동 로그와 실행 중 CLI 상태만 경량으로 반환한다."""
        with self._lock:
            logs_copy = list(self.logs)
        return {
            "logs": logs_copy,
            "cliStatus": {
                "runningCount": self.cli_manager.running_count(),
                "running": self.cli_manager.list_running(),
            },
        }

    def shutdown(self) -> int:
        """앱 종료 시 실행 중인 CLI 자식 프로세스와 임시 파일을 모두 정리한다."""
        return self.cli_manager.terminate_all()

    def attach_window(self, window: Any) -> None:
        self._window = window

    def _notify_js(self, fn_name: str) -> None:
        win = self._window
        if not win:
            return
        try:
            win.evaluate_js(f"window.{fn_name} && window.{fn_name}()")
        except Exception:
            pass

    def _append_log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        cleaned = msg.rstrip("\r\n")
        if not cleaned:
            return
        with self._lock:
            self.logs.append(f"[{stamp}] {cleaned}")
            if len(self.logs) > 400:
                self.logs = self.logs[-400:]

    def _load_history_cached(self) -> List[HistoryEntry]:
        from .history import HISTORY_PATH

        target = self.history_path or HISTORY_PATH
        try:
            st = target.stat()
            sig: Optional[Tuple[int, int]] = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None

        with self._lock:
            if sig is None:
                self._history_sig = None
                self._history_cache = []
                return []
            if self._history_sig == sig:
                return list(self._history_cache)

        loaded = load_history(self.history_path)
        with self._lock:
            self._history_sig = sig
            self._history_cache = loaded
            return list(loaded)

    def _serialize_request(self, req: InboxRequest, include_body: bool = True) -> Dict[str, Any]:
        cli_target = resolve_cli_target(req.to_agent)
        cli_run = self.cli_manager.get_run_info(req.path)
        can_resume_cli = bool(
            (cli_run and cli_run.get("canResume"))
            or (cli_target.supported and req.status in {"처리중", "완료", "확인필요", "실패", "보류"})
        )
        return {
            "path": str(req.path),
            "name": req.name,
            "stem": req.stem,
            "status": req.status,
            "fromAgent": req.from_agent,
            "toAgent": req.to_agent,
            "queueTag": req.queue_tag,
            "priority": req.priority,
            "created": req.created,
            "deadline": req.deadline,
            "owner": req.owner,
            "startedAt": req.started_at,
            "completedAt": req.completed_at,
            "durationMin": req.duration_min,
            "summary": req.summary,
            "workFolder": req.work_folder,
            "body": req.body if include_body else "",
            "isLaptopTarget": req.is_laptop_target,
            "isDesktopQueue": req.is_desktop_queue,
            "recommendedTool": req.recommended_tool,
            "isTracking": self.watcher.is_tracking(req.path),
            "cliTarget": cli_target.to_dict(),
            "cliRun": cli_run,
            "canResumeCli": can_resume_cli,
        }

    def _build_queue_cards(
        self,
        items: List[InboxRequest],
        history: List[HistoryEntry],
    ) -> List[Dict[str, Any]]:
        """데스크탑 AI 작업 실시간 현황판 스타일의 엔진/큐 카드 데이터를 생성한다."""
        qname = sanitize_queue_name(str(self.cfg.get("queueName", "laptop")))
        today_prefix = datetime.now().strftime("%Y-%m-%d")
        active = self.watcher.active_tasks()
        cards: List[Dict[str, Any]] = []

        for tool_id, title, accent in (
            ("agy", f"Antigravity · {qname}", "blue"),
            ("claude", f"Claude · {qname}", "coral"),
        ):
            match_tools = {"claude", "claude-code"} if tool_id == "claude" else {"agy", "codex"}
            tool_active = [t for t in active if t.tool in match_tools]
            tool_pending = [
                r for r in items if r.recommended_tool == tool_id and r.status == "대기"
            ]
            tool_inprog = [
                r for r in items if r.recommended_tool == tool_id and r.status == "처리중"
            ]
            tool_hist = [h for h in history if h.tool in match_tools]
            today_hist = [h for h in tool_hist if (h.completed_at or "").startswith(today_prefix)]
            today_done = sum(1 for h in today_hist if h.status == "완료")
            today_check = sum(1 for h in today_hist if h.status == "확인필요")
            today_fail = sum(1 for h in today_hist if h.status == "실패")

            if tool_active:
                cur = tool_active[0]
                elapsed = max(0, int(time.monotonic() - cur.started_monotonic))
                mm, ss = divmod(elapsed, 60)
                state = "진행중"
                state_label = f"자동 감지 중 · {mm:02d}:{ss:02d}"
                headline = cur.summary
                subline = f"{cur.req_name} · 시작 {cur.started_at}"
                target_req_path = str(cur.req_path)
            elif tool_inprog:
                r = tool_inprog[0]
                state = "진행중"
                state_label = "처리중"
                headline = r.summary
                subline = f"{r.name} · 담당 {r.owner or qname}"
                target_req_path = str(r.path)
            elif tool_hist:
                latest = tool_hist[0]
                state = "대기"
                hhmm = latest.completed_at[-5:] if len(latest.completed_at) >= 5 else ""
                state_label = f"대기 · 대기요청 {len(tool_pending)}건" if tool_pending else "대기"
                headline = f"최근 ({hhmm}): {latest.summary}" if hhmm else latest.summary
                subline = f"{latest.status} · 소요 {latest.duration_min}분 · {latest.detect_source}"
                target_req_path = latest.request_path
            else:
                state = "대기"
                state_label = f"대기 · 대기요청 {len(tool_pending)}건" if tool_pending else "대기"
                headline = "추적 중인 작업 없음"
                subline = (
                    f"시작 대기 중인 {tool_id} 요청 {len(tool_pending)}건이 있습니다."
                    if tool_pending
                    else "새 요청을 선택하고 작업 시작 보조를 누르세요."
                )
                target_req_path = str(tool_pending[0].path) if tool_pending else ""

            cards.append(
                {
                    "id": tool_id,
                    "title": title,
                    "subtitle": f"{tool_id}-{qname}",
                    "accent": accent,
                    "state": state,
                    "stateLabel": state_label,
                    "headline": headline,
                    "subline": subline,
                    "pendingCount": len(tool_pending),
                    "activeCount": len(tool_active),
                    "todayDone": today_done,
                    "todayCheck": today_check,
                    "todayFail": today_fail,
                    "targetReqPath": target_req_path,
                }
            )

        return cards

    def _watcher_status(self) -> Dict[str, Any]:
        active = self.watcher.active_tasks()
        interval_sec = float(self.cfg.get("watchIntervalSec", 4.0))
        if not active:
            return {
                "activeCount": 0,
                "elapsedSec": 0,
                "elapsedText": "00:00",
                "intervalSec": interval_sec,
                "mode": "idle",
                "label": "대기 중 (감지 휴면 · CPU 0%)",
                "tasks": [],
            }
        oldest = min(t.started_monotonic for t in active)
        elapsed = max(0, int(time.monotonic() - oldest))
        mm, ss = divmod(elapsed, 60)
        return {
            "activeCount": len(active),
            "elapsedSec": elapsed,
            "elapsedText": f"{mm:02d}:{ss:02d}",
            "intervalSec": interval_sec,
            "mode": "watching",
            "label": f"완료 자동 감지 중 ({len(active)}건 · {mm:02d}:{ss:02d})",
            "tasks": [
                {
                    "reqPath": str(t.req_path),
                    "reqName": t.req_name,
                    "summary": t.summary,
                    "tool": t.tool,
                    "startedAt": t.started_at,
                }
                for t in active
            ],
        }

    def _build_state_payload(self, include_body: bool = False) -> Dict[str, Any]:
        with self._lock:
            items = list(self.requests)
            logs_copy = list(self.logs)
            cfg_copy = dict(self.cfg)
            last_sync = self._last_sync_str
            last_err = self._last_error
            filter_mode = self._last_filter_mode
            scan_seq = self._scan_seq
            scanning = self._scan_running
        history = self._load_history_cached()
        return {
            "ok": not bool(last_err),
            "error": last_err,
            "appVersion": APP_VERSION,
            "updateStatus": self.get_update_status(),
            "lastSync": last_sync,
            "filterMode": filter_mode,
            "scanSeq": scan_seq,
            "scanning": scanning,
            "config": cfg_copy,
            "envCheck": self._get_cached_env_check(cfg_copy),
            "requests": [self._serialize_request(r, include_body=include_body) for r in items],
            "queueCards": self._build_queue_cards(items, history),
            "watcherStatus": self._watcher_status(),
            "cliStatus": {
                "runningCount": self.cli_manager.running_count(),
                "running": self.cli_manager.list_running(),
            },
            "history": [asdict(h) for h in history],
            "logs": logs_copy,
        }

    @staticmethod
    def _env_cfg_signature(c: Dict[str, Any]) -> Tuple[Any, ...]:
        return (
            str(c.get("vault", "")).strip(),
            str(c.get("inbox", "")).strip(),
            str(c.get("workDir", "")).strip(),
            str(c.get("agyAppPath", "")).strip(),
            str(c.get("claudeAppPath", "")).strip(),
            str(c.get("queueName", "laptop")).strip().lower(),
            bool(c.get("onboardingDone", False)),
        )

    def _get_cached_env_check(
        self,
        cfg_override: Optional[Dict[str, Any]] = None,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """시작·설정 변경·오류 발생·강제 새로고침 시에만 환경을 재점검하고 평소에는 캐시된 결과를 반환한다."""
        c = cfg_override if cfg_override is not None else self.cfg
        sig = self._env_cfg_signature(c)
        with self._lock:
            if not force_refresh and self._env_check_cache is not None and self._env_check_cfg_sig == sig:
                return dict(self._env_check_cache)
        result = self.check_environment(c)
        with self._lock:
            self._env_check_cache = dict(result)
            self._env_check_cfg_sig = sig
        return result

    def check_environment(self, cfg_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """첫 실행 온보딩 및 오류 복구용 로컬 환경 진단(빠른 로컬 경로 존재 확인만 수행)."""
        import os

        c = cfg_override if cfg_override is not None else self.cfg
        vault_str = str(c.get("vault", "")).strip()
        inbox_str = str(c.get("inbox", "")).strip()
        work_str = str(c.get("workDir", "")).strip()
        agy_str = os.path.expandvars(str(c.get("agyAppPath", "")).strip())
        claude_str = os.path.expandvars(str(c.get("claudeAppPath", "")).strip())
        qname = str(c.get("queueName", "laptop")).strip().lower()

        def _app_ok(val: str) -> bool:
            if not val:
                return False
            if val.lower().startswith("shell:"):
                return True
            return Path(val).is_file()

        vault_ok = bool(vault_str) and Path(vault_str).is_dir()
        inbox_ok = bool(inbox_str) and Path(inbox_str).is_dir()
        work_ok = bool(work_str) and Path(work_str).is_dir()
        agy_ok = _app_ok(agy_str)
        claude_ok = _app_ok(claude_str)
        queue_ok = bool(qname) and qname not in DESKTOP_RESERVED_QUEUES

        res = {
            "vaultExists": vault_ok,
            "inboxExists": inbox_ok,
            "workDirExists": work_ok,
            "agyDetected": agy_ok,
            "claudeDetected": claude_ok,
            "clis": detect_installed_clis(),
            "queueValid": queue_ok,
            "allReady": vault_ok and inbox_ok and queue_ok and (agy_ok or claude_ok),
            "onboardingDone": bool(c.get("onboardingDone", False)),
        }
        if cfg_override is None:
            sig = self._env_cfg_signature(c)
            with self._lock:
                self._env_check_cache = dict(res)
                self._env_check_cfg_sig = sig
        return res

    def complete_onboarding(self, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """첫 실행 온보딩을 완료 처리하고 선택적으로 경로 설정을 저장한다."""
        data = dict(payload or {})
        raw_q = str(data.get("queueName", self.cfg.get("queueName", "laptop"))).strip().lower()
        if raw_q in DESKTOP_RESERVED_QUEUES:
            return {
                "ok": False,
                "message": "q1, q2, q3는 데스크탑 전용 큐입니다. 노트북 전용 이름(예: laptop)을 사용하세요.",
            }

        new_cfg = dict(self.cfg)
        for key in ("vault", "inbox", "workDir", "agyAppPath", "claudeAppPath"):
            if key in data and str(data.get(key, "")).strip():
                new_cfg[key] = str(data.get(key, "")).strip()
        new_cfg["queueName"] = sanitize_queue_name(raw_q)
        new_cfg["onboardingDone"] = True

        save_config(new_cfg, self.config_path)
        env_checked = self.check_environment(new_cfg)
        with self._lock:
            self.cfg = new_cfg
            self._env_check_cache = dict(env_checked)
            self._env_check_cfg_sig = self._env_cfg_signature(new_cfg)
        clear_inbox_cache()
        self.watcher.update_config(new_cfg)
        self._append_log(f"[온보딩 완료] 큐={new_cfg['queueName']} · 요청함={new_cfg['inbox']}")
        return {
            "ok": True,
            "config": new_cfg,
            "envCheck": env_checked,
            "message": "초기 설정이 완료되었습니다.",
        }

    def _refresh_single_request_in_memory(self, req_path: str) -> None:
        """단일 요청 파일 변경 직후 전체 폴더를 다시 스캔하지 않고 해당 1건만 갱신한다."""
        invalidate_inbox_entry(req_path)
        updated = load_single_request(Path(req_path), self.cfg, force_reload=True)
        with self._lock:
            if updated is None:
                self._req_by_path.pop(req_path, None)
                self.requests = [r for r in self.requests if str(r.path) != req_path]
                return
            self._req_by_path[req_path] = updated
            replaced = False
            new_list: List[InboxRequest] = []
            for r in self.requests:
                if str(r.path) == req_path:
                    fm = self._last_filter_mode
                    keep = True
                    if fm == "laptop_pending":
                        keep = updated.is_laptop_target and updated.status in {"대기", "처리중", "확인필요", "보류"}
                    elif fm == "laptop_all":
                        keep = updated.is_laptop_target
                    elif fm == "all_pending":
                        keep = updated.status in {"대기", "처리중"}
                    if keep:
                        new_list.append(updated)
                    replaced = True
                else:
                    new_list.append(r)
            if not replaced:
                new_list.insert(0, updated)
            self.requests = new_list

    # ---------- 프론트엔드 호출 API ----------

    def get_state(
        self,
        filter_mode: str = "laptop_pending",
        include_body: bool = True,
        force_reload: bool = False,
    ) -> Dict[str, Any]:
        mode = filter_mode or "laptop_pending"
        with self._lock:
            self._last_filter_mode = mode
            cfg_snapshot = dict(self.cfg)

        items, err = scan_inbox(cfg_snapshot, filter_mode=mode, force_reload=force_reload)
        sync_str = datetime.now().strftime("%H:%M:%S")

        if not err:
            default_wd = Path(str(cfg_snapshot.get("workDir") or Path.home()))
            self.watcher.adopt_in_progress(
                items,
                default_work_dir=default_wd,
                auto_alert=bool(cfg_snapshot.get("autoCreateAlert", True)),
                auto_work_log=bool(cfg_snapshot.get("autoAppendWorkLog", True)),
            )

        with self._lock:
            self._last_sync_str = sync_str
            self._last_error = err or ""
            self.requests = items
            self._req_by_path = {str(r.path): r for r in items}
            self._scan_seq += 1
            if force_reload or bool(err):
                self._env_check_cache = None
                self._env_check_cfg_sig = None

        return self._build_state_payload(include_body=include_body)

    def start_refresh_async(
        self,
        filter_mode: str = "laptop_pending",
        force_reload: bool = False,
    ) -> Dict[str, Any]:
        """단발 워커 스레드에서 비동기 스캔을 실행한다(상시 백그라운드 루프 없음)."""
        mode = filter_mode or "laptop_pending"
        with self._lock:
            if self._scan_running:
                self._pending_scan = (mode, bool(force_reload))
                return {"started": True, "queued": True, "scanSeq": self._scan_seq}
            self._scan_running = True
            self._pending_scan = None

        def _worker(first_mode: str, first_force: bool) -> None:
            cur_mode, cur_force = first_mode, first_force
            try:
                while True:
                    self.get_state(
                        filter_mode=cur_mode,
                        include_body=False,
                        force_reload=cur_force,
                    )
                    with self._lock:
                        nxt = self._pending_scan
                        self._pending_scan = None
                        if nxt is None:
                            self._scan_running = False
                            break
                        cur_mode, cur_force = nxt
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
                    self._scan_running = False
            finally:
                self._notify_js("__onRefreshDone")

        threading.Thread(target=_worker, args=(mode, bool(force_reload)), daemon=True).start()
        return {"started": True, "queued": False, "scanSeq": self._scan_seq}

    def get_cached_state(self) -> Dict[str, Any]:
        """디스크 I/O 없이 메모리 캐시된 경량 대시보드 상태를 즉시 반환한다."""
        return self._build_state_payload(include_body=False)

    def get_request_detail(self, req_path: str) -> Dict[str, Any]:
        """선택한 단일 요청 1건의 본문(body)만 지연 로딩으로 반환한다."""
        with self._lock:
            req = self._req_by_path.get(req_path)
        if req is None and req_path:
            req = load_single_request(Path(req_path), self.cfg, force_reload=False)
        if req is None:
            return {"ok": False, "body": "", "message": "요청 파일을 찾을 수 없습니다."}
        return {
            "ok": True,
            "request": self._serialize_request(req, include_body=True),
        }

    def poll_watcher(self) -> Dict[str, Any]:
        """창이 열려 있고 추적 중인 작업이 있을 때만 호출되는 1회 완료 점검."""
        if not self.watcher.active_tasks():
            with self._lock:
                logs_copy = list(self.logs)
            return {
                "completedCount": 0,
                "completed": [],
                "watcherStatus": self._watcher_status(),
                "logs": logs_copy,
                "shouldRefresh": False,
            }
        completed = self.watcher.poll_once()
        for entry in completed:
            if entry.request_path:
                self._refresh_single_request_in_memory(entry.request_path)
        with self._lock:
            logs_copy = list(self.logs)
        return {
            "completedCount": len(completed),
            "completed": [asdict(c) for c in completed],
            "watcherStatus": self._watcher_status(),
            "logs": logs_copy,
            "shouldRefresh": len(completed) > 0,
        }

    def poll_watcher_async(self) -> Dict[str, Any]:
        """추적 중인 작업이 있을 때만 단발 스레드에서 완료 여부를 점검한다."""
        if not self.watcher.active_tasks():
            with self._lock:
                logs_copy = list(self.logs)
            return {
                "idle": True,
                "completedCount": 0,
                "watcherStatus": self._watcher_status(),
                "logs": logs_copy,
            }
        with self._lock:
            if self._poll_running:
                return {"idle": False, "busy": True}
            self._poll_running = True

        def _worker() -> None:
            try:
                res = self.poll_watcher()
                with self._lock:
                    self._last_poll_result = res
            finally:
                with self._lock:
                    self._poll_running = False
                self._notify_js("__onWatcherDone")

        threading.Thread(target=_worker, daemon=True).start()
        return {"idle": False, "started": True}

    def get_last_poll_result(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._last_poll_result)

    def start_task(
        self,
        req_path: str,
        tool: str,
        work_dir: str,
        auto_alert: bool = True,
        auto_work_log: bool = True,
        open_app: bool = True,
        force_overwrite: bool = False,
    ) -> Dict[str, Any]:
        req = self._req_by_path.get(req_path)
        if not req:
            return {"ok": False, "message": "선택한 요청을 찾을 수 없습니다. 새로고침 후 다시 시도하세요."}

        wd = Path((work_dir or "").strip() or str(self.cfg.get("workDir") or Path.home()))
        vault_dir = Path(str(self.cfg.get("vault", "")))
        queue_name = sanitize_queue_name(str(self.cfg.get("queueName", "laptop")))
        tool_norm = "claude" if tool == "claude" else "agy"

        if not force_overwrite:
            conflict = self.watcher.check_in_progress_conflict(req.path, tool_norm)
            if conflict:
                self._append_log(
                    f"[덮어쓰기 방지] {req.name} · 이미 '{conflict['owner']}'이(가) 처리중이라 GUI 시작을 중단했습니다."
                )
                self._refresh_single_request_in_memory(req_path)
                return {
                    "ok": False,
                    "errorCode": "IN_PROGRESS_CONFLICT",
                    "currentStatus": conflict["status"],
                    "currentOwner": conflict["owner"],
                    "message": (
                        f"이 요청은 이미 '{conflict['owner']}'이(가) 처리중입니다. "
                        "다른 담당의 작업을 덮어쓰지 않도록 실행을 중단했습니다."
                    ),
                    "state": self._build_state_payload(include_body=False),
                }

        self.watcher.start_tracking(
            req=req,
            tool=tool_norm,
            work_dir=wd,
            mark_in_progress=True,
            auto_alert=bool(auto_alert),
            auto_work_log=bool(auto_work_log),
            force_overwrite=bool(force_overwrite),
        )

        prompt_text = build_clipboard_prompt(req, tool_norm, queue_name, wd, vault_dir)
        copied = copy_to_windows_clipboard(prompt_text)
        if copied:
            self._append_log(f"[복사 완료] 요청 프롬프트를 클립보드에 복사했습니다 ({len(prompt_text)}자)")
        else:
            self._append_log("[경고] 클립보드 복사에 실패했습니다. 다시 시도해 주세요.")

        app_ok = True
        app_msg = ""
        if open_app:
            app_ok, app_msg = launch_native_app(tool_norm, self.cfg, work_dir=wd)
            self._append_log(f"[앱 실행] {app_msg}")

        self._record_last_start_mode("gui")
        self._refresh_single_request_in_memory(req_path)
        return {
            "ok": True,
            "copied": copied,
            "copiedChars": len(prompt_text),
            "appOk": app_ok,
            "appMessage": app_msg,
            "message": "GUI 작업 시작 완료: 프롬프트 복사 + 완료 자동 감지 등록"
            + (" + 네이티브 앱 실행" if open_app and app_ok else ""),
            "state": self._build_state_payload(include_body=False),
        }

    def start_cli_task(
        self,
        req_path: str,
        work_dir: str = "",
        auto_alert: bool = True,
        auto_work_log: bool = True,
        force_overwrite: bool = False,
    ) -> Dict[str, Any]:
        """사용자가 'CLI로 시작'을 눌렀을 때만 수신자(to:)에 맞는 CLI를 cmd 창 없이 백그라운드로 실행한다."""
        with self._lock:
            req = self._req_by_path.get(req_path)
        if req is None and req_path:
            req = load_single_request(Path(req_path), self.cfg, force_reload=False)
        if req is None:
            return {
                "ok": False,
                "errorCode": "NOT_FOUND",
                "message": "선택한 요청을 찾을 수 없습니다. 새로고침 후 다시 시도하세요.",
            }

        target = resolve_cli_target(req.to_agent)
        if target.supported and not force_overwrite:
            conflict = self.watcher.check_in_progress_conflict(req.path, target.cli_id)
            if conflict:
                self._append_log(
                    f"[덮어쓰기 방지] {req.name} · 이미 '{conflict['owner']}'이(가) 처리중이라 CLI 시작을 중단했습니다."
                )
                self._refresh_single_request_in_memory(req_path)
                return {
                    "ok": False,
                    "errorCode": "IN_PROGRESS_CONFLICT",
                    "currentStatus": conflict["status"],
                    "currentOwner": conflict["owner"],
                    "message": (
                        f"이 요청은 이미 '{conflict['owner']}'이(가) 처리중입니다. "
                        "다른 담당의 작업을 덮어쓰지 않도록 실행을 중단했습니다."
                    ),
                    "state": self._build_state_payload(include_body=False),
                }

        queue_name = sanitize_queue_name(str(self.cfg.get("queueName", "laptop")))
        res = self.cli_manager.start(
            req=req,
            queue_name=queue_name,
            ui_work_dir=work_dir,
            cfg=self.cfg,
        )
        if not res.get("ok"):
            res["state"] = self._build_state_payload(include_body=False)
            return res

        cli_id = str(res["cliTarget"]["cliId"])
        resolved_wd = Path(str(res["workDir"]))
        self.watcher.start_tracking(
            req=req,
            tool=cli_id,
            work_dir=resolved_wd,
            mark_in_progress=True,
            auto_alert=bool(auto_alert),
            auto_work_log=bool(auto_work_log),
            force_overwrite=bool(force_overwrite),
        )
        self._record_last_start_mode("cli")
        self._refresh_single_request_in_memory(req_path)
        res["state"] = self._build_state_payload(include_body=False)
        return res

    def stop_cli_task(self, req_path: str) -> Dict[str, Any]:
        """실행 중인 요청의 CLI 자식 프로세스를 즉시 중지한다."""
        if not req_path:
            return {"ok": False, "message": "중지할 요청을 먼저 선택하세요."}
        res = self.cli_manager.stop(req_path)
        self._refresh_single_request_in_memory(req_path)
        res["state"] = self._build_state_payload(include_body=False)
        return res

    def resume_cli_session(
        self,
        req_path: str,
        force_while_running: bool = False,
        stop_running_first: bool = False,
        cli_id_override: str = "",
        work_dir_override: str = "",
        session_id_override: str = "",
        req_name_override: str = "",
    ) -> Dict[str, Any]:
        """백그라운드로 실행했거나 실행 중인 CLI 세션을 새 터미널에서 이어받는다."""
        with self._lock:
            req = self._req_by_path.get(req_path) if req_path else None
        if req is None and req_path and Path(req_path).is_file():
            req = load_single_request(Path(req_path), self.cfg, force_reload=False)

        req_name = (req_name_override or "").strip() or (req.name if req else (Path(req_path).name if req_path else ""))
        cli_run = self.cli_manager.get_run_info(req_path) if req_path else None

        cli_id = (cli_id_override or "").strip()
        if not cli_id and cli_run:
            cli_id = str(cli_run.get("cliId") or "")
        if not cli_id and req:
            target = resolve_cli_target(req.to_agent)
            if target.supported:
                cli_id = target.cli_id
            elif req.owner:
                owner_target = resolve_cli_target(req.owner)
                if owner_target.supported:
                    cli_id = owner_target.cli_id

        if not cli_id:
            return {
                "ok": False,
                "errorCode": "UNSUPPORTED_TARGET",
                "message": "이 항목은 CLI 세션 이어받기를 지원하지 않습니다 (지원: agy · claude-code · codex).",
            }

        wd_str = (
            (work_dir_override or "").strip()
            or (str(cli_run.get("workDir") or "").strip() if cli_run else "")
            or (req.work_folder if req else "")
            or str(self.cfg.get("workDir") or "")
            or str(self.cfg.get("vault") or "")
        )
        work_dir = Path(wd_str) if wd_str else Path.home()

        started_dt: Optional[datetime] = None
        if req and req.started_at:
            for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
                try:
                    started_dt = datetime.strptime(req.started_at.strip(), fmt)
                    break
                except ValueError:
                    continue

        res = self.cli_manager.resume(
            req_path or req_name,
            req_name=req_name,
            cli_id=cli_id,
            work_dir=work_dir,
            session_id=(session_id_override or "").strip() or None,
            started_dt=started_dt,
            force_while_running=bool(force_while_running),
            stop_running_first=bool(stop_running_first),
        )
        if res.get("stoppedBeforeResume") and req_path:
            self._refresh_single_request_in_memory(req_path)
        res["state"] = self._build_state_payload(include_body=False)
        return res

    def copy_prompt(
        self,
        req_path: str,
        tool: str,
        work_dir: str,
        auto_alert: bool = True,
        auto_work_log: bool = True,
    ) -> Dict[str, Any]:
        req = self._req_by_path.get(req_path)
        if not req:
            return {"ok": False, "message": "복사할 요청을 먼저 선택하세요."}

        wd = Path((work_dir or "").strip() or str(self.cfg.get("workDir") or Path.home()))
        vault_dir = Path(str(self.cfg.get("vault", "")))
        queue_name = sanitize_queue_name(str(self.cfg.get("queueName", "laptop")))
        tool_norm = "claude" if tool == "claude" else "agy"

        prompt_text = build_clipboard_prompt(req, tool_norm, queue_name, wd, vault_dir)
        copied = copy_to_windows_clipboard(prompt_text)
        self._append_log(f"[복사 완료] {req.name} 프롬프트 복사 ({len(prompt_text)}자)")

        if req.status in {"대기", "처리중"} and not self.watcher.is_tracking(req.path):
            self.watcher.start_tracking(
                req=req,
                tool=tool_norm,
                work_dir=wd,
                mark_in_progress=(req.status == "대기"),
                auto_alert=bool(auto_alert),
                auto_work_log=bool(auto_work_log),
            )

        self._refresh_single_request_in_memory(req_path)
        return {
            "ok": copied,
            "copiedChars": len(prompt_text),
            "message": f"프롬프트 복사 완료 ({len(prompt_text)}자)" if copied else "클립보드 복사 실패",
            "state": self._build_state_payload(include_body=False),
        }

    def launch_app(
        self,
        tool: str,
        work_dir: str = "",
        req_path: str = "",
        auto_alert: bool = True,
        auto_work_log: bool = True,
    ) -> Dict[str, Any]:
        wd = Path((work_dir or "").strip() or str(self.cfg.get("workDir") or Path.home()))
        tool_norm = "claude" if tool == "claude" else "agy"
        ok, msg = launch_native_app(tool_norm, self.cfg, work_dir=wd)
        self._append_log(f"[앱 실행] {msg}")

        if ok and req_path:
            req = self._req_by_path.get(req_path)
            if req and req.status in {"대기", "처리중"} and not self.watcher.is_tracking(req.path):
                self.watcher.start_tracking(
                    req=req,
                    tool=tool_norm,
                    work_dir=wd,
                    mark_in_progress=(req.status == "대기"),
                    auto_alert=bool(auto_alert),
                    auto_work_log=bool(auto_work_log),
                )

        if req_path:
            self._refresh_single_request_in_memory(req_path)
        return {"ok": ok, "message": msg, "state": self._build_state_payload(include_body=False)}

    def untrack_task(self, req_path: str) -> Dict[str, Any]:
        req = self._req_by_path.get(req_path)
        target = req.path if req else Path(req_path)
        removed = self.watcher.untrack(target)
        return {
            "ok": removed,
            "message": "자동 완료 추적을 해제했습니다." if removed else "추적 중인 항목이 아닙니다.",
            "state": self._build_state_payload(include_body=False),
        }

    def manual_complete(
        self,
        req_path: str,
        tool: str,
        work_dir: str,
        final_status: str = "완료",
        result_note: str = "",
        auto_alert: bool = True,
        auto_work_log: bool = True,
    ) -> Dict[str, Any]:
        req = self._req_by_path.get(req_path)
        if not req:
            return {"ok": False, "message": "선택한 요청을 찾을 수 없습니다."}
        wd = Path((work_dir or "").strip() or str(self.cfg.get("workDir") or Path.home()))
        tool_norm = "claude" if tool == "claude" else "agy"
        status_norm = final_status if final_status in {"완료", "확인필요", "실패"} else "완료"
        entry = self.watcher.manual_complete(
            req=req,
            tool=tool_norm,
            work_dir=wd,
            final_status=status_norm,
            result_note=result_note,
            auto_alert=bool(auto_alert),
            auto_work_log=bool(auto_work_log),
        )
        self._refresh_single_request_in_memory(req_path)
        return {
            "ok": True,
            "message": f"수동 완료 보정 및 자동 업로드 완료 ({entry.status}, {entry.duration_min}분)",
            "entry": asdict(entry),
            "state": self._build_state_payload(include_body=False),
        }

    def open_path(self, path_str: str) -> Dict[str, Any]:
        if not path_str:
            return {"ok": False, "message": "경로가 비어 있습니다."}
        ok, msg = open_path_in_explorer(Path(path_str))
        self._append_log(f"[열기] {msg}")
        return {"ok": ok, "message": msg}

    def pick_folder(self, initial_dir: str = "") -> Dict[str, Any]:
        try:
            from .win_dialogs import pick_folder as _win_pick_folder

            hwnd = int(getattr(self._window, "hwnd", 0) or 0) if self._window else 0
            start_dir = initial_dir if (initial_dir and Path(initial_dir).is_dir()) else str(Path.home())
            chosen = _win_pick_folder(owner_hwnd=hwnd, title="폴더 선택", initial_dir=start_dir)
            if chosen:
                return {"ok": True, "path": chosen}
            return {"ok": False, "path": ""}
        except Exception as exc:
            return {"ok": False, "path": "", "message": str(exc)}

    def pick_file(self, initial_dir: str = "") -> Dict[str, Any]:
        try:
            from .win_dialogs import pick_file as _win_pick_file

            hwnd = int(getattr(self._window, "hwnd", 0) or 0) if self._window else 0
            start_dir = initial_dir if (initial_dir and Path(initial_dir).is_dir()) else str(Path.home())
            chosen = _win_pick_file(owner_hwnd=hwnd, title="실행 파일 선택", initial_dir=start_dir)
            if chosen:
                return {"ok": True, "path": chosen}
            return {"ok": False, "path": ""}
        except Exception as exc:
            return {"ok": False, "path": "", "message": str(exc)}

    def _record_last_start_mode(self, mode: str) -> None:
        norm = sanitize_last_start_mode(mode)
        if not norm:
            return
        with self._lock:
            if self.cfg.get("lastStartMode") == norm:
                return
            updated = dict(self.cfg)
            updated["lastStartMode"] = norm
            self.cfg = updated
        try:
            save_config(updated, self.config_path)
        except Exception:
            pass

    def validate_start_shortcut(self, raw_shortcut: str) -> Dict[str, Any]:
        return validate_shortcut(raw_shortcut)

    def save_settings(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        raw_q = str(payload.get("queueName", "")).strip().lower()
        if raw_q in DESKTOP_RESERVED_QUEUES:
            return {
                "ok": False,
                "message": "q1, q2, q3는 데스크탑 감시자 전용 큐입니다. 노트북 전용 이름(예: laptop, nb1)을 입력하세요.",
            }
        try:
            watch_interval = max(1.0, float(payload.get("watchIntervalSec", 4.0)))
            lookback_days = max(1, int(payload.get("lookbackDays", 14)))
        except (TypeError, ValueError):
            return {"ok": False, "message": "감지 주기와 조회 기간은 숫자로 입력하세요."}

        new_cfg = dict(self.cfg)
        if "guiStartShortcut" in payload or "cliStartShortcut" in payload:
            raw_gui = (
                str(payload.get("guiStartShortcut", "")).strip() or DEFAULT_GUI_START_SHORTCUT
                if "guiStartShortcut" in payload
                else str(new_cfg.get("guiStartShortcut", DEFAULT_GUI_START_SHORTCUT))
            )
            raw_cli = (
                str(payload.get("cliStartShortcut", "")).strip() or DEFAULT_CLI_START_SHORTCUT
                if "cliStartShortcut" in payload
                else str(new_cfg.get("cliStartShortcut", DEFAULT_CLI_START_SHORTCUT))
            )
            pair_check = validate_shortcut_pair(raw_gui, raw_cli)
            if not pair_check["ok"]:
                return {
                    "ok": False,
                    "errorCode": pair_check.get("code", "INVALID_SHORTCUT"),
                    "message": pair_check.get("message") or "유효하지 않은 단축키입니다.",
                }
            new_cfg["guiStartShortcut"] = pair_check["gui"]
            new_cfg["cliStartShortcut"] = pair_check["cli"]
        if "startShortcut" in payload:
            raw_sc = str(payload.get("startShortcut", "")).strip() or DEFAULT_START_SHORTCUT
            sc_check = validate_shortcut(raw_sc)
            if not sc_check["ok"]:
                return {
                    "ok": False,
                    "errorCode": sc_check.get("code", "INVALID_SHORTCUT"),
                    "message": sc_check.get("message") or "유효하지 않은 단축키입니다.",
                }
            new_cfg["startShortcut"] = sc_check["normalized"]
        if "shortcutStartMode" in payload:
            new_cfg["shortcutStartMode"] = sanitize_shortcut_start_mode(
                str(payload.get("shortcutStartMode", DEFAULT_SHORTCUT_START_MODE))
            )
        if "lastStartMode" in payload:
            new_cfg["lastStartMode"] = sanitize_last_start_mode(str(payload.get("lastStartMode", "")))

        for key in ("vault", "inbox", "workDir", "agyAppPath", "claudeAppPath"):
            if key in payload:
                new_cfg[key] = str(payload.get(key, "")).strip()
        for bool_key in ("autoCreateAlert", "autoAppendWorkLog", "openAppOnStart", "autoCheckUpdates", "onboardingDone"):
            if bool_key in payload:
                new_cfg[bool_key] = bool(payload.get(bool_key))
        new_cfg["queueName"] = sanitize_queue_name(raw_q)
        new_cfg["watchIntervalSec"] = watch_interval
        new_cfg["lookbackDays"] = lookback_days

        save_config(new_cfg, self.config_path)
        env_checked = self.check_environment(new_cfg)
        with self._lock:
            self.cfg = new_cfg
            self._env_check_cache = dict(env_checked)
            self._env_check_cfg_sig = self._env_cfg_signature(new_cfg)
        clear_inbox_cache()
        self.watcher.update_config(new_cfg)
        self._append_log(
            f"[설정 저장] 큐={new_cfg['queueName']} · 감지주기={watch_interval}초 · "
            f"단축키=GUI:{new_cfg.get('guiStartShortcut', DEFAULT_GUI_START_SHORTCUT)}+Enter / "
            f"CLI:{new_cfg.get('cliStartShortcut', DEFAULT_CLI_START_SHORTCUT)}+Enter"
        )
        return {"ok": True, "config": new_cfg, "message": "설정을 저장했습니다."}

    def clear_logs(self) -> Dict[str, Any]:
        self.logs.clear()
        return {"ok": True}

    def copy_text(self, text: str) -> Dict[str, Any]:
        ok = copy_to_windows_clipboard(str(text or ""))
        return {"ok": ok}

    # ---------- GitHub Releases 앱 내 업데이트 확인 ----------

    def get_update_status(self) -> Dict[str, Any]:
        with self._lock:
            info = dict(self._update_info)
            info["checking"] = self._update_checking
            info["manual"] = self._update_manual_last
            info["autoCheckUpdates"] = bool(self.cfg.get("autoCheckUpdates", True))
            info["currentVersion"] = APP_VERSION
            info["repoUrl"] = GITHUB_REPO_URL
            info["canAutoUpdate"] = bool(getattr(sys, "frozen", False))
            info["installing"] = self._update_installing
            info["installState"] = dict(self._update_install_state)
            info["lastUpdateResult"] = dict(self._last_update_result) if self._last_update_result else None
            return info

    def get_update_install_state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._update_install_state)

    def clear_last_update_result(self) -> Dict[str, Any]:
        with self._lock:
            self._last_update_result = None
        return {"ok": True}

    def start_auto_update(self) -> Dict[str, Any]:
        """GitHub 릴리스에서 새 버전을 내려받아 SHA-256 검증 후 config.json·data/ 보존 교체 및 자동 재시작을 시작한다."""
        with self._lock:
            if self._update_installing:
                return {
                    "ok": False,
                    "started": False,
                    "errorCode": "ALREADY_UPDATING",
                    "message": "이미 자동 업데이트가 진행 중입니다.",
                    "installState": dict(self._update_install_state),
                }
            info = dict(self._update_info)
            if not info.get("ok") or not info.get("hasUpdate") or not info.get("latestVersion"):
                return {
                    "ok": False,
                    "started": False,
                    "errorCode": "NO_UPDATE_AVAILABLE",
                    "message": "적용할 새 버전 정보가 없습니다. 먼저 업데이트 확인을 실행하세요.",
                    "installState": dict(self._update_install_state),
                }
            self._update_installing = True
            self._update_install_state = {
                "active": True,
                "stage": "preparing",
                "percent": 1,
                "message": f"v{info.get('latestVersion')} 업데이트를 시작합니다...",
                "fromVersion": APP_VERSION,
                "toVersion": str(info.get("latestVersion") or ""),
                "assetName": str(info.get("assetName") or ""),
                "downloadedBytes": 0,
                "totalBytes": int(info.get("assetSize") or 0),
                "sha256": "",
                "sha256Verified": False,
                "errorCode": "",
                "errorMessage": "",
                "recoveryGuide": "",
            }

        self._append_log(f"[자동 업데이트] v{APP_VERSION} → v{info.get('latestVersion')} 시작")

        def _on_progress(progress_payload: Dict[str, Any]) -> None:
            with self._lock:
                self._update_install_state = dict(progress_payload)
            self._notify_js("__onUpdateProgress")

        def _worker() -> None:
            result: Dict[str, Any] = {}
            try:
                result = prepare_and_apply_update(
                    info,
                    install_dir=self.app_dir,
                    current_version=APP_VERSION,
                    on_progress=_on_progress,
                )
            except Exception as exc:
                result = {
                    "ok": False,
                    "active": False,
                    "stage": "error",
                    "percent": 0,
                    "message": f"자동 업데이트 중 오류: {exc}",
                    "errorCode": "UNKNOWN_ERROR",
                    "errorMessage": str(exc),
                }
                with self._lock:
                    self._update_install_state = dict(result)
                self._notify_js("__onUpdateProgress")

            if result.get("ok"):
                self._append_log(
                    f"[자동 업데이트] SHA-256 검증 통과({str(result.get('sha256', ''))[:12]}...) · "
                    f"v{info.get('latestVersion')} 교체 후 재시작합니다."
                )
                with self._lock:
                    self._updating_restart = True
                # UI가 '재시작 중' 상태를 표시할 짧은 시간 확보 후 안전 종료
                time.sleep(0.4)
                try:
                    self.shutdown()
                except Exception:
                    pass
                win = self._window
                if win is not None:
                    try:
                        win.destroy()
                    except Exception:
                        pass
            else:
                with self._lock:
                    self._update_installing = False
                self._append_log(
                    f"[자동 업데이트 실패] {result.get('errorMessage') or result.get('message') or '알 수 없는 오류'}"
                )
                self._notify_js("__onUpdateProgress")

        t = threading.Thread(target=_worker, name="ltm-auto-update", daemon=True)
        t.start()
        return {
            "ok": True,
            "started": True,
            "message": f"v{info.get('latestVersion')} 자동 업데이트를 시작합니다.",
            "installState": self.get_update_install_state(),
        }

    def check_updates(self, manual: bool = False) -> Dict[str, Any]:
        """GitHub Releases 최신 버전을 확인한다(인증 토큰 미사용, 볼트 데이터 미전송)."""
        with self._lock:
            auto_enabled = bool(self.cfg.get("autoCheckUpdates", True))
            cached = self.cfg.get("updateCheckCache")

        if not manual:
            if not auto_enabled:
                return self.get_update_status()
            if is_cache_valid_for_today(cached, current_version=APP_VERSION):
                reused = build_cached_result(cached, current_version=APP_VERSION)
                with self._lock:
                    self._update_info = reused
                    self._update_manual_last = False
                return self.get_update_status()

        with self._lock:
            self._update_checking = True
            self._update_manual_last = bool(manual)

        try:
            result = fetch_latest_release(
                current_version=APP_VERSION,
                fetcher=self._update_fetcher,
            )
            with self._lock:
                self._update_info = dict(result)
                updated_cfg = dict(self.cfg)
                if result.get("ok"):
                    updated_cfg["updateCheckCache"] = sanitize_update_cache(result)
                else:
                    # 실패 시 같은 날 정상 캐시를 덮어쓰지 않도록 오류 시각/메시지만 보조 기록하거나
                    # 기존 정상 캐시가 없을 때만 저장한다.
                    prev_cache = updated_cfg.get("updateCheckCache")
                    if not is_cache_valid_for_today(prev_cache, current_version=APP_VERSION):
                        updated_cfg["updateCheckCache"] = sanitize_update_cache(result)
                self.cfg = updated_cfg
            try:
                save_config(updated_cfg, self.config_path)
            except Exception:
                pass

            if result.get("ok"):
                if result.get("hasUpdate"):
                    self._append_log(
                        f"[업데이트] 새 버전 {result.get('latestTag')} 발견 (현재 v{APP_VERSION})"
                    )
                elif manual:
                    self._append_log(f"[업데이트] 최신 버전입니다 (v{APP_VERSION})")
            else:
                if manual:
                    self._append_log(f"[업데이트 확인 실패] {result.get('errorMessage')}")
        finally:
            with self._lock:
                self._update_checking = False

        return self.get_update_status()

    def start_update_check_async(self, manual: bool = False) -> Dict[str, Any]:
        """UI를 막지 않도록 비동기 단발 스레드로 업데이트 확인을 시작한다."""
        with self._lock:
            if self._update_checking:
                return {
                    "started": False,
                    "reason": "already_running",
                    "updateStatus": self.get_update_status(),
                }
            auto_enabled = bool(self.cfg.get("autoCheckUpdates", True))
            cached = self.cfg.get("updateCheckCache")

        if not manual:
            if not auto_enabled:
                return {
                    "started": False,
                    "reason": "disabled",
                    "updateStatus": self.get_update_status(),
                }
            if is_cache_valid_for_today(cached, current_version=APP_VERSION):
                reused = build_cached_result(cached, current_version=APP_VERSION)
                with self._lock:
                    self._update_info = reused
                    self._update_manual_last = False
                return {
                    "started": False,
                    "reason": "cached",
                    "updateStatus": self.get_update_status(),
                }

        def _worker() -> None:
            try:
                self.check_updates(manual=manual)
            finally:
                self._notify_js("__onUpdateCheckComplete")

        t = threading.Thread(target=_worker, name="ltm-update-check", daemon=True)
        t.start()
        return {
            "started": True,
            "reason": "started",
            "updateStatus": self.get_update_status(),
        }

    def open_update_url(self, url: str = "") -> Dict[str, Any]:
        """새 버전 릴리스 페이지 또는 zip 다운로드 링크를 기본 브라우저로 연다."""
        target = str(url or "").strip() or GITHUB_RELEASES_URL
        if not is_safe_update_url(target):
            return {
                "ok": False,
                "message": "허용되지 않은 업데이트 주소입니다.",
            }
        try:
            opened = webbrowser.open(target)
            if opened:
                self._append_log(f"[업데이트] 브라우저에서 열기: {target}")
                return {"ok": True, "url": target, "message": "브라우저에서 다운로드 페이지를 열었습니다."}
            return {"ok": False, "url": target, "message": "기본 브라우저를 열지 못했습니다."}
        except Exception as exc:
            return {"ok": False, "url": target, "message": f"브라우저 열기 실패: {exc}"}
