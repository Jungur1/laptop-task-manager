# -*- coding: utf-8 -*-
"""노트북 작업 관리 앱 (하이브리드) 자동 검증 테스트 스위트."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.api import DashboardAPI  # noqa: E402
from core.cli_runner import (  # noqa: E402
    CREATE_NEW_CONSOLE,
    CREATE_NO_WINDOW,
    CliProcessManager,
    resolve_cli_target,
)
from core.config import default_config, load_config, sanitize_queue_name, save_config  # noqa: E402
from core.shortcuts import (  # noqa: E402
    DEFAULT_START_SHORTCUT,
    resolve_effective_start_mode,
    validate_shortcut,
)
from core.frontmatter import (  # noqa: E402
    append_result_line,
    create_alert_file,
    parse_frontmatter,
    read_utf8,
    set_frontmatter_value,
    write_utf8,
)
from core.history import load_history  # noqa: E402
from core.inbox import scan_inbox  # noqa: E402
from core.launcher import build_clipboard_prompt  # noqa: E402
from core.watcher import CompletionWatcher  # noqa: E402


def _bump_mtime(path: Path, delta_sec: float = 5.0) -> None:
    st = path.stat()
    os.utime(path, (st.st_atime + delta_sec, st.st_mtime + delta_sec))


class TestHybridLaptopTaskManager(unittest.TestCase):
    def test_queue_separation_blocks_desktop_queues(self) -> None:
        self.assertEqual(sanitize_queue_name("q1"), "laptop")
        self.assertEqual(sanitize_queue_name("q2"), "laptop")
        self.assertEqual(sanitize_queue_name("q3"), "laptop")
        self.assertEqual(sanitize_queue_name("1"), "laptop")
        self.assertEqual(sanitize_queue_name("laptop"), "laptop")
        self.assertEqual(sanitize_queue_name("nb1"), "nb1")

    def test_scan_inbox_filters_laptop_and_recommends_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "00 요청함"
            inbox.mkdir(parents=True)
            today = datetime.now().strftime("%Y%m%d")

            agy_req = inbox / f"{today}-1420-뮤이-laptop-agy테스트.md"
            write_utf8(
                agy_req,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: agy-laptop\n"
                "status: 대기\n"
                "created: 2026-12-15 14:20\n"
                "---\n\n"
                "## 요청\n"
                "- 할 일: Antigravity 네이티브 앱 작업 테스트\n",
            )

            claude_req = inbox / f"{today}-1421-뮤이-laptop-claude테스트.md"
            write_utf8(
                claude_req,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: claude-laptop\n"
                "status: 대기\n"
                "created: 2026-12-15 14:21\n"
                "---\n\n"
                "## 요청\n"
                "- 할 일: Claude 네이티브 앱 작업 테스트\n",
            )

            desktop_req = inbox / f"{today}-1422-뮤이-agy-데스크탑작업.md"
            write_utf8(
                desktop_req,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: agy\n"
                "status: 대기\n"
                "created: 2026-12-15 14:22\n"
                "---\n\n"
                "## 요청\n"
                "- 할 일: 데스크탑 감시자 전용 작업\n",
            )

            cfg = default_config()
            cfg["inbox"] = str(inbox)
            cfg["vault"] = tmp

            items, err = scan_inbox(cfg, filter_mode="laptop_pending")
            self.assertIsNone(err)
            self.assertEqual(len(items), 2)
            by_name = {i.name: i for i in items}
            self.assertEqual(by_name[agy_req.name].recommended_tool, "agy")
            self.assertEqual(by_name[claude_req.name].recommended_tool, "claude")

            # 클립보드 프롬프트 생성 검증
            prompt = build_clipboard_prompt(
                by_name[agy_req.name],
                tool="agy",
                queue_name="laptop",
                work_dir=Path(tmp),
                vault_dir=Path(tmp),
            )
            self.assertIn(str(agy_req), prompt)
            self.assertIn("Antigravity 네이티브 앱 작업 테스트", prompt)
            self.assertIn("status", prompt)

    def test_auto_detect_status_change_and_upload_all(self) -> None:
        """네이티브 앱이 status를 완료로 바꾸면 알림·시간기록·볼트 작업기록·이력이 자동 업로드된다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_log_dir = vault / "AI 작업 기록"
            work_dir = root / "work"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_log_dir.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            today = datetime.now().strftime("%Y%m%d")
            req_path = inbox / f"{today}-1425-뮤이-하이브리드테스트.md"
            write_utf8(
                req_path,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: agy-laptop\n"
                "status: 대기\n"
                "created: 2026-12-15 14:25\n"
                "처리:\n"
                "started_at:\n"
                "completed_at:\n"
                "duration_min:\n"
                "담당:\n"
                "---\n\n"
                "## 요청\n"
                "- 할 일: 네이티브 앱 완료 자동 감지 검증\n",
            )

            cfg = default_config()
            cfg["vault"] = str(vault)
            cfg["inbox"] = str(inbox)
            cfg["workDir"] = str(work_dir)

            items, _ = scan_inbox(cfg, filter_mode="laptop_pending")
            logs: list[str] = []
            watcher = CompletionWatcher(cfg=cfg, on_log=logs.append, history_path=hist_path)
            watcher.start_tracking(items[0], tool="agy", work_dir=work_dir)

            # 아직 완료 전이면 업로드 0건
            self.assertEqual(watcher.poll_once(), [])

            # 네이티브 앱(agy)이 작업 완료 후 요청 파일을 갱신한 상황 시뮬레이션
            t = read_utf8(req_path)
            t = set_frontmatter_value(t, "status", "완료")
            t = append_result_line(t, "- 2026-12-15 14:27 · 완료 · 네이티브 앱에서 정상 완료")
            write_utf8(req_path, t)
            _bump_mtime(req_path)

            completed = watcher.poll_once()
            self.assertEqual(len(completed), 1)
            entry = completed[0]
            self.assertEqual(entry.status, "완료")
            self.assertIn("status(완료)", entry.detect_source)

            # 중복 업로드 방지 검증 (재폴링 시 0건)
            self.assertEqual(watcher.poll_once(), [])
            self.assertEqual(len(watcher.active_tasks()), 0)

            # 요청 파일 시간 기록 검증
            fm_after, _ = parse_frontmatter(read_utf8(req_path))
            assert fm_after is not None
            self.assertEqual(fm_after["status"], "완료")
            self.assertEqual(fm_after["담당"], "agy-laptop")
            self.assertTrue(bool(fm_after["started_at"]))
            self.assertTrue(bool(fm_after["completed_at"]))
            self.assertTrue(bool(fm_after["처리"]))
            self.assertNotEqual(fm_after["duration_min"], "")

            # 알림 파일 자동 생성 검증
            self.assertTrue(Path(entry.alert_file).is_file())
            alert_txt = read_utf8(Path(entry.alert_file))
            self.assertIn("type: 알림", alert_txt)
            self.assertIn("to: 뮤이", alert_txt)
            self.assertIn(f"[[{req_path.stem}]]", alert_txt)
            self.assertIn("네이티브 앱에서 정상 완료", alert_txt)

            # 볼트 AI 작업 기록 반영 검증
            wl = work_log_dir / "agy 작업 기록.md"
            self.assertTrue(wl.is_file())
            self.assertIn(f"[[{req_path.stem}]]", read_utf8(wl))

            # 로컬 이력 검증
            hist = load_history(hist_path)
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0].request_name, req_path.name)

    def test_auto_detect_result_section_append_and_claude_worklog(self) -> None:
        """frontmatter status를 미처 못 바꿨더라도 ## 결과 완료 줄 추가를 감지해 status까지 보정한다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_log_dir = vault / "AI 작업 기록"
            work_dir = root / "work"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_log_dir.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            today = datetime.now().strftime("%Y%m%d")
            req_path = inbox / f"{today}-1426-뮤이-클로드자동감지.md"
            write_utf8(
                req_path,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: claude-laptop\n"
                "status: 대기\n"
                "created: 2026-12-15 14:26\n"
                "---\n\n"
                "## 요청\n"
                "- 할 일: Claude 네이티브 앱 결과 섹션 감지 테스트\n",
            )

            cfg = default_config()
            cfg["vault"] = str(vault)
            cfg["inbox"] = str(inbox)
            cfg["workDir"] = str(work_dir)

            items, _ = scan_inbox(cfg, filter_mode="laptop_pending")
            watcher = CompletionWatcher(cfg=cfg, history_path=hist_path)
            watcher.start_tracking(items[0], tool="claude", work_dir=work_dir)

            # status는 처리중 그대로 두고 ## 결과 줄만 추가
            t = read_utf8(req_path)
            t = append_result_line(t, "- 2026-12-15 14:28 · 완료 · Claude 앱에서 문서 정리 완료")
            write_utf8(req_path, t)
            _bump_mtime(req_path)

            completed = watcher.poll_once()
            self.assertEqual(len(completed), 1)
            self.assertEqual(completed[0].status, "완료")
            self.assertIn("## 결과", completed[0].detect_source)

            fm_after, _ = parse_frontmatter(read_utf8(req_path))
            assert fm_after is not None
            self.assertEqual(fm_after["status"], "완료")
            self.assertEqual(fm_after["담당"], "claude-laptop")

            # Claude 작업 기록.md 반영 확인
            wl = work_log_dir / "Claude 작업 기록.md"
            self.assertTrue(wl.is_file())
            self.assertIn(f"[[{req_path.stem}]]", read_utf8(wl))

    def test_existing_alert_prevents_duplicate_and_still_updates_time(self) -> None:
        """네이티브 AI가 이미 알림 파일을 만들었으면 중복 생성하지 않고 시간·볼트 기록만 보정한다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_log_dir = vault / "AI 작업 기록"
            work_dir = root / "work"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_log_dir.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            today = datetime.now().strftime("%Y%m%d")
            req_path = inbox / f"{today}-1427-뮤이-중복알림방지.md"
            write_utf8(
                req_path,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: laptop\n"
                "status: 대기\n"
                "created: 2026-12-15 14:27\n"
                "---\n\n"
                "## 요청\n"
                "- 할 일: 중복 알림 방지 검증\n",
            )

            cfg = default_config()
            cfg["vault"] = str(vault)
            cfg["inbox"] = str(inbox)
            cfg["workDir"] = str(work_dir)

            items, _ = scan_inbox(cfg, filter_mode="laptop_pending")
            watcher = CompletionWatcher(cfg=cfg, history_path=hist_path)
            watcher.start_tracking(items[0], tool="agy", work_dir=work_dir)

            # 네이티브 AI가 먼저 알림 파일을 생성한 상황
            pre_alert = create_alert_file(
                inbox_dir=inbox,
                req_stem=req_path.stem,
                tool="agy",
                queue_name="laptop",
                situation="완료",
                notify_mode="묶음",
                title_hint="직접알림",
                summary="네이티브 앱이 직접 생성한 알림",
                todo="결과 확인",
            )

            completed = watcher.poll_once()
            self.assertEqual(len(completed), 1)
            self.assertEqual(Path(completed[0].alert_file), pre_alert)

            # 알림 파일이 1개뿐인지 검증
            alerts = [p for p in inbox.glob("*-알림-*.md")]
            self.assertEqual(len(alerts), 1)

    def test_dashboard_api_queue_cards_and_settings_validation(self) -> None:
        """DashboardAPI가 큐 카드(agy·claude)를 생성하고 데스크탑 큐(q1~q3) 설정을 차단한다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            inbox.mkdir(parents=True)
            hist_path = root / "history.json"
            today = datetime.now().strftime("%Y%m%d")
            write_utf8(
                inbox / f"{today}-1435-뮤이-agy-laptop-카드테스트.md",
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: agy-laptop\n"
                "status: 대기\n"
                "created: 2026-12-15 14:35\n"
                "---\n\n"
                "## 요청\n"
                "- 할 일: 리퀴드 글래스 대시보드 카드 테스트\n",
            )

            api = DashboardAPI(history_path=hist_path, config_path=root / "config.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.watcher.update_config(api.cfg)

            state = api.get_state("laptop_pending")
            self.assertTrue(state["ok"])
            self.assertEqual(len(state["requests"]), 1)
            self.assertEqual(len(state["queueCards"]), 2)
            agy_card = next(c for c in state["queueCards"] if c["id"] == "agy")
            self.assertEqual(agy_card["pendingCount"], 1)
            self.assertEqual(state["watcherStatus"]["mode"], "idle")

            # q1~q3 데스크탑 큐 차단 검증
            bad = api.save_settings({"queueName": "q1"})
            self.assertFalse(bad["ok"])

    def test_async_refresh_lazy_detail_and_cache_invalidation(self) -> None:
        """비동기 스캔이 UI를 블로킹하지 않고, 목록 경량화·본문 지연 로딩·캐시 무효화가 정상 동작한다."""
        import time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            inbox.mkdir(parents=True)
            hist_path = root / "history.json"
            today = datetime.now().strftime("%Y%m%d")

            req_path = inbox / f"{today}-1440-뮤이-agy-laptop-비동기캐시테스트.md"
            write_utf8(
                req_path,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: agy-laptop\n"
                "status: 대기\n"
                "created: 2026-12-15 14:40\n"
                "---\n\n"
                "## 요청\n"
                "- 할 일: 비동기 스캔 및 지연 로딩 검증\n"
                "- 상세 본문: 캐시 전 원문\n",
            )
            # 알림 파일은 스캔 대상에서 파일 열기 전 즉시 제외되어야 함
            write_utf8(
                inbox / f"{today}-1441-agy-알림-무시대상.md",
                "---\ntype: 알림\nfrom: agy\nto: 뮤이\nstatus: 대기\n---\n",
            )

            api = DashboardAPI(history_path=hist_path, config_path=root / "config.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.watcher.update_config(api.cfg)

            t0 = time.perf_counter()
            ack = api.start_refresh_async("laptop_pending", force_reload=True)
            call_ms = (time.perf_counter() - t0) * 1000
            self.assertTrue(ack["started"])
            self.assertLess(call_ms, 50.0)

            deadline = time.perf_counter() + 5.0
            snap = api.get_cached_state()
            while (snap["scanning"] or snap["scanSeq"] == 0) and time.perf_counter() < deadline:
                time.sleep(0.01)
                snap = api.get_cached_state()

            self.assertTrue(snap["ok"])
            self.assertEqual(len(snap["requests"]), 1)
            # 목록 응답은 경량화되어 body가 비어 있어야 함
            self.assertEqual(snap["requests"][0]["body"], "")

            # 상세 조회 시 본문 반환
            detail = api.get_request_detail(str(req_path))
            self.assertTrue(detail["ok"])
            self.assertIn("캐시 전 원문", detail["request"]["body"])

            # 파일 수정 후 캐시 자동 무효화 확인
            t = read_utf8(req_path).replace("캐시 전 원문", "캐시 갱신 후 원문")
            write_utf8(req_path, t)
            _bump_mtime(req_path, delta_sec=10.0)
            res2 = api.get_state("laptop_pending", include_body=True)
            self.assertIn("캐시 갱신 후 원문", res2["requests"][0]["body"])

    def test_sensitive_note_exclusion_onboarding_and_error_state(self) -> None:
        """민감 노트(🔒·민감: true) 자동 차단, 온보딩 진단·완료, 경로 오류 상태를 검증한다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            inbox.mkdir(parents=True)
            hist_path = root / "history.json"
            today = datetime.now().strftime("%Y%m%d")

            # 일반 노트북 요청
            write_utf8(
                inbox / f"{today}-1450-뮤이-agy-laptop-일반요청.md",
                "---\ntype: 요청\nfrom: 뮤이\nto: agy-laptop\nstatus: 대기\ncreated: 2026-12-15 14:50\n---\n\n## 요청\n- 할 일: 일반 작업\n",
            )
            # 민감 파일명(🔒) 및 민감 frontmatter(민감: true) 요청 — 반드시 제외
            write_utf8(
                inbox / f"{today}-1451-🔒민감요청.md",
                "---\ntype: 요청\nfrom: 뮤이\nto: agy-laptop\nstatus: 대기\n---\n\n## 요청\n- 할 일: 민감\n",
            )
            write_utf8(
                inbox / f"{today}-1452-뮤이-agy-laptop-민감속성.md",
                "---\ntype: 요청\nfrom: 뮤이\nto: agy-laptop\nstatus: 대기\n민감: true\n---\n\n## 요청\n- 할 일: 민감\n",
            )

            api = DashboardAPI(history_path=hist_path, config_path=root / "config.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.cfg["workDir"] = str(root)
            api.cfg["onboardingDone"] = False
            api.watcher.update_config(api.cfg)

            state = api.get_state("laptop_pending")
            self.assertTrue(state["ok"])
            self.assertEqual(len(state["requests"]), 1)
            self.assertEqual(state["requests"][0]["summary"], "일반 작업")
            from core.version import APP_VERSION

            self.assertEqual(state["appVersion"], APP_VERSION)
            self.assertTrue(state["envCheck"]["inboxExists"])
            self.assertFalse(state["envCheck"]["onboardingDone"])

            # 온보딩 완료 시 q1 차단 및 정상 저장 검증
            bad_onb = api.complete_onboarding({"queueName": "q1"})
            self.assertFalse(bad_onb["ok"])

            # 잘못된 경로일 때 오류 상태 반환 검증
            api.cfg["inbox"] = str(root / "not_existing_inbox")
            err_state = api.get_state("laptop_pending")
            self.assertFalse(err_state["ok"])
            self.assertTrue(bool(err_state["error"]))
            self.assertFalse(err_state["envCheck"]["inboxExists"])

    def test_gui_smoke_startup_and_clean_exit(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(APP_DIR / "app.pyw"), "--smoke-test"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}")

    def test_no_pythonnet_or_clr_dependency(self) -> None:
        """순수 네이티브 Win32 WebView2 전환 후 pythonnet·clr·pywebview가 로드되지 않음을 검증한다."""
        code = (
            "import sys; "
            "from core import native_webview, win_dialogs, api; "
            "bad = [m for m in ('pythonnet', 'clr', 'clr_loader', 'webview') if m in sys.modules]; "
            "assert not bad, f'unexpected modules: {bad}'"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(APP_DIR),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}")

    def test_cli_target_resolution_by_to_field(self) -> None:
        """수신자(to:) 값에 따라 agy·claude-code·codex CLI를 정확히 선택하고 미지원 대상은 안내한다."""
        for raw, expected_id, expected_cmd in (
            ("agy", "agy", "agy"),
            ("agy-laptop", "agy", "agy"),
            ("claude-code", "claude-code", "claude"),
            ("claude-code-laptop", "claude-code", "claude"),
            ("codex", "codex", "codex"),
            ("codex-laptop", "codex", "codex"),
        ):
            t = resolve_cli_target(raw)
            self.assertTrue(t.supported, msg=raw)
            self.assertEqual(t.cli_id, expected_id)
            self.assertEqual(t.command, expected_cmd)

        for unsupported in ("claude", "claude-laptop", "laptop", "뮤이", ""):
            t = resolve_cli_target(unsupported)
            self.assertFalse(t.supported, msg=unsupported)
            self.assertIn("GUI로 시작", t.reason)

    def test_cli_prompt_delivery_duplicate_guard_stop_and_cleanup(self) -> None:
        """CLI 백그라운드 실행(창 숨김), UTF-8 임시 파일 전달, 실시간 로그 수집, 중복 방지 및 임시 파일 정리를 검증한다."""
        import io
        import threading
        import time

        class _FakeProc:
            def __init__(self, pid: int, gate: threading.Event, rc: int = 0, lines: list[bytes] | None = None) -> None:
                self.pid = pid
                self._gate = gate
                self._rc = rc
                self._done = False
                self._lines = list(lines or [])
                self.stdout = self._make_stream()

            def _make_stream(self) -> Any:
                gate = self._gate
                lines = self._lines

                class _Stream:
                    def __init__(self) -> None:
                        self._idx = 0

                    def readline(self) -> bytes:
                        if self._idx < len(lines):
                            out = lines[self._idx]
                            self._idx += 1
                            return out
                        gate.wait(timeout=3.0)
                        return b""

                    def close(self) -> None:
                        pass

                return _Stream()

            def wait(self, timeout: float | None = None) -> int:
                self._gate.wait(timeout=timeout)
                self._done = True
                return self._rc

            def poll(self) -> int | None:
                return self._rc if self._done else None

            def terminate(self) -> None:
                self._rc = 1
                self._gate.set()

            def kill(self) -> None:
                self._rc = 1
                self._gate.set()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_dir = root / "work"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            today = datetime.now().strftime("%Y%m%d")
            req_path = inbox / f"{today}-1550-뮤이-agy-laptop-CLI전달검증.md"
            tricky_text = (
                '한글 "큰따옴표" \'작은따옴표\' $변수 %PATH% & 파이프 | 긴 프롬프트 검증 '
                + " ".join(["가나다라"] * 40)
            )
            write_utf8(
                req_path,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: agy-laptop\n"
                "status: 대기\n"
                "created: 2026-12-15 15:50\n"
                "---\n\n"
                "## 요청\n"
                f"- 할 일: {tricky_text}\n",
            )

            spawned_calls: list[dict] = []
            gate = threading.Event()
            captured_prompt_content: list[str] = []
            captured_runner_content: list[str] = []
            captured_temp_dir: list[Path] = []
            emitted_logs: list[str] = []

            def _fake_which(name: str) -> str | None:
                if name in {"agy", "powershell.exe", "powershell"}:
                    return f"C:\\FakeBin\\{name}.exe"
                return None

            def _fake_spawn(cmd: list[str], **kwargs: Any) -> _FakeProc:
                spawned_calls.append({"cmd": list(cmd), **kwargs})
                # 임시 프롬프트 파일 및 래퍼 스크립트 검증
                pf_idx = cmd.index("-PromptFile") + 1
                pf = Path(cmd[pf_idx])
                rf_idx = cmd.index("-File") + 1
                rf = Path(cmd[rf_idx])
                captured_temp_dir.append(pf.parent)
                captured_prompt_content.append(pf.read_text(encoding="utf-8"))
                captured_runner_content.append(rf.read_text(encoding="utf-8-sig"))
                return _FakeProc(
                    pid=0,
                    gate=gate,
                    rc=0,
                    lines=[
                        "\x1b[32m[진행] 백그라운드 CLI 1단계 시작\x1b[0m\n".encode("utf-8"),
                        "한글 출력 정상 수집 완료\n".encode("utf-8"),
                    ],
                )

            mgr = CliProcessManager(
                on_log=emitted_logs.append,
                which_fn=_fake_which,
                spawn_fn=_fake_spawn,
            )
            api = DashboardAPI(history_path=hist_path, cli_manager=mgr, config_path=root / "config.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.cfg["workDir"] = str(work_dir)
            api.watcher.update_config(api.cfg)

            # 스캔만으로는 절대 CLI가 자동 실행되지 않아야 함
            api.get_state("laptop_pending")
            self.assertEqual(len(spawned_calls), 0)

            # CLI 백그라운드 시작 실행
            res = api.start_cli_task(str(req_path), str(work_dir))
            self.assertTrue(res["ok"], msg=res)
            self.assertEqual(len(spawned_calls), 1)
            call = spawned_calls[0]
            # 셸 문자열에 프롬프트를 이어 붙이지 않고 -PromptFile로 전달했는지 검증
            self.assertNotIn(tricky_text, " ".join(call["cmd"]))
            self.assertIn(tricky_text, captured_prompt_content[0])
            # 비대화형 백그라운드 실행 시 명령줄 인자 대신 stdin 파이프(-p / exec -) 전달 검증
            self.assertNotIn("$argPrompt", captured_runner_content[0])
            self.assertIn("$promptText | & $CliPath -p", captured_runner_content[0])
            self.assertIn("$promptText | & $CliPath exec -", captured_runner_content[0])
            # cmd 창 숨김 백그라운드 실행 검증: CREATE_NO_WINDOW 사용, CREATE_NEW_CONSOLE 미사용, 파이프 연결
            if sys.platform == "win32":
                self.assertEqual(call["creationflags"], CREATE_NO_WINDOW)
                self.assertNotEqual(call["creationflags"], CREATE_NEW_CONSOLE)
                self.assertIsNotNone(call.get("startupinfo"))
                self.assertEqual(call["startupinfo"].wShowWindow, 0)
            self.assertEqual(call["stdin"], subprocess.DEVNULL)
            self.assertEqual(call["stdout"], subprocess.PIPE)
            self.assertEqual(call["stderr"], subprocess.STDOUT)

            # 같은 요청 중복 실행 방지 검증
            dup = api.start_cli_task(str(req_path), str(work_dir))
            self.assertFalse(dup["ok"])
            self.assertEqual(dup["errorCode"], "ALREADY_RUNNING")
            self.assertEqual(len(spawned_calls), 1)

            # 프로세스 정상 종료 후 실시간 출력 수집(ANSI 제거)·종료 코드 기록·임시 파일 자동 정리 검증
            gate.set()
            deadline = time.perf_counter() + 3.0
            while mgr.is_running(req_path) and time.perf_counter() < deadline:
                time.sleep(0.02)

            info = mgr.get_run_info(req_path)
            assert info is not None
            self.assertEqual(info["state"], "exited")
            self.assertEqual(info["exitCode"], 0)
            self.assertEqual(info["outputCount"], 2)
            self.assertEqual(info["lastLine"], "한글 출력 정상 수집 완료")
            out_lines = mgr.get_run_output(req_path)
            self.assertEqual(out_lines[0], "[진행] 백그라운드 CLI 1단계 시작")
            self.assertEqual(out_lines[1], "한글 출력 정상 수집 완료")
            self.assertTrue(any("[CLI:agy] 한글 출력 정상 수집 완료" in ln for ln in emitted_logs))
            self.assertFalse(captured_temp_dir[0].exists())

            # get_logs 경량 API 응답 형식 확인
            log_payload = api.get_logs()
            self.assertIn("logs", log_payload)
            self.assertIn("cliStatus", log_payload)
            self.assertEqual(log_payload["cliStatus"]["runningCount"], 0)

    def test_cli_missing_and_invalid_workdir_errors(self) -> None:
        """CLI 미설치·미지원 수신자·잘못된 작업 폴더에서 조용히 실패하지 않고 안내 메시지를 반환한다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_dir = root / "work"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            today = datetime.now().strftime("%Y%m%d")
            codex_req = inbox / f"{today}-1551-뮤이-codex-laptop-미설치테스트.md"
            write_utf8(
                codex_req,
                "---\ntype: 요청\nfrom: 뮤이\nto: codex-laptop\nstatus: 대기\ncreated: 2026-12-15 15:51\n---\n\n## 요청\n- 할 일: codex 미설치 오류 검증\n",
            )
            claude_gui_req = inbox / f"{today}-1552-뮤이-claude-laptop-미지원테스트.md"
            write_utf8(
                claude_gui_req,
                "---\ntype: 요청\nfrom: 뮤이\nto: claude-laptop\nstatus: 대기\ncreated: 2026-12-15 15:52\n---\n\n## 요청\n- 할 일: claude 데스크탑 수신자 CLI 미지원 검증\n",
            )

            mgr = CliProcessManager(which_fn=lambda _name: None)
            api = DashboardAPI(history_path=hist_path, cli_manager=mgr, config_path=root / "config.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.cfg["workDir"] = str(work_dir)
            api.watcher.update_config(api.cfg)
            api.get_state("laptop_pending")

            # 1. 잘못된 작업 폴더 차단
            bad_wd = api.start_cli_task(str(codex_req), str(root / "does_not_exist"))
            self.assertFalse(bad_wd["ok"])
            self.assertEqual(bad_wd["errorCode"], "INVALID_WORKDIR")
            self.assertIn("작업 폴더", bad_wd["message"])

            # 2. CLI 미설치 오류 안내 + GUI 시작 안내
            missing = api.start_cli_task(str(codex_req), str(work_dir))
            self.assertFalse(missing["ok"])
            self.assertEqual(missing["errorCode"], "CLI_NOT_FOUND")
            self.assertIn("codex", missing["message"].lower())
            self.assertIn("GUI로 시작", missing["message"])

            # 3. 미지원 수신자 안내 + GUI 시작 안내
            unsup = api.start_cli_task(str(claude_gui_req), str(work_dir))
            self.assertFalse(unsup["ok"])
            self.assertEqual(unsup["errorCode"], "UNSUPPORTED_TARGET")
            self.assertIn("GUI로 시작", unsup["message"])

    def test_cli_stop_shutdown_and_nonzero_exit_code(self) -> None:
        """CLI 실행 중지, 앱 종료 시 자식 프로세스 일괄 정리, 비정상 종료 코드 표시를 검증한다."""
        import threading
        import time

        class _FakeProc:
            def __init__(self, pid: int, gate: threading.Event, rc: int = 0) -> None:
                self.pid = pid
                self._gate = gate
                self._rc = rc
                self._done = False
                self.terminated = False

            def wait(self, timeout: float | None = None) -> int:
                self._gate.wait(timeout=timeout)
                self._done = True
                return self._rc

            def poll(self) -> int | None:
                return self._rc if self._done else None

            def terminate(self) -> None:
                self.terminated = True
                self._rc = 1
                self._gate.set()

            def kill(self) -> None:
                self.terminated = True
                self._rc = 1
                self._gate.set()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_dir = root / "work"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            today = datetime.now().strftime("%Y%m%d")
            req1 = inbox / f"{today}-1555-뮤이-claude-code-laptop-중지테스트.md"
            req2 = inbox / f"{today}-1556-뮤이-agy-laptop-비정상종료테스트.md"
            write_utf8(
                req1,
                "---\ntype: 요청\nfrom: 뮤이\nto: claude-code-laptop\nstatus: 대기\ncreated: 2026-12-15 15:55\n---\n\n## 요청\n- 할 일: CLI 중지 및 앱 종료 정리 검증\n",
            )
            write_utf8(
                req2,
                "---\ntype: 요청\nfrom: 뮤이\nto: agy-laptop\nstatus: 대기\ncreated: 2026-12-15 15:56\n---\n\n## 요청\n- 할 일: CLI 비정상 종료 코드 표시 검증\n",
            )

            gates = [threading.Event(), threading.Event()]
            procs: list[_FakeProc] = []
            rcs = [0, 2]

            def _fake_which(name: str) -> str | None:
                return f"C:\\FakeBin\\{name}.exe"

            def _fake_spawn(_cmd: list[str], **_kwargs: Any) -> _FakeProc:
                idx = len(procs)
                p = _FakeProc(pid=0, gate=gates[idx], rc=rcs[idx])
                procs.append(p)
                return p

            mgr = CliProcessManager(which_fn=_fake_which, spawn_fn=_fake_spawn)
            api = DashboardAPI(history_path=hist_path, cli_manager=mgr, config_path=root / "config.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.cfg["workDir"] = str(work_dir)
            api.watcher.update_config(api.cfg)
            api.get_state("laptop_pending")

            r1 = api.start_cli_task(str(req1), str(work_dir))
            self.assertTrue(r1["ok"])
            self.assertEqual(mgr.running_count(), 1)

            # 중지 버튼 동작 검증
            stop_res = api.stop_cli_task(str(req1))
            self.assertTrue(stop_res["ok"])
            self.assertTrue(procs[0].terminated)
            self.assertEqual(mgr.running_count(), 0)

            # 비정상 종료 코드(2) 기록 및 로그인 안내 메시지 검증
            r2 = api.start_cli_task(str(req2), str(work_dir))
            self.assertTrue(r2["ok"])
            gates[1].set()
            deadline = time.perf_counter() + 3.0
            while mgr.is_running(req2) and time.perf_counter() < deadline:
                time.sleep(0.02)
            info2 = mgr.get_run_info(req2)
            assert info2 is not None
            self.assertEqual(info2["state"], "exited")
            self.assertEqual(info2["exitCode"], 2)
            self.assertIn("종료 코드 2", info2["errorMessage"])
            self.assertIn("agy login", info2["errorMessage"])

            # 앱 종료(shutdown) 시 실행 중인 자식 프로세스 일괄 정리 검증
            gates.append(threading.Event())
            rcs.append(0)
            r3 = api.start_cli_task(str(req1), str(work_dir))
            self.assertTrue(r3["ok"])
            self.assertEqual(mgr.running_count(), 1)
            killed = api.shutdown()
            self.assertEqual(killed, 1)
            self.assertTrue(procs[2].terminated)
            self.assertEqual(mgr.running_count(), 0)

    def test_cli_real_hidden_background_streaming_and_shutdown(self) -> None:
        """실제 숨김 PowerShell 프로세스로 백그라운드 출력 실시간 수집과 앱 종료 시 즉시 프로세스 트리 종료를 검증한다."""
        import shutil
        import time

        if sys.platform != "win32":
            return

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_dir = root / "work"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            # 1) 출력 스트리밍용 더미 CLI (.ps1)
            echo_cli = root / "fake_agy.ps1"
            echo_cli.write_text(
                'Write-Output "백그라운드 1단계 진행중"\n'
                'Write-Output "백그라운드 2단계 완료"\n'
                "exit 0\n",
                encoding="utf-8-sig",
            )
            # 2) 장기 실행 더미 CLI (.ps1) - 앱 종료 시 잔여 프로세스 없이 종료되는지 검증
            sleep_cli = root / "fake_claude.ps1"
            sleep_cli.write_text(
                'Write-Output "장기 백그라운드 작업 시작"\n'
                "Start-Sleep -Seconds 30\n",
                encoding="utf-8-sig",
            )

            today = datetime.now().strftime("%Y%m%d")
            req_echo = inbox / f"{today}-1628-뮤이-agy-laptop-실제백그라운드출력.md"
            req_sleep = inbox / f"{today}-1629-뮤이-claude-code-laptop-종료시강제정리.md"
            write_utf8(
                req_echo,
                "---\ntype: 요청\nfrom: 뮤이\nto: agy-laptop\nstatus: 대기\ncreated: 2026-12-15 16:28\n---\n\n## 요청\n- 할 일: 실제 백그라운드 출력 검증\n",
            )
            write_utf8(
                req_sleep,
                "---\ntype: 요청\nfrom: 뮤이\nto: claude-code-laptop\nstatus: 대기\ncreated: 2026-12-15 16:29\n---\n\n## 요청\n- 할 일: 앱 종료 시 백그라운드 프로세스 즉시 종료 검증\n",
            )

            real_ps = shutil.which("powershell.exe") or "powershell.exe"

            def _which(name: str) -> str | None:
                if name == "agy":
                    return str(echo_cli)
                if name == "claude":
                    return str(sleep_cli)
                if name in {"powershell.exe", "powershell"}:
                    return real_ps
                return None

            api = DashboardAPI(history_path=hist_path, config_path=root / "config.json")
            api.cli_manager = CliProcessManager(
                on_log=api._append_log,
                on_change=api._on_cli_state_change,
                on_output=api._on_cli_output,
                which_fn=_which,
            )
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.cfg["workDir"] = str(work_dir)
            api.watcher.update_config(api.cfg)
            api.get_state("laptop_pending")

            # 실제 숨김 프로세스 실행 및 출력 수집 검증
            r_echo = api.start_cli_task(str(req_echo), str(work_dir))
            self.assertTrue(r_echo["ok"], msg=r_echo)
            deadline = time.perf_counter() + 12.0
            while api.cli_manager.is_running(req_echo) and time.perf_counter() < deadline:
                time.sleep(0.05)

            info = api.cli_manager.get_run_info(req_echo)
            assert info is not None
            self.assertEqual(info["state"], "exited")
            self.assertEqual(info["exitCode"], 0)
            out_lines = api.cli_manager.get_run_output(req_echo)
            self.assertTrue(any("백그라운드 1단계 진행중" in ln for ln in out_lines), msg=out_lines)
            self.assertTrue(any("백그라운드 2단계 완료" in ln for ln in out_lines), msg=out_lines)
            logs_snap = api.get_logs()["logs"]
            self.assertTrue(any("[CLI:agy] 백그라운드 2단계 완료" in ln for ln in logs_snap), msg=logs_snap)

            # 장기 백그라운드 프로세스 시작 후 앱 종료(shutdown) 시 즉시 정리 확인
            r_sleep = api.start_cli_task(str(req_sleep), str(work_dir))
            self.assertTrue(r_sleep["ok"], msg=r_sleep)
            sleep_pid = int(r_sleep["cliRun"]["pid"])
            self.assertGreater(sleep_pid, 0)
            time.sleep(0.4)
            killed = api.shutdown()
            self.assertEqual(killed, 1)
            self.assertEqual(api.cli_manager.running_count(), 0)
            # OS 프로세스 테이블에서 실제로 사라졌는지 확인
            chk = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"(Get-Process -Id {sleep_pid} -ErrorAction SilentlyContinue | Measure-Object).Count",
                ],
                capture_output=True,
                text=True,
                creationflags=CREATE_NO_WINDOW,
            )
            self.assertEqual(chk.stdout.strip(), "0")

    def test_shortcut_settings_validation_persistence_and_last_mode(self) -> None:
        """작업 실행 단축키 충돌 거부·단일 문자 거부·설정 저장/복원·마지막 실행 방식 자동 기록을 검증한다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_dir = root / "work"
            cfg_path = root / "config.json"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            # 1. 충돌 및 단일 문자 거부 검증
            for conflict_key, expected_word in (
                ("F5", "새로고침"),
                ("Ctrl+K", "검색"),
                ("ArrowUp", "이동"),
                ("ArrowDown", "이동"),
                ("Escape", "Esc"),
            ):
                v = validate_shortcut(conflict_key)
                self.assertFalse(v["ok"], msg=conflict_key)
                self.assertEqual(v["code"], "CONFLICT")
                self.assertIn(expected_word, v["message"])

            for single_key in ("a", "1", "Enter", "Shift+A"):
                v = validate_shortcut(single_key)
                self.assertFalse(v["ok"], msg=single_key)
                self.assertEqual(v["code"], "MODIFIER_REQUIRED")

            for valid_key, expected_norm in (
                ("ctrl+enter", "Ctrl+Enter"),
                ("shift+ctrl+r", "Ctrl+Shift+R"),
                ("alt+enter", "Alt+Enter"),
                ("f6", "F6"),
            ):
                v = validate_shortcut(valid_key)
                self.assertTrue(v["ok"], msg=valid_key)
                self.assertEqual(v["normalized"], expected_norm)

            # 2. DashboardAPI 설정 저장 시 충돌 거부 및 정상 저장·복원 검증
            api = DashboardAPI(history_path=hist_path, config_path=cfg_path)
            self.assertEqual(api.cfg["startShortcut"], DEFAULT_START_SHORTCUT)
            self.assertEqual(api.cfg["shortcutStartMode"], "last")
            self.assertEqual(resolve_effective_start_mode("last", ""), "gui")

            bad_conflict = api.save_settings({"queueName": "laptop", "startShortcut": "F5"})
            self.assertFalse(bad_conflict["ok"])
            self.assertEqual(bad_conflict["errorCode"], "CONFLICT")

            bad_single = api.save_settings({"queueName": "laptop", "startShortcut": "a"})
            self.assertFalse(bad_single["ok"])
            self.assertEqual(bad_single["errorCode"], "MODIFIER_REQUIRED")

            saved = api.save_settings(
                {
                    "vault": str(vault),
                    "inbox": str(inbox),
                    "workDir": str(work_dir),
                    "queueName": "laptop",
                    "startShortcut": "alt+shift+enter",
                    "shortcutStartMode": "cli",
                }
            )
            self.assertTrue(saved["ok"], msg=saved)
            self.assertEqual(saved["config"]["startShortcut"], "Alt+Shift+Enter")
            self.assertEqual(saved["config"]["shortcutStartMode"], "cli")

            # 3. 앱 재시작 시뮬레이션: 새 DashboardAPI 인스턴스에서 저장값 그대로 복원
            reloaded = load_config(cfg_path)
            self.assertEqual(reloaded["startShortcut"], "Alt+Shift+Enter")
            self.assertEqual(reloaded["shortcutStartMode"], "cli")

            api2 = DashboardAPI(history_path=hist_path, config_path=cfg_path)
            self.assertEqual(api2.cfg["startShortcut"], "Alt+Shift+Enter")
            self.assertEqual(api2.cfg["shortcutStartMode"], "cli")

            # 4. lastStartMode 기록 및 복원 확인
            api2._record_last_start_mode("cli")
            self.assertEqual(resolve_effective_start_mode("last", api2.cfg["lastStartMode"]), "cli")
            reloaded2 = load_config(cfg_path)
            self.assertEqual(reloaded2["lastStartMode"], "cli")

    def test_frontend_shortcut_runtime_paths(self) -> None:
        """ui/shortcuts.js의 기본/커스텀 실행, 충돌 거부, 텍스트 입력 중 비활성, 실행 불가 상태 비활성을 검증한다."""
        js_test = r"""
const assert = require("assert");
const S = require("./ui/shortcuts.js");

// 1. 기본 조합(Ctrl+Enter) 매칭 및 실행 방식 결정(미사용 시 GUI -> CLI 사용 후 CLI)
const ctrlEnter = { key: "Enter", code: "Enter", ctrlKey: true, altKey: false, shiftKey: false, metaKey: false };
assert.strictEqual(S.matchesShortcut(ctrlEnter, "Ctrl+Enter"), true);
assert.strictEqual(S.resolveEffectiveStartMode("last", ""), "gui");
assert.strictEqual(S.resolveEffectiveStartMode("last", "cli"), "cli");
assert.strictEqual(S.resolveEffectiveStartMode("gui", "cli"), "gui");
assert.strictEqual(S.resolveEffectiveStartMode("cli", "gui"), "cli");

// 2. 바꾼 조합(Ctrl+Shift+R, Alt+Enter, F6) 실행 및 기존 Ctrl+Enter 미실행
const ctrlShiftR = { key: "r", code: "KeyR", ctrlKey: true, altKey: false, shiftKey: true, metaKey: false };
assert.strictEqual(S.matchesShortcut(ctrlShiftR, "Ctrl+Shift+R"), true);
assert.strictEqual(S.matchesShortcut(ctrlEnter, "Ctrl+Shift+R"), false);
const f6 = { key: "F6", code: "F6", ctrlKey: false, altKey: false, shiftKey: false, metaKey: false };
assert.strictEqual(S.matchesShortcut(f6, "F6"), true);

// 3. 기존 단축키 충돌 거부 & 단일 문자 키 거부
const cF5 = S.validateShortcut("F5");
assert.strictEqual(cF5.ok, false);
assert.strictEqual(cF5.code, "CONFLICT");
assert.ok(cF5.message.includes("새로고침"));

const cCtrlK = S.validateShortcut("Ctrl+K");
assert.strictEqual(cCtrlK.ok, false);
assert.strictEqual(cCtrlK.code, "CONFLICT");
assert.ok(cCtrlK.message.includes("검색"));

const cSingle = S.validateShortcut("a");
assert.strictEqual(cSingle.ok, false);
assert.strictEqual(cSingle.code, "MODIFIER_REQUIRED");

// 4. 텍스트 입력 포커스 중 비활성 판정 (검색창/메모/select/contentEditable은 차단, 체크박스/버튼은 허용)
assert.strictEqual(S.isTextInputElement({ tagName: "INPUT", type: "text" }), true);
assert.strictEqual(S.isTextInputElement({ tagName: "TEXTAREA" }), true);
assert.strictEqual(S.isTextInputElement({ tagName: "SELECT" }), true);
assert.strictEqual(S.isTextInputElement({ tagName: "DIV", isContentEditable: true }), true);
assert.strictEqual(S.isTextInputElement({ tagName: "INPUT", type: "checkbox" }), false);
assert.strictEqual(S.isTextInputElement({ tagName: "BUTTON" }), false);

// 5. 실행 불가 상태(미선택, 실행 중, 완료, 취소) 비활성 및 안내 메시지 확인
const sNone = S.getRequestStartState(null, "gui");
assert.strictEqual(sNone.canStart, false);
assert.ok(sNone.reason.includes("선택"));

const sDone = S.getRequestStartState({ status: "완료", isTracking: false, cliRun: null }, "gui");
assert.strictEqual(sDone.canStart, false);
assert.ok(sDone.reason.includes("완료"));

const sCancel = S.getRequestStartState({ status: "취소", isTracking: false, cliRun: null }, "cli");
assert.strictEqual(sCancel.canStart, false);
assert.ok(sCancel.reason.includes("취소"));

const sCliRun = S.getRequestStartState({ status: "처리중", isTracking: true, cliRun: { state: "running" } }, "cli");
assert.strictEqual(sCliRun.canStart, false);
assert.ok(sCliRun.reason.includes("실행 중"));

const sTrack = S.getRequestStartState({ status: "처리중", isTracking: true, cliRun: null }, "gui");
assert.strictEqual(sTrack.canStart, false);
assert.ok(sTrack.reason.includes("실행 중"));

const sOk = S.getRequestStartState({ status: "대기", isTracking: false, cliRun: null }, "gui");
assert.strictEqual(sOk.canStart, true);

console.log("JS_SHORTCUT_TESTS_OK");
"""
        proc = subprocess.run(
            ["node", "-e", js_test],
            cwd=str(APP_DIR),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("JS_SHORTCUT_TESTS_OK", proc.stdout)

    def test_updater_semver_and_release_payload_parsing(self) -> None:
        """의미 버전 비교, 최신 릴리스 해석, 사전 릴리스·초안 제외, 비표준 버전 오류 처리를 검증한다."""
        from core.updater import (
            compare_semver,
            is_safe_update_url,
            parse_release_payload,
            parse_semver,
        )

        # 1. 의미 버전 파싱 및 비교
        self.assertEqual(parse_semver("v2.3.0"), (2, 3, 0))
        self.assertEqual(parse_semver("2.10.1"), (2, 10, 1))
        self.assertIsNone(parse_semver("v2.4.0-beta.1"))
        self.assertIsNone(parse_semver("v2.3"))
        self.assertIsNone(parse_semver("latest"))
        self.assertEqual(compare_semver("2.3.0", "v2.4.0"), 1)
        self.assertEqual(compare_semver("2.3.0", "2.10.0"), 1)
        self.assertEqual(compare_semver("2.3.0", "v2.3.0"), 0)
        self.assertEqual(compare_semver("2.3.0", "2.2.9"), -1)
        self.assertIsNone(compare_semver("2.3.0", "invalid-tag"))

        # 2. 새 정식 릴리스 해석 및 zip 자산 우선 선택
        rel_newer = {
            "tag_name": "v2.4.0",
            "name": "Laptop Task Manager v2.4.0",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-20T05:30:00Z",
            "body": "### 변경 사항\n- 성능 개선",
            "html_url": "https://github.com/Jungur1/laptop-task-manager/releases/tag/v2.4.0",
            "assets": [
                {
                    "name": "checksums.txt",
                    "browser_download_url": "https://github.com/Jungur1/laptop-task-manager/releases/download/v2.4.0/checksums.txt",
                },
                {
                    "name": "laptop-task-manager-v2.4.0.zip",
                    "browser_download_url": "https://github.com/Jungur1/laptop-task-manager/releases/download/v2.4.0/laptop-task-manager-v2.4.0.zip",
                },
            ],
        }
        parsed = parse_release_payload(rel_newer, current_version="2.3.0")
        self.assertTrue(parsed["ok"])
        self.assertTrue(parsed["hasUpdate"])
        self.assertEqual(parsed["status"], "update_available")
        self.assertEqual(parsed["latestVersion"], "2.4.0")
        self.assertEqual(parsed["publishedAt"], "2026-12-20")
        self.assertEqual(parsed["assetName"], "laptop-task-manager-v2.4.0.zip")
        self.assertTrue(parsed["downloadUrl"].endswith("laptop-task-manager-v2.4.0.zip"))

        # 3. 동일 버전은 최신 버전으로 판정
        rel_same = dict(rel_newer, tag_name="v2.3.0", name="Laptop Task Manager v2.3.0")
        same = parse_release_payload(rel_same, current_version="2.3.0")
        self.assertTrue(same["ok"])
        self.assertFalse(same["hasUpdate"])
        self.assertEqual(same["status"], "up_to_date")

        # 4. 사전 릴리스(prerelease) 및 초안(draft) 제외
        pre = parse_release_payload(dict(rel_newer, prerelease=True), current_version="2.3.0")
        self.assertFalse(pre["ok"])
        self.assertFalse(pre["hasUpdate"])
        self.assertEqual(pre["errorCode"], "PRERELEASE_OR_DRAFT")

        draft = parse_release_payload(dict(rel_newer, draft=True), current_version="2.3.0")
        self.assertFalse(draft["ok"])
        self.assertFalse(draft["hasUpdate"])
        self.assertEqual(draft["errorCode"], "PRERELEASE_OR_DRAFT")

        # 리스트 응답에서도 prerelease/draft 건너뛰고 정식 릴리스만 선택
        from_list = parse_release_payload(
            [dict(rel_newer, tag_name="v2.5.0", prerelease=True), rel_newer],
            current_version="2.3.0",
        )
        self.assertTrue(from_list["ok"])
        self.assertEqual(from_list["latestVersion"], "2.4.0")

        # 5. 예상과 다른 버전 문자열은 새 버전으로 오인하지 않고 오류 처리
        bad_ver = parse_release_payload(dict(rel_newer, tag_name="nightly-20261220"), current_version="2.3.0")
        self.assertFalse(bad_ver["ok"])
        self.assertFalse(bad_ver["hasUpdate"])
        self.assertEqual(bad_ver["errorCode"], "INVALID_VERSION")

        # 6. 다운로드 URL 안전성 검증
        self.assertTrue(is_safe_update_url("https://github.com/Jungur1/laptop-task-manager/releases"))
        self.assertFalse(is_safe_update_url("http://github.com/Jungur1/laptop-task-manager"))
        self.assertFalse(is_safe_update_url("https://example.com/fake.zip"))

    def test_updater_cache_manual_override_toggle_and_network_failure_isolation(self) -> None:
        """마지막 확인 캐시(당일 재사용), 수동 강제 확인, 자동 확인 끄기, 네트워크 실패 시 본 기능 무영향을 검증한다."""
        import json
        import urllib.error
        from core.version import APP_VERSION

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            inbox.mkdir(parents=True)
            cfg_path = root / "config.json"

            # 샘플 요청 1건 생성 (네트워크 실패해도 요청함 본 기능이 정상 동작해야 함)
            sample_req = inbox / "20261215-1600-뮤이-laptop-테스트요청.md"
            sample_req.write_text(
                "---\ntype: 요청\nfrom: 뮤이\nto: laptop\nstatus: 대기\ncreated: 2026-12-15 16:00\n---\n\n## 요청\n- 할 일: 업데이트 실패 격리 테스트\n",
                encoding="utf-8",
            )

            call_count = {"n": 0}
            mode = {"kind": "fail"}

            def fake_fetcher(_url: str, _timeout: float):
                call_count["n"] += 1
                if mode["kind"] == "fail":
                    raise urllib.error.URLError("offline")
                payload = {
                    "tag_name": f"v{APP_VERSION}",
                    "name": f"Laptop Task Manager v{APP_VERSION}",
                    "draft": False,
                    "prerelease": False,
                    "published_at": "2026-12-15T07:00:00Z",
                    "body": "릴리스 노트",
                    "html_url": f"https://github.com/Jungur1/laptop-task-manager/releases/tag/v{APP_VERSION}",
                    "assets": [],
                }
                return (200, json.dumps(payload), {})

            api = DashboardAPI(
                history_path=root / "history.json",
                config_path=cfg_path,
                update_fetcher=fake_fetcher,
            )
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            save_config(api.cfg, cfg_path)

            # 1. 네트워크 실패 시에도 에러 반환만 하고 요청함 목록 조회(본 기능)는 정상 작동
            err_res = api.check_updates(manual=False)
            self.assertFalse(err_res["ok"])
            self.assertEqual(err_res["errorCode"], "NETWORK_ERROR")
            self.assertEqual(call_count["n"], 1)

            state = api.get_state("laptop_pending")
            self.assertTrue(state["ok"])
            self.assertEqual(len(state["requests"]), 1)

            # 2. 정상 응답 후 config.json에 캐시 저장 -> 같은 날 재확인(자동) 시 네트워크 재호출 0회
            mode["kind"] = "ok"
            ok_res = api.check_updates(manual=False)
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["status"], "up_to_date")
            self.assertEqual(call_count["n"], 2)

            # 새 앱 인스턴스로 재시작 시뮬레이션
            api_restarted = DashboardAPI(
                history_path=root / "history.json",
                config_path=cfg_path,
                update_fetcher=fake_fetcher,
            )
            cached_res = api_restarted.check_updates(manual=False)
            self.assertTrue(cached_res["ok"])
            self.assertTrue(cached_res["fromCache"])
            self.assertEqual(call_count["n"], 2)  # 캐시 재사용으로 API 미호출

            # 3. 수동 확인 버튼은 같은 날 캐시가 있어도 항상 새로 조회
            manual_res = api_restarted.check_updates(manual=True)
            self.assertTrue(manual_res["ok"])
            self.assertFalse(manual_res["fromCache"])
            self.assertEqual(call_count["n"], 3)

            # 4. 설정에서 시작 시 자동 확인을 끄면 자동 확인은 호출되지 않고 수동 확인만 동작
            save_res = api_restarted.save_settings(
                {
                    "vault": str(vault),
                    "inbox": str(inbox),
                    "workDir": str(root),
                    "queueName": "laptop",
                    "watchIntervalSec": 4.0,
                    "lookbackDays": 14,
                    "autoCheckUpdates": False,
                }
            )
            self.assertTrue(save_res["ok"])
            self.assertFalse(api_restarted.cfg["autoCheckUpdates"])
            # 캐시를 비워도 autoCheckUpdates=False이면 자동 확인 미호출
            api_restarted.cfg["updateCheckCache"] = {}
            api_restarted.check_updates(manual=False)
            self.assertEqual(call_count["n"], 3)
            # 수동 확인은 여전히 동작
            api_restarted.check_updates(manual=True)
            self.assertEqual(call_count["n"], 4)

    def test_cli_session_resolution_and_resume_commands(self) -> None:
        """agy·claude-code·codex 세션 ID 탐색, 이어받기 명령 생성, EncodedCommand 터미널 실행을 검증한다."""
        import base64
        import json

        from core.cli_runner import (
            _encode_claude_project_dir,
            build_resume_command,
            launch_resume_terminal,
            resolve_cli_session_id,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work_dir = root / "proj"
            work_dir.mkdir(parents=True)
            now = datetime.now()
            iso_now = now.isoformat(timespec="seconds")

            # 1. agy 세션 파일 생성 및 탐색
            agy_brain = root / "agy_brain"
            agy_uuid = "11111111-2222-3333-4444-555555555555"
            agy_log = agy_brain / agy_uuid / ".system_generated" / "logs" / "transcript.jsonl"
            agy_log.parent.mkdir(parents=True)
            req_name = "20261215-1627-뮤이-agy-laptop-세션테스트.md"
            agy_log.write_text(
                json.dumps({"created_at": iso_now, "content": f"요청 파일: G:\\vault\\00 요청함\\{req_name}"}, ensure_ascii=False)
                + "\n",
                encoding="utf-8",
            )
            found_agy, _ = resolve_cli_session_id(
                "agy", req_name, work_dir=work_dir, started_dt=now, agy_brain_dir=agy_brain
            )
            self.assertEqual(found_agy, agy_uuid)

            # 2. claude-code 세션 파일 생성 및 탐색
            claude_projects = root / "claude_projects"
            claude_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            claude_proj_dir = claude_projects / _encode_claude_project_dir(work_dir)
            claude_proj_dir.mkdir(parents=True)
            (claude_proj_dir / f"{claude_uuid}.jsonl").write_text(
                json.dumps({"timestamp": iso_now, "message": f"처리 대상: {req_name}"}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            found_claude, matched_wd = resolve_cli_session_id(
                "claude-code", req_name, work_dir=work_dir, started_dt=now, claude_projects_dir=claude_projects
            )
            self.assertEqual(found_claude, claude_uuid)
            self.assertEqual(matched_wd, work_dir)

            # 3. codex 세션 파일 생성 및 탐색
            codex_dir = root / "codex_sessions" / "2026" / "12" / "15"
            codex_dir.mkdir(parents=True)
            codex_uuid = "99999999-8888-7777-6666-555555555555"
            (codex_dir / f"rollout-{codex_uuid}.jsonl").write_text(
                json.dumps({"id": codex_uuid, "timestamp": iso_now, "prompt": req_name}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            found_codex, _ = resolve_cli_session_id(
                "codex", req_name, work_dir=work_dir, started_dt=now, codex_sessions_dir=root / "codex_sessions"
            )
            self.assertEqual(found_codex, codex_uuid)

            # 4. build_resume_command & launch_resume_terminal 검증 (wt.exe 및 fallback)
            def _fake_which(name: str) -> str | None:
                mapping = {
                    "agy": r"C:\FakeBin\agy.exe",
                    "claude": r"C:\FakeBin\claude.exe",
                    "codex": r"C:\FakeBin\codex.exe",
                    "wt.exe": r"C:\FakeBin\wt.exe",
                    "powershell.exe": r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
                }
                return mapping.get(name)

            cmd_agy, ps_agy, _ = build_resume_command(
                "agy", "Antigravity CLI (agy)", req_name, work_dir, agy_uuid, is_running=True, which_fn=_fake_which
            )
            self.assertEqual(cmd_agy, f"agy --resume {agy_uuid}")
            self.assertIn("동시 입력 시 작업이 꼬일 수 있습니다", ps_agy)
            self.assertIn(f"--resume '{agy_uuid}'", ps_agy)

            cmd_agy_fb, ps_agy_fb, _ = build_resume_command(
                "agy", "Antigravity CLI (agy)", req_name, work_dir, None, which_fn=_fake_which
            )
            self.assertIn("conversations list", cmd_agy_fb)
            self.assertIn("conversations list", ps_agy_fb)

            cmd_claude, ps_claude, _ = build_resume_command(
                "claude-code", "Claude Code CLI (claude)", req_name, work_dir, claude_uuid, which_fn=_fake_which
            )
            self.assertEqual(cmd_claude, f"claude --resume {claude_uuid}")
            self.assertIn(f"--resume '{claude_uuid}'", ps_claude)

            cmd_codex, ps_codex, _ = build_resume_command(
                "codex", "Codex CLI (codex)", req_name, work_dir, codex_uuid, which_fn=_fake_which
            )
            self.assertEqual(cmd_codex, f"codex resume {codex_uuid}")
            self.assertIn(f"resume '{codex_uuid}'", ps_codex)

            launched: list[tuple[list[str], dict[str, Any]]] = []

            def _capture_launch(cmd: list[str], **kwargs: Any) -> Any:
                launched.append((cmd, kwargs))
                return object()

            ok, disp = launch_resume_terminal(
                "agy",
                "Antigravity CLI (agy)",
                req_name,
                work_dir,
                agy_uuid,
                which_fn=_fake_which,
                spawn_fn=_capture_launch,
            )
            self.assertTrue(ok)
            self.assertEqual(disp, f"agy --resume {agy_uuid}")
            self.assertEqual(len(launched), 1)
            self.assertIn("-EncodedCommand", launched[0][0])
            enc_idx = launched[0][0].index("-EncodedCommand") + 1
            decoded = base64.b64decode(launched[0][0][enc_idx]).decode("utf-16-le")
            self.assertIn(agy_uuid, decoded)

    def test_cli_resume_conflict_guard_stop_and_history_persistence(self) -> None:
        """실행 중 CLI 동시 이어받기 충돌 차단·중지 후 이어받기·강제 이어받기·이력 session_id 저장을 검증한다."""
        import base64
        import json
        import threading
        import time

        class _FakeProc:
            def __init__(self, gate: threading.Event) -> None:
                self.pid = 0
                self._gate = gate
                self.terminated = False
                self.stdout = None

            def poll(self) -> int | None:
                return 0 if self._gate.is_set() else None

            def wait(self, timeout: float | None = None) -> int:
                self._gate.wait(timeout=timeout)
                return 0

            def terminate(self) -> None:
                self.terminated = True
                self._gate.set()

            def kill(self) -> None:
                self.terminated = True
                self._gate.set()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            work_dir = root / "work"
            agy_brain = root / "agy_brain"
            hist_path = root / "history.json"
            inbox.mkdir(parents=True)
            work_dir.mkdir(parents=True)

            today = datetime.now().strftime("%Y%m%d")
            req_file = inbox / f"{today}-1630-뮤이-agy-laptop-세션이어받기검증.md"
            write_utf8(
                req_file,
                "---\ntype: 요청\nfrom: 뮤이\nto: agy-laptop\nstatus: 대기\ncreated: 2026-12-15 16:30\n---\n\n## 요청\n- 할 일: 세션 이어받기 충돌 방지 검증\n",
            )

            # agy 세션 transcript 준비
            sid = "12345678-1234-5678-9abc-def012345678"
            tlog = agy_brain / sid / ".system_generated" / "logs" / "transcript.jsonl"
            tlog.parent.mkdir(parents=True)
            tlog.write_text(
                json.dumps(
                    {"created_at": datetime.now().isoformat(timespec="seconds"), "content": f"요청: {req_file.name}"},
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )

            gate = threading.Event()
            fake_proc = _FakeProc(gate)
            resumed_calls: list[list[str]] = []

            def _fake_which(name: str) -> str | None:
                if name in {"agy", "powershell.exe", "powershell", "wt.exe"}:
                    return f"C:\\FakeBin\\{name}"
                return None

            mgr = CliProcessManager(
                which_fn=_fake_which,
                spawn_fn=lambda _cmd, **_kw: fake_proc,
                resume_spawn_fn=lambda cmd, **_kw: resumed_calls.append(cmd) or object(),
                agy_brain_dir=agy_brain,
            )
            api = DashboardAPI(history_path=hist_path, cli_manager=mgr, config_path=root / "config.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.cfg["workDir"] = str(work_dir)
            api.watcher.update_config(api.cfg)
            api.get_state("laptop_pending")

            # 1. 백그라운드 CLI 시작
            st = api.start_cli_task(str(req_file), str(work_dir))
            self.assertTrue(st["ok"], msg=st)
            self.assertEqual(mgr.running_count(), 1)

            # 2. 실행 중 기본 이어받기 호출 시 충돌 방지로 차단되어야 함
            c_res = api.resume_cli_session(str(req_file))
            self.assertFalse(c_res["ok"])
            self.assertEqual(c_res["errorCode"], "RUNNING_CONFLICT")
            self.assertTrue(c_res["isRunning"])
            self.assertEqual(c_res["sessionId"], sid)
            self.assertEqual(len(resumed_calls), 0)

            # 3. 강제 이어받기(force_while_running=True) 시 경고 포함 터미널 실행
            f_res = api.resume_cli_session(str(req_file), force_while_running=True)
            self.assertTrue(f_res["ok"], msg=f_res)
            self.assertEqual(len(resumed_calls), 1)
            enc = resumed_calls[0][resumed_calls[0].index("-EncodedCommand") + 1]
            decoded_warn = base64.b64decode(enc).decode("utf-16-le")
            self.assertIn("동시 입력 시 작업이 꼬일 수 있습니다", decoded_warn)

            # 4. 중지 후 이어받기(stop_running_first=True) 시 백그라운드 프로세스 먼저 종료 후 터미널 실행
            s_res = api.resume_cli_session(str(req_file), stop_running_first=True)
            self.assertTrue(s_res["ok"], msg=s_res)
            self.assertTrue(s_res["stoppedBeforeResume"])
            self.assertTrue(fake_proc.terminated)
            self.assertEqual(mgr.running_count(), 0)
            self.assertEqual(len(resumed_calls), 2)

            # 5. 완료 시 HistoryEntry.session_id 영구 저장 및 이력 기반 이어받기 검증
            write_utf8(
                req_file,
                read_utf8(req_file).replace("status: 처리중", "status: 완료")
                + "\n## 결과\n- 2026-12-15 16:35 · 완료 · 세션 이어받기 테스트 완료\n",
            )
            time.sleep(0.05)
            poll = api.poll_watcher()
            self.assertEqual(poll["completedCount"], 1)
            hist = load_history(hist_path)
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0].session_id, sid)

            h_res = api.resume_cli_session(
                hist[0].request_path,
                cli_id_override=hist[0].tool,
                work_dir_override=hist[0].work_dir,
                session_id_override=hist[0].session_id,
                req_name_override=hist[0].request_name,
            )
            self.assertTrue(h_res["ok"], msg=h_res)
            self.assertEqual(h_res["displayCmd"], f"agy --resume {sid}")
            self.assertEqual(len(resumed_calls), 3)

    def test_v260_security_stdin_blocks_quote_option_injection_poc(self) -> None:
        """v2.6.0 보안 1순위: 실제 PowerShell 5.1 환경에서 큰따옴표 옵션 주입 PoC가 재현 불가임을 검증."""
        import core.cli_runner as cr

        poc_payload = 'please review" --dangerously-skip-permissions --x "ok\n한글 본문 "인용문" 유지 확인'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prompt_file = root / "prompt.md"
            runner_file = root / "run_cli.ps1"
            mock_cli = root / "mock_cli.cmd"
            dump_py = root / "dump_args.py"
            out_json = root / "captured.json"

            prompt_file.write_text(poc_payload, encoding="utf-8", newline="\n")
            runner_file.write_text(cr._RUNNER_PS1_TEMPLATE, encoding="utf-8-sig", newline="\r\n")
            dump_py.write_text(
                "import json, sys\n"
                "from pathlib import Path\n"
                "sys.stdin.reconfigure(encoding='utf-8')\n"
                f"Path({str(out_json)!r}).write_text("
                "json.dumps({'argv': sys.argv[1:], 'stdin': sys.stdin.read()}, ensure_ascii=False), encoding='utf-8')\n",
                encoding="utf-8",
            )
            mock_cli.write_text(f'@"{sys.executable}" "{dump_py}" %*\r\n', encoding="ascii")

            import json
            import shutil

            ps_exe = shutil.which("powershell.exe") or "powershell.exe"
            for cli_kind, expected_argv in [
                ("claude-code", ["-p"]),
                ("agy", ["-p"]),
                ("codex", ["exec", "-"]),
            ]:
                if out_json.exists():
                    out_json.unlink()
                proc = subprocess.run(
                    [
                        ps_exe,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(runner_file),
                        "-CliPath",
                        str(mock_cli),
                        "-PromptFile",
                        str(prompt_file),
                        "-CliKind",
                        cli_kind,
                        "-WorkDir",
                        str(root),
                        "-VaultDir",
                        "",
                        "-WindowTitle",
                        "PoC Test",
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                    creationflags=cr.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
                self.assertEqual(proc.returncode, 0, msg=f"{cli_kind}: {proc.stdout}\n{proc.stderr}")
                captured = json.loads(out_json.read_text(encoding="utf-8"))
                self.assertEqual(captured["argv"], expected_argv, msg=f"{cli_kind} argv={captured['argv']}")
                self.assertNotIn("--dangerously-skip-permissions", captured["argv"])
                self.assertNotIn("--x", captured["argv"])
                self.assertIn(poc_payload, captured["stdin"])

    def test_v260_security_in_progress_overwrite_guard_and_uuid_validation(self) -> None:
        """v2.6.0 보안 중간: 처리중·다른 담당 덮어쓰기 방지 및 세션 ID UUID 검증."""
        from core.cli_runner import CliProcessManager, build_resume_command, is_valid_session_uuid

        # 1. UUID 검증
        valid_uuid = "12345678-1234-5678-1234-567812345678"
        self.assertTrue(is_valid_session_uuid(valid_uuid))
        self.assertFalse(is_valid_session_uuid('abc" --dangerously-skip-permissions'))
        self.assertFalse(is_valid_session_uuid("../etc/passwd"))
        self.assertFalse(is_valid_session_uuid(""))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            inbox.mkdir(parents=True)
            work_dir = root / "work"
            work_dir.mkdir()
            req_file = inbox / "20261215-1740-뮤이-agy-충돌테스트.md"
            write_utf8(
                req_file,
                "---\n"
                "type: 요청\n"
                "from: 뮤이\n"
                "to: agy\n"
                "status: 처리중\n"
                "담당: claude-code-q1\n"
                "started_at: 2026-12-15 17:30\n"
                "created: 2026-12-15 17:30\n"
                "---\n\n"
                "## 요청\n- 할 일: 데스크탑 q1이 이미 처리중인 작업\n",
            )

            spawned = []
            mgr = CliProcessManager(
                which_fn=lambda cmd: "C:\\tools\\agy.exe" if cmd in {"agy", "agy.exe", "powershell.exe", "powershell"} else None,
                spawn_fn=lambda cmd, **kw: spawned.append(cmd),
                resume_spawn_fn=lambda cmd, **kw: None,
            )
            # 2. 비정상 세션 ID 거부
            bad_res = mgr.resume(
                req_file,
                req_name=req_file.name,
                cli_id="agy",
                work_dir=work_dir,
                session_id='bad" --dangerously-skip-permissions',
            )
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["errorCode"], "INVALID_SESSION_ID")

            # build_resume_command도 비정상 UUID를 명령줄에 삽입하지 않음
            disp, script, _ = build_resume_command(
                cli_id="agy",
                cli_label="Antigravity CLI (agy)",
                req_name=req_file.name,
                work_dir=work_dir,
                session_id='bad" --dangerously-skip-permissions',
                which_fn=lambda cmd: "C:\\tools\\agy.exe" if cmd in {"agy", "agy.exe"} else None,
            )
            self.assertNotIn("--dangerously-skip-permissions", disp)
            self.assertNotIn("--dangerously-skip-permissions", script)

            # 3. 다른 담당이 처리중인 요청 덮어쓰기 차단 (CLI & GUI)
            api = DashboardAPI(history_path=root / "h.json", cli_manager=mgr, config_path=root / "cfg.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.cfg["workDir"] = str(work_dir)
            api.watcher.update_config(api.cfg)
            api.get_state("all_pending", include_body=False)

            cli_res = api.start_cli_task(str(req_file), str(work_dir))
            self.assertFalse(cli_res["ok"])
            self.assertEqual(cli_res["errorCode"], "IN_PROGRESS_CONFLICT")
            self.assertEqual(cli_res["currentOwner"], "claude-code-q1")
            self.assertEqual(len(spawned), 0)

            gui_res = api.start_task(str(req_file), "agy", str(work_dir), open_app=False)
            self.assertFalse(gui_res["ok"])
            self.assertEqual(gui_res["errorCode"], "IN_PROGRESS_CONFLICT")
            self.assertEqual(gui_res["currentOwner"], "claude-code-q1")

            # 파일 원본의 담당자가 덮어쓰이지 않고 그대로 유지되었는지 확인
            fm_after, _ = parse_frontmatter(read_utf8(req_file))
            assert fm_after is not None
            self.assertEqual(fm_after["담당"], "claude-code-q1")

    def test_v260_perf_alert_cache_env_cache_and_css_ux_guards(self) -> None:
        """v2.6.0 성능 3건(알림 캐시·환경 캐시·CSS 경량화) 및 UX 가드 검증."""
        import core.frontmatter as fm_mod
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            inbox.mkdir(parents=True)
            work_dir = root / "work"
            work_dir.mkdir()

            req_file = inbox / "20261215-1745-뮤이-agy-캐시테스트.md"
            write_utf8(
                req_file,
                "---\ntype: 요청\nfrom: 뮤이\nto: agy-laptop\nstatus: 대기\ncreated: 2026-12-15 17:45\n---\n\n## 요청\n- 할 일: 캐시 확인\n",
            )
            unrelated_alert = inbox / "20261215-1746-agy-알림-무관한알림.md"
            write_utf8(
                unrelated_alert,
                "---\ntype: 알림\n관련: [[20261215-0000-다른요청]]\n상황: 완료\n---\n\n완료\n",
            )

            # 1. poll_once 알림 파일 캐싱 검증 (변경 없는 알림 파일은 3회 poll 중 1회만 read_utf8 호출)
            fm_mod.clear_alert_cache()
            cfg = {"vault": str(vault), "inbox": str(inbox), "workDir": str(work_dir), "queueName": "laptop"}
            watcher = CompletionWatcher(cfg=cfg, history_path=root / "h.json")
            reqs, _ = scan_inbox(cfg, filter_mode="laptop_pending", force_reload=True)
            watcher.start_tracking(reqs[0], tool="agy", work_dir=work_dir, mark_in_progress=True)

            orig_read = fm_mod.read_utf8
            alert_reads = []

            def spy_read(p: Path) -> str:
                if p.name == unrelated_alert.name:
                    alert_reads.append(p.name)
                return orig_read(p)

            with patch.object(fm_mod, "read_utf8", side_effect=spy_read):
                watcher.poll_once()
                watcher.poll_once()
                watcher.poll_once()
            self.assertEqual(len(alert_reads), 1, msg=f"변경 없는 알림 파일이 반복 읽기됨: {alert_reads}")

            # 2. check_environment 분리 캐싱 검증
            api = DashboardAPI(history_path=root / "h2.json", config_path=root / "cfg2.json")
            api.cfg["vault"] = str(vault)
            api.cfg["inbox"] = str(inbox)
            api.cfg["workDir"] = str(work_dir)
            api._env_check_cache = None

            orig_check = api.check_environment
            check_calls = []

            def spy_check(cfg_override=None):
                check_calls.append(1)
                return orig_check(cfg_override)

            with patch.object(api, "check_environment", side_effect=spy_check):
                api.get_cached_state()
                api.get_cached_state()
                api.get_cached_state()
                self.assertEqual(len(check_calls), 1)
                # force_reload=True 시에만 재점검
                api.get_state("laptop_pending", include_body=False, force_reload=True)
                self.assertEqual(len(check_calls), 2)

        # 3. CSS 경량화 (무한 pulse 제거, .glass-surface backdrop-filter 제거)
        repo_root = Path(__file__).resolve().parent
        css_text = (repo_root / "ui" / "styles.css").read_text(encoding="utf-8")
        self.assertNotIn("@keyframes pulse", css_text)
        self.assertNotIn("animation: pulse", css_text)
        glass_block = css_text.split(".glass-surface {", 1)[1].split("}", 1)[0]
        self.assertNotIn("backdrop-filter", glass_block)

        # 4. UX 코드 가드 (확인 창 3건 + 작업 폴더 유지 + 안전 호출 래퍼)
        js_text = (repo_root / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn("CLI 실행 중지 확인", js_text)
        self.assertIn("완료 감지 추적 해제", js_text)
        self.assertIn("활동 로그 지우기", js_text)
        self.assertIn("workDirOverrides", js_text)
        self.assertIn("runSafeAction", js_text)

    def test_v270_parse_release_sha256_and_checksum_sources(self) -> None:
        """v2.7.0: GitHub asset digest, SHA256SUMS.txt, 릴리스 본문에서 SHA-256을 정확히 추출한다."""
        from core.updater import parse_release_payload, parse_sha256_text

        fake_sha = "a" * 64
        payload_digest = {
            "tag_name": "v2.7.0",
            "name": "Laptop Task Manager v2.7.0",
            "published_at": "2026-12-15T09:00:00Z",
            "html_url": "https://github.com/Jungur1/laptop-task-manager/releases/tag/v2.7.0",
            "body": "자동 업데이트 추가",
            "assets": [
                {
                    "name": "laptop-task-manager-v2.7.0.zip",
                    "size": 123456,
                    "digest": f"sha256:{fake_sha}",
                    "browser_download_url": "https://github.com/Jungur1/laptop-task-manager/releases/download/v2.7.0/laptop-task-manager-v2.7.0.zip",
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://github.com/Jungur1/laptop-task-manager/releases/download/v2.7.0/SHA256SUMS.txt",
                },
            ],
        }
        parsed = parse_release_payload(payload_digest, current_version="2.6.0")
        self.assertTrue(parsed["ok"])
        self.assertTrue(parsed["hasUpdate"])
        self.assertEqual(parsed["assetSha256"], fake_sha)
        self.assertEqual(parsed["assetSize"], 123456)
        self.assertTrue(parsed["checksumUrl"].endswith("/SHA256SUMS.txt"))

        # digest가 없고 본문에만 SHA-256이 있는 경우
        fake_sha_notes = "b" * 64
        payload_notes = {
            "tag_name": "v2.7.0",
            "html_url": "https://github.com/Jungur1/laptop-task-manager/releases/tag/v2.7.0",
            "body": f"- SHA-256: `{fake_sha_notes}`",
            "assets": [
                {
                    "name": "laptop-task-manager-v2.7.0.zip",
                    "browser_download_url": "https://github.com/Jungur1/laptop-task-manager/releases/download/v2.7.0/laptop-task-manager-v2.7.0.zip",
                }
            ],
        }
        parsed_notes = parse_release_payload(payload_notes, current_version="2.6.0")
        self.assertEqual(parsed_notes["assetSha256"], fake_sha_notes)

        # SHA256SUMS.txt 파싱
        sums_text = f"{'c'*64}  other.zip\n{'d'*64}  laptop-task-manager-v2.7.0.zip\n"
        self.assertEqual(parse_sha256_text(sums_text, "laptop-task-manager-v2.7.0.zip"), "d" * 64)

    def test_v270_auto_update_e2e_replace_preserve_and_rollback(self) -> None:
        """v2.7.0: 로컬 HTTP 서버를 통해 SHA-256 검증·실패 차단·config.json/data/ 보존 교체·롤백을 실전 검증한다."""
        import http.server
        import json
        import threading
        import time
        import zipfile
        from core.updater import (
            compute_sha256,
            extract_and_validate_zip,
            prepare_and_apply_update,
            UpdateError,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            serve_dir = root / "serve"
            serve_dir.mkdir()
            install_dir = root / "install"
            install_dir.mkdir()
            (install_dir / "data").mkdir()

            # 기존 설치 상태 (v2.6.0) + 보존해야 할 config.json, data/history.json
            (install_dir / "LaptopTaskManager.exe").write_bytes(b"OLD_EXE_V260")
            (install_dir / "old_only.txt").write_text("remove_me", encoding="utf-8")
            orig_cfg = json.dumps({"queueName": "laptop", "vault": "G:\\keep"}, ensure_ascii=False)
            (install_dir / "config.json").write_text(orig_cfg, encoding="utf-8")
            (install_dir / "data" / "history.json").write_text('[{"id":"keep-1"}]', encoding="utf-8")

            # 새 버전 ZIP 생성 (의도적으로 config.json도 넣어 페이로드에서 제거되는지 검증)
            zip_path = serve_dir / "laptop-task-manager-v2.7.0.zip"
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("LaptopTaskManager/LaptopTaskManager.exe", b"NEW_EXE_V270_BINARY")
                zf.writestr("LaptopTaskManager/new_feature.txt", "hello v2.7.0")
                zf.writestr("LaptopTaskManager/config.json", '{"queueName":"SHOULD_NOT_OVERWRITE"}')
            good_sha = compute_sha256(zip_path)
            (serve_dir / "SHA256SUMS.txt").write_text(f"{good_sha}  {zip_path.name}\n", encoding="utf-8")

            # Zip Slip 악성 압축 차단 테스트
            bad_zip = root / "zipslip.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "evil")
            with self.assertRaises(UpdateError) as ctx_slip:
                extract_and_validate_zip(bad_zip, root / "slip_out")
            self.assertEqual(ctx_slip.exception.code, "UNSAFE_ZIP_PATH")

            # 로컬 HTTP 서버 기동
            class _QuietHandler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=str(serve_dir), **kw)

                def log_message(self, format, *args):
                    pass

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
            port = httpd.server_address[1]
            srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            srv_thread.start()
            try:
                base_url = f"http://127.0.0.1:{port}"

                # 1. 소스 모드 차단 확인 (install_dir 무변경 + 복구 안내)
                src_res = prepare_and_apply_update(
                    {
                        "latestVersion": "2.7.0",
                        "downloadUrl": f"{base_url}/{zip_path.name}",
                        "assetName": zip_path.name,
                        "assetSha256": good_sha,
                    },
                    install_dir=install_dir,
                    current_version="2.6.0",
                    is_frozen=False,
                    allow_local_http=True,
                )
                self.assertFalse(src_res["ok"])
                self.assertEqual(src_res["errorCode"], "SOURCE_MODE_UNSUPPORTED")
                self.assertTrue(src_res["recoveryGuide"])
                self.assertEqual((install_dir / "LaptopTaskManager.exe").read_bytes(), b"OLD_EXE_V260")

                # 2. SHA-256 불일치 시 즉시 중단 + 기존 버전 유지
                bad_sha_res = prepare_and_apply_update(
                    {
                        "latestVersion": "2.7.0",
                        "downloadUrl": f"{base_url}/{zip_path.name}",
                        "assetName": zip_path.name,
                        "assetSha256": "0" * 64,
                    },
                    install_dir=install_dir,
                    current_version="2.6.0",
                    current_pid=0,
                    is_frozen=True,
                    allow_local_http=True,
                    staging_root=root / "staging_bad",
                )
                self.assertFalse(bad_sha_res["ok"])
                self.assertEqual(bad_sha_res["errorCode"], "SHA256_MISMATCH")
                self.assertTrue(bad_sha_res["recoveryGuide"])
                self.assertEqual((install_dir / "LaptopTaskManager.exe").read_bytes(), b"OLD_EXE_V260")

                # 3. 정상 자동 업데이트 (SHA256SUMS.txt 기반 검증 + 실제 apply_update.ps1 실행)
                stages: list[str] = []
                ok_res = prepare_and_apply_update(
                    {
                        "latestVersion": "2.7.0",
                        "downloadUrl": f"{base_url}/{zip_path.name}",
                        "assetName": zip_path.name,
                        "assetSha256": "",
                        "checksumUrl": f"{base_url}/SHA256SUMS.txt",
                    },
                    install_dir=install_dir,
                    current_version="2.6.0",
                    current_pid=0,
                    is_frozen=True,
                    on_progress=lambda p: stages.append(p["stage"]),
                    allow_local_http=True,
                    restart_after=False,
                    launch_helper=True,
                    staging_root=root / "staging_ok",
                )
                self.assertTrue(ok_res["ok"], msg=f"자동 업데이트 준비 실패: {ok_res}")
                self.assertEqual(ok_res["sha256"], good_sha)
                self.assertEqual(ok_res["sha256Source"], "checksum_asset")
                for expected_stage in ("preparing", "downloading", "verifying", "extracting", "applying", "restarting"):
                    self.assertIn(expected_stage, stages)

                # PowerShell 교체 스크립트 완료 대기 (data/update_result.json 생성 확인)
                result_file = install_dir / "data" / "update_result.json"
                deadline = time.time() + 15.0
                while time.time() < deadline and not result_file.is_file():
                    time.sleep(0.15)
                self.assertTrue(result_file.is_file(), msg="apply_update.ps1 결과 파일이 생성되지 않음")

                # 파일 교체 및 config.json · data/ 보존 검증
                self.assertEqual((install_dir / "LaptopTaskManager.exe").read_bytes(), b"NEW_EXE_V270_BINARY")
                self.assertEqual((install_dir / "new_feature.txt").read_text(encoding="utf-8"), "hello v2.7.0")
                self.assertFalse((install_dir / "old_only.txt").exists())
                self.assertEqual((install_dir / "config.json").read_text(encoding="utf-8"), orig_cfg)
                self.assertEqual((install_dir / "data" / "history.json").read_text(encoding="utf-8"), '[{"id":"keep-1"}]')

                # DashboardAPI 시작 시 update_result.json 1회 소비 확인
                api = DashboardAPI(
                    history_path=install_dir / "data" / "history.json",
                    config_path=install_dir / "config.json",
                    app_dir=install_dir,
                    data_dir=install_dir / "data",
                )
                upd = api.get_update_status()
                self.assertIsNotNone(upd.get("lastUpdateResult"))
                self.assertEqual(upd["lastUpdateResult"]["status"], "success")
                self.assertEqual(upd["lastUpdateResult"]["toVersion"], "2.7.0")
                self.assertFalse(result_file.exists())

                # 4. 교체 중 오류 발생 시 기존 버전 자동 롤백 검증
                from core.updater import build_apply_script

                rollback_stage = root / "staging_rb"
                bad_payload = rollback_stage / "payload"
                bad_payload.mkdir(parents=True)
                # LaptopTaskManager.exe가 없는 비정상 페이로드 → 교체 스크립트가 throw 후 롤백해야 함
                (bad_payload / "broken.txt").write_text("broken", encoding="utf-8")
                rb_script = rollback_stage / "apply_rb.ps1"
                rb_script.write_text(
                    build_apply_script(
                        old_pid=0,
                        install_dir=install_dir,
                        payload_dir=bad_payload,
                        staging_dir=rollback_stage,
                        from_version="2.7.0",
                        to_version="2.8.0",
                        sha256="e" * 64,
                        restart_after=False,
                    ),
                    encoding="utf-8-sig",
                )
                proc_rb = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(rb_script),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertNotEqual(proc_rb.returncode, 0)
                # 기존 v2.7.0 바이너리와 config.json·data/ 모두 그대로 복구됨
                self.assertEqual((install_dir / "LaptopTaskManager.exe").read_bytes(), b"NEW_EXE_V270_BINARY")
                self.assertEqual((install_dir / "config.json").read_text(encoding="utf-8"), orig_cfg)
                self.assertEqual((install_dir / "data" / "history.json").read_text(encoding="utf-8"), '[{"id":"keep-1"}]')
                self.assertTrue(result_file.is_file())
                rb_json = json.loads(result_file.read_text(encoding="utf-8-sig"))
                self.assertEqual(rb_json["status"], "failed")
                self.assertTrue(rb_json["rolledBack"])
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_v280_sequential_shortcuts_config_migration_and_conflicts(self) -> None:
        """v2.8.0: GUI/CLI 순차 단축키 기본값, 기존 Ctrl+Enter 설정 마이그레이션, 동일 조합 충돌 차단을 검증한다."""
        import json

        from core.shortcuts import (
            DEFAULT_CLI_START_SHORTCUT,
            DEFAULT_GUI_START_SHORTCUT,
            sanitize_shortcut_pair,
            validate_shortcut_pair,
        )

        self.assertEqual(DEFAULT_GUI_START_SHORTCUT, "Ctrl+G")
        self.assertEqual(DEFAULT_CLI_START_SHORTCUT, "Ctrl+C")

        # 1. 쌍 유효성 및 중복 조합 충돌 차단
        dup = validate_shortcut_pair("ctrl+g", "Ctrl+G")
        self.assertFalse(dup["ok"])
        self.assertEqual(dup["code"], "DUPLICATE_SHORTCUT")
        self.assertIn("같은 조합", dup["message"])

        bad_reserved = validate_shortcut_pair("F5", "Ctrl+C")
        self.assertFalse(bad_reserved["ok"])
        self.assertEqual(bad_reserved["code"], "CONFLICT")

        ok_pair = validate_shortcut_pair("alt+g", "ctrl+shift+c")
        self.assertTrue(ok_pair["ok"])
        self.assertEqual(ok_pair["gui"], "Alt+G")
        self.assertEqual(ok_pair["cli"], "Ctrl+Shift+C")

        # 2. sanitize_shortcut_pair 중복/오류 복구
        self.assertEqual(sanitize_shortcut_pair("Ctrl+G", "Ctrl+G"), ("Ctrl+G", "Ctrl+C"))
        self.assertEqual(sanitize_shortcut_pair("bad", "Alt+C"), ("Ctrl+G", "Alt+C"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            inbox = vault / "00 요청함"
            inbox.mkdir(parents=True)
            work_dir = root / "work"
            work_dir.mkdir()
            cfg_path = root / "config.json"
            hist_path = root / "history.json"

            # 3. 기존 v2.7.0 단일 실행 단축키(Ctrl+Enter) config.json 마이그레이션 및 기존 값 보존
            legacy_cfg = {
                "vault": str(vault),
                "inbox": str(inbox),
                "workDir": str(work_dir),
                "queueName": "nb1",
                "watchIntervalSec": 6.5,
                "lookbackDays": 21,
                "startShortcut": "Ctrl+Enter",
                "shortcutStartMode": "last",
                "lastStartMode": "cli",
                "onboardingDone": True,
            }
            cfg_path.write_text(json.dumps(legacy_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

            migrated = load_config(cfg_path)
            self.assertEqual(migrated["guiStartShortcut"], "Ctrl+G")
            self.assertEqual(migrated["cliStartShortcut"], "Ctrl+C")
            self.assertEqual(migrated["queueName"], "nb1")
            self.assertEqual(migrated["watchIntervalSec"], 6.5)
            self.assertEqual(migrated["lookbackDays"], 21)
            self.assertTrue(migrated["onboardingDone"])
            self.assertEqual(migrated["startShortcut"], "Ctrl+Enter")

            # 4. DashboardAPI.save_settings 동일 조합 거부 및 커스텀 저장·복원
            api = DashboardAPI(history_path=hist_path, config_path=cfg_path)
            self.assertEqual(api.cfg["guiStartShortcut"], "Ctrl+G")
            self.assertEqual(api.cfg["cliStartShortcut"], "Ctrl+C")

            rej = api.save_settings(
                {
                    "queueName": "nb1",
                    "guiStartShortcut": "Alt+X",
                    "cliStartShortcut": "alt+x",
                }
            )
            self.assertFalse(rej["ok"])
            self.assertEqual(rej["errorCode"], "DUPLICATE_SHORTCUT")
            self.assertEqual(api.cfg["guiStartShortcut"], "Ctrl+G")
            self.assertEqual(api.cfg["cliStartShortcut"], "Ctrl+C")

            saved = api.save_settings(
                {
                    "vault": str(vault),
                    "inbox": str(inbox),
                    "workDir": str(work_dir),
                    "queueName": "nb1",
                    "guiStartShortcut": "alt+g",
                    "cliStartShortcut": "alt+c",
                }
            )
            self.assertTrue(saved["ok"], msg=saved)
            self.assertEqual(saved["config"]["guiStartShortcut"], "Alt+G")
            self.assertEqual(saved["config"]["cliStartShortcut"], "Alt+C")

            reloaded = load_config(cfg_path)
            self.assertEqual(reloaded["guiStartShortcut"], "Alt+G")
            self.assertEqual(reloaded["cliStartShortcut"], "Alt+C")
            self.assertEqual(reloaded["queueName"], "nb1")

    def test_v280_frontend_sequential_shortcuts_copy_guard_and_pending_state(self) -> None:
        """v2.8.0: ui/shortcuts.js의 순차 입력, 대기 확정/취소, Ctrl+C 복사 충돌 방지, 쌍 충돌 검사를 검증한다."""
        js_test = r"""
const assert = require("assert");
const S = require("./ui/shortcuts.js");

assert.strictEqual(S.DEFAULT_GUI_START_SHORTCUT, "Ctrl+G");
assert.strictEqual(S.DEFAULT_CLI_START_SHORTCUT, "Ctrl+C");
assert.strictEqual(S.CONFIRM_SHORTCUT_KEY, "Enter");
assert.strictEqual(S.PENDING_TIMEOUT_MS, 3000);
assert.strictEqual(S.formatSequentialShortcut("Ctrl+G"), "Ctrl+G → Enter");
assert.strictEqual(S.formatSequentialShortcut("Ctrl+C"), "Ctrl+C → Enter");

const ctrlG = { key: "g", code: "KeyG", ctrlKey: true, altKey: false, shiftKey: false, metaKey: false };
const ctrlC = { key: "c", code: "KeyC", ctrlKey: true, altKey: false, shiftKey: false, metaKey: false };
const enterKey = { key: "Enter", code: "Enter", ctrlKey: false, altKey: false, shiftKey: false, metaKey: false };
const ctrlEnter = { key: "Enter", code: "Enter", ctrlKey: true, altKey: false, shiftKey: false, metaKey: false };
const escKey = { key: "Escape", code: "Escape", ctrlKey: false, altKey: false, shiftKey: false, metaKey: false };
const otherKey = { key: "a", code: "KeyA", ctrlKey: false, altKey: false, shiftKey: false, metaKey: false };
const modOnly = { key: "Control", code: "ControlLeft", ctrlKey: true, altKey: false, shiftKey: false, metaKey: false };

const listEl = { tagName: "DIV" };
const inputEl = { tagName: "INPUT", type: "text" };
const textareaEl = { tagName: "TEXTAREA" };
const emptySel = { isCollapsed: true, toString: () => "" };
const activeSel = { isCollapsed: false, toString: () => "복사할 본문 텍스트" };

// 1. 요청 목록/상세 포커스 + 선택 텍스트 없음 → Ctrl+G는 gui, Ctrl+C는 cli
assert.strictEqual(
  S.matchSequentialPrefix(ctrlG, { guiShortcut: "Ctrl+G", cliShortcut: "Ctrl+C", activeElement: listEl, selection: emptySel }),
  "gui"
);
assert.strictEqual(
  S.matchSequentialPrefix(ctrlC, { guiShortcut: "Ctrl+G", cliShortcut: "Ctrl+C", activeElement: listEl, selection: emptySel }),
  "cli"
);

// 2. 복사 충돌 방지: 텍스트 선택 상태에서는 Ctrl+C 가로채지 않음 (Ctrl+G는 정상 동작)
assert.strictEqual(
  S.matchSequentialPrefix(ctrlC, { guiShortcut: "Ctrl+G", cliShortcut: "Ctrl+C", activeElement: listEl, selection: activeSel }),
  null
);
assert.strictEqual(
  S.matchSequentialPrefix(ctrlG, { guiShortcut: "Ctrl+G", cliShortcut: "Ctrl+C", activeElement: listEl, selection: activeSel }),
  "gui"
);

// 3. 입력칸/텍스트영역 포커스 중에는 Ctrl+C, Ctrl+G 모두 가로채지 않음
assert.strictEqual(
  S.matchSequentialPrefix(ctrlC, { guiShortcut: "Ctrl+G", cliShortcut: "Ctrl+C", activeElement: inputEl, selection: emptySel }),
  null
);
assert.strictEqual(
  S.matchSequentialPrefix(ctrlG, { guiShortcut: "Ctrl+G", cliShortcut: "Ctrl+C", activeElement: inputEl, selection: emptySel }),
  null
);
assert.strictEqual(
  S.matchSequentialPrefix(ctrlC, { guiShortcut: "Ctrl+G", cliShortcut: "Ctrl+C", activeElement: textareaEl, selection: emptySel }),
  null
);

// 4. 대기 상태 전이: Enter만 확정, Ctrl+Enter/Esc/다른 키는 취소, 조합키 단독은 무시
assert.deepStrictEqual(S.resolvePendingKeyAction("gui", enterKey), { action: "confirm", mode: "gui" });
assert.deepStrictEqual(S.resolvePendingKeyAction("cli", enterKey), { action: "confirm", mode: "cli" });
assert.deepStrictEqual(S.resolvePendingKeyAction("gui", escKey), { action: "cancel", reason: "escape", consumeEvent: true });
assert.deepStrictEqual(S.resolvePendingKeyAction("cli", otherKey), { action: "cancel", reason: "other_key", consumeEvent: false });
assert.deepStrictEqual(S.resolvePendingKeyAction("gui", ctrlEnter), { action: "cancel", reason: "other_key", consumeEvent: false });
assert.deepStrictEqual(S.resolvePendingKeyAction("gui", modOnly), { action: "ignore" });

// 5. 커스텀 첫 키 설정 및 동일 조합 충돌 검사
const altG = { key: "g", code: "KeyG", ctrlKey: false, altKey: true, shiftKey: false, metaKey: false };
assert.strictEqual(
  S.matchSequentialPrefix(altG, { guiShortcut: "Alt+G", cliShortcut: "Alt+C", activeElement: listEl, selection: emptySel }),
  "gui"
);
assert.strictEqual(
  S.matchSequentialPrefix(ctrlG, { guiShortcut: "Alt+G", cliShortcut: "Alt+C", activeElement: listEl, selection: emptySel }),
  null
);

const dupPair = S.validateShortcutPair("Alt+G", "alt+g");
assert.strictEqual(dupPair.ok, false);
assert.strictEqual(dupPair.code, "DUPLICATE_SHORTCUT");

const okPair = S.validateShortcutPair("Alt+G", "Alt+C");
assert.strictEqual(okPair.ok, true);
assert.strictEqual(okPair.gui, "Alt+G");
assert.strictEqual(okPair.cli, "Alt+C");

console.log("JS_V280_SEQUENTIAL_SHORTCUT_TESTS_OK");
"""
        proc = subprocess.run(
            ["node", "-e", js_test],
            cwd=str(APP_DIR),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("JS_V280_SEQUENTIAL_SHORTCUT_TESTS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
