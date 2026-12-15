# -*- coding: utf-8 -*-
"""노트북용 하이브리드 작업 관리 앱 (Apple Liquid Glass Edition).

설계 원칙 (하이브리드 모드):
- 실제 작업은 사용자가 Antigravity(agy)·Claude 네이티브 GUI 앱 또는 cmd 창 없는 백그라운드 CLI로 직접 수행한다.
- 커스텀 앱은 데스크탑 AI 작업 실시간 현황판 수준의 인터랙티브 대시보드,
  작업 시작 보조(요청 내용 복사 / 작업 폴더 열기 / 네이티브 앱 실행),
  그리고 창이 열려 있는 동안의 완료 자동 감지 및 결과 자동 업로드만 담당한다.
- 백그라운드 상시 실행·자동 시작 등록은 절대 없으며, 창을 닫으면 즉시 완전히 종료된다.
"""

from __future__ import annotations

import atexit
import ctypes
import sys
import time
from pathlib import Path

# 소스 실행 및 PyInstaller frozen 실행 모두 경로 안전하게 초기화
if getattr(sys, "frozen", False):
    _ROOT_FOR_IMPORT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    _ROOT_FOR_IMPORT = Path(__file__).resolve().parent

if str(_ROOT_FOR_IMPORT) not in sys.path:
    sys.path.insert(0, str(_ROOT_FOR_IMPORT))

from core.api import DashboardAPI  # noqa: E402
from core.config import APP_DIR, BUNDLE_DIR, DATA_DIR  # noqa: E402

APP_USER_MODEL_ID = "LaptopTaskManager.Hybrid.LiquidGlass"


def _init_windows_shell() -> None:
    """Windows 작업표시줄 고정·아이콘 식별 및 DPI 선명도를 초기화한다."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def main() -> int:
    _init_windows_shell()
    smoke = "--smoke-test" in sys.argv

    ui_index = BUNDLE_DIR / "ui" / "index.html"
    ico_path = BUNDLE_DIR / "assets" / "app.ico"
    if not ui_index.is_file():
        sys.stderr.write(f"UI 파일을 찾을 수 없습니다: {ui_index}\n")
        return 2

    api = DashboardAPI()

    if smoke:
        # 1단계: 백엔드 API 상태 및 요청함 스캔 무결성 검증
        state = api.get_state("laptop_pending")
        if "queueCards" not in state or len(state["queueCards"]) < 2:
            sys.stderr.write("스모크 테스트 실패: queueCards 생성 오류\n")
            return 3

    from core.native_webview import NativeWebViewWindow, confirm_dialog

    qname = api.cfg.get("queueName", "laptop")
    storage_dir = DATA_DIR / "webview_profile"
    atexit.register(api.shutdown)

    window_holder: list[NativeWebViewWindow] = []

    def _on_closing() -> bool:
        if api.is_updating_restart():
            return True
        running = api.cli_manager.running_count()
        if running <= 0:
            return True
        hwnd = window_holder[0].hwnd if window_holder else 0
        return confirm_dialog(
            hwnd,
            "노트북 작업 관리 종료 확인",
            f"현재 백그라운드에서 실행 중인 CLI 작업이 {running}건 있습니다.\n"
            "앱을 닫으면 실행 중인 백그라운드 CLI 작업과 자식 프로세스가 모두 즉시 종료됩니다.\n"
            "(앱 종료 후 백그라운드에서 몰래 계속 실행되지 않습니다.)\n\n"
            "정말 종료하시겠습니까?",
        )

    window = NativeWebViewWindow(
        title=f"노트북 작업 관리 · {qname} 큐",
        url=ui_index.as_uri(),
        js_api=api,
        width=1280,
        height=820,
        min_size=(960, 640),
        icon_path=ico_path if ico_path.is_file() else None,
        storage_path=None if smoke else storage_dir,
        private_mode=smoke,
        hidden=smoke,
        on_closing=None if smoke else _on_closing,
        on_closed=api.shutdown,
    )
    window_holder.append(window)
    api.attach_window(window)

    def _smoke_runner(win: NativeWebViewWindow) -> None:
        # WebView2가 완전히 로드된 뒤 즉시 창을 닫아 완전 종료를 검증
        time.sleep(0.8)
        try:
            win.destroy()
        except Exception:
            pass

    window.run(on_ready=_smoke_runner if smoke else None)
    # 창이 닫히면 window.run()이 반환되며 백그라운드 프로세스 없이 즉시 완전 종료
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
