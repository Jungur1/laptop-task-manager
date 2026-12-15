# -*- coding: utf-8 -*-
"""순수 네이티브 Win32 + Edge WebView2 호스트 (pythonnet / .NET Framework 완전 제거).

webview.dll + WebView2Loader.dll(C++ 네이티브 Win32)만 ctypes로 직접 호출한다.
- pythonnet / clr_loader / .NET Framework 의존성 0%
- Google Drive ZIP 다운로드 직후 Mark-of-the-Web(Zone.Identifier)가 붙어도 정상 실행
- 기존 프론트엔드(window.pywebview.api.*)와 100% 호환되는 경량 JS 브리지 제공
- 백그라운드 스레드에서도 webview_dispatch로 안전하게 UI 갱신 및 종료 지원
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import sys
import tempfile
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from .config import BUNDLE_DIR

WEBVIEW_HINT_NONE = 0
WEBVIEW_HINT_MIN = 1
WEBVIEW_HINT_MAX = 2
WEBVIEW_HINT_FIXED = 3

WM_CLOSE = 0x0010
WM_SETICON = 0x0080
GWLP_WNDPROC = -4
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
SW_HIDE = 0
MB_YESNO = 0x00000004
MB_ICONWARNING = 0x00000030
MB_DEFBUTTON2 = 0x00000100
IDYES = 6

BIND_CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p)
DISPATCH_CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


def confirm_dialog(hwnd: int, title: str, message: str) -> bool:
    """네이티브 Win32 예/아니오 확인 대화상자를 표시한다."""
    if sys.platform != "win32":
        return True
    try:
        user32 = ctypes.windll.user32
        user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
        user32.MessageBoxW.restype = ctypes.c_int
        res = user32.MessageBoxW(
            hwnd or None,
            message,
            title,
            MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2,
        )
        return res == IDYES
    except Exception:
        return True

_BRIDGE_INIT_JS = r"""
(function () {
  if (window.pywebview && window.pywebview.api) return;
  window.pywebview = {
    api: new Proxy({}, {
      get: function (_target, prop) {
        if (typeof prop !== 'string') return undefined;
        return function () {
          var args = Array.prototype.slice.call(arguments);
          return window.__py_call(prop, args);
        };
      }
    })
  };
  function fireReady() {
    window.dispatchEvent(new Event('pywebviewready'));
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', fireReady, { once: true });
  } else {
    setTimeout(fireReady, 0);
  }
})();
"""


def _resolve_native_dll_dir() -> Path:
    """번들 또는 소스 트리에서 webview.dll / WebView2Loader.dll 위치를 찾는다."""
    candidates = [
        BUNDLE_DIR / "webview",
        BUNDLE_DIR / "vendor" / "webview",
        Path(__file__).resolve().parent.parent / "vendor" / "webview",
    ]
    for cand in candidates:
        if (cand / "webview.dll").is_file() and (cand / "WebView2Loader.dll").is_file():
            return cand
    raise FileNotFoundError(
        "네이티브 WebView2 라이브러리(webview.dll, WebView2Loader.dll)를 찾을 수 없습니다. "
        f"확인한 경로: {', '.join(str(c) for c in candidates)}"
    )


def _load_webview_cdll() -> Tuple[ctypes.CDLL, Any]:
    dll_dir = _resolve_native_dll_dir()
    dir_handle = None
    if hasattr(os, "add_dll_directory"):
        dir_handle = os.add_dll_directory(str(dll_dir))
    # WebView2Loader.dll을 먼저 로드해 webview.dll이 즉시 링크할 수 있게 보장
    ctypes.WinDLL(str(dll_dir / "WebView2Loader.dll"))
    lib = ctypes.CDLL(str(dll_dir / "webview.dll"))

    lib.webview_create.argtypes = [ctypes.c_int, ctypes.c_void_p]
    lib.webview_create.restype = ctypes.c_void_p

    lib.webview_destroy.argtypes = [ctypes.c_void_p]
    lib.webview_destroy.restype = None

    lib.webview_run.argtypes = [ctypes.c_void_p]
    lib.webview_run.restype = None

    lib.webview_terminate.argtypes = [ctypes.c_void_p]
    lib.webview_terminate.restype = None

    lib.webview_dispatch.argtypes = [ctypes.c_void_p, DISPATCH_CB_TYPE, ctypes.c_void_p]
    lib.webview_dispatch.restype = None

    lib.webview_get_window.argtypes = [ctypes.c_void_p]
    lib.webview_get_window.restype = ctypes.c_void_p

    lib.webview_set_title.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.webview_set_title.restype = None

    lib.webview_set_size.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.webview_set_size.restype = None

    lib.webview_navigate.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.webview_navigate.restype = None

    lib.webview_init.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.webview_init.restype = None

    lib.webview_eval.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.webview_eval.restype = None

    lib.webview_bind.argtypes = [ctypes.c_void_p, ctypes.c_char_p, BIND_CB_TYPE, ctypes.c_void_p]
    lib.webview_bind.restype = None

    lib.webview_unbind.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.webview_unbind.restype = None

    lib.webview_return.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p]
    lib.webview_return.restype = None

    return lib, dir_handle


def _apply_window_icon(hwnd: int, ico_path: Optional[Path]) -> None:
    if not hwnd or not ico_path or not ico_path.is_file():
        return
    try:
        user32 = ctypes.windll.user32
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        h_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        h_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if not h_big:
            h_big = user32.LoadImageW(
                None, str(ico_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
            )
        if h_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
        if h_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
    except Exception:
        pass


class NativeWebViewWindow:
    """네이티브 Win32 + Edge WebView2 창 호스트."""

    def __init__(
        self,
        *,
        title: str,
        url: str,
        js_api: Any,
        width: int = 1280,
        height: int = 820,
        min_size: Tuple[int, int] = (960, 640),
        icon_path: Optional[Path] = None,
        storage_path: Optional[Path] = None,
        private_mode: bool = False,
        hidden: bool = False,
        debug: bool = False,
        on_closing: Optional[Callable[[], bool]] = None,
        on_closed: Optional[Callable[[], None]] = None,
    ) -> None:
        self._title = title
        self._url = url
        self._js_api = js_api
        self._width = width
        self._height = height
        self._min_size = min_size
        self._icon_path = icon_path
        self._hidden = hidden
        self._debug = debug
        self._on_closing = on_closing
        self._on_closed = on_closed
        self._orig_wndproc: Optional[int] = None
        self._wndproc_cb: Optional[Any] = None

        self._temp_profile: Optional[Path] = None
        if private_mode or storage_path is None:
            self._temp_profile = Path(tempfile.mkdtemp(prefix="ltm_wv2_"))
            os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(self._temp_profile)
        else:
            storage_path.mkdir(parents=True, exist_ok=True)
            os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(storage_path)

        self._lib, self._dll_dir_handle = _load_webview_cdll()
        self._handle: Optional[int] = self._lib.webview_create(1 if debug else 0, None)
        if not self._handle:
            raise RuntimeError(
                "Edge WebView2 런타임을 초기화하지 못했습니다. "
                "Windows 11 기본 Microsoft Edge WebView2 Runtime이 정상 설치되어 있는지 확인해 주세요."
            )

        self._lock = threading.Lock()
        self._closed = False
        self._dispatch_refs: Dict[int, Any] = {}
        self._dispatch_seq = 0
        self._bind_cb: Optional[Any] = None

        self._hwnd: int = int(self._lib.webview_get_window(self._handle) or 0)
        if self._hidden and self._hwnd:
            try:
                ctypes.windll.user32.ShowWindow(self._hwnd, SW_HIDE)
            except Exception:
                pass

        self._lib.webview_set_title(self._handle, title.encode("utf-8"))
        if min_size:
            self._lib.webview_set_size(self._handle, int(min_size[0]), int(min_size[1]), WEBVIEW_HINT_MIN)
        self._lib.webview_set_size(self._handle, int(width), int(height), WEBVIEW_HINT_NONE)
        _apply_window_icon(self._hwnd, icon_path)

        self._lib.webview_init(self._handle, _BRIDGE_INIT_JS.encode("utf-8"))
        self._bind_api_bridge()
        if self._on_closing is not None and self._hwnd and sys.platform == "win32":
            self._install_close_guard()
        self._lib.webview_navigate(self._handle, url.encode("utf-8"))

    def _install_close_guard(self) -> None:
        """WM_CLOSE를 가로채 실행 중인 CLI 작업이 있을 때 한 번 확인한다."""
        try:
            user32 = ctypes.windll.user32
            if ctypes.sizeof(ctypes.c_void_p) == 8:
                set_wlp = user32.SetWindowLongPtrW
                set_wlp.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                set_wlp.restype = ctypes.c_ssize_t
            else:
                set_wlp = user32.SetWindowLongW
                set_wlp.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
                set_wlp.restype = ctypes.c_long

            user32.CallWindowProcW.argtypes = [
                ctypes.c_void_p,
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.CallWindowProcW.restype = ctypes.c_ssize_t

            @WNDPROC_TYPE
            def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_CLOSE and self._on_closing is not None:
                    try:
                        if not self._on_closing():
                            return 0
                    except Exception:
                        pass
                return int(user32.CallWindowProcW(self._orig_wndproc, hwnd, msg, wparam, lparam))

            self._wndproc_cb = _wndproc
            fn_ptr = ctypes.cast(_wndproc, ctypes.c_void_p).value
            prev = set_wlp(self._hwnd, GWLP_WNDPROC, fn_ptr)
            if prev:
                self._orig_wndproc = int(prev)
        except Exception:
            self._wndproc_cb = None
            self._orig_wndproc = None

    @property
    def hwnd(self) -> int:
        return self._hwnd

    def _dispatch_on_ui(self, fn: Callable[[], None]) -> None:
        with self._lock:
            if self._closed or not self._handle:
                return
            self._dispatch_seq += 1
            token = self._dispatch_seq

            @DISPATCH_CB_TYPE
            def _trampoline(_w: int, _arg: int) -> None:
                try:
                    fn()
                finally:
                    with self._lock:
                        self._dispatch_refs.pop(token, None)

            self._dispatch_refs[token] = _trampoline
            handle = self._handle

        try:
            self._lib.webview_dispatch(handle, _trampoline, None)
        except Exception:
            with self._lock:
                self._dispatch_refs.pop(token, None)

    def _bind_api_bridge(self) -> None:
        @BIND_CB_TYPE
        def _on_py_call(seq_bytes: bytes, req_bytes: bytes, _arg: int) -> None:
            seq_str = seq_bytes.decode("utf-8", errors="replace")
            try:
                raw_args = json.loads(req_bytes.decode("utf-8"))
            except Exception as exc:
                self._return_result(seq_str, 1, {"ok": False, "message": f"잘못된 요청 형식: {exc}"})
                return

            if not isinstance(raw_args, list) or len(raw_args) < 1:
                self._return_result(seq_str, 1, {"ok": False, "message": "API 메서드명이 비어 있습니다."})
                return

            method_name = str(raw_args[0])
            call_args = raw_args[1] if len(raw_args) > 1 and isinstance(raw_args[1], list) else []

            if method_name.startswith("_"):
                self._return_result(seq_str, 1, {"ok": False, "message": f"허용되지 않은 API 호출: {method_name}"})
                return

            target = getattr(self._js_api, method_name, None)
            if not callable(target):
                self._return_result(seq_str, 1, {"ok": False, "message": f"존재하지 않는 API 메서드: {method_name}"})
                return

            def _worker() -> None:
                try:
                    result = target(*call_args)
                    self._return_result(seq_str, 0, result)
                except Exception as exc:
                    self._return_result(seq_str, 1, f"{type(exc).__name__}: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        self._bind_cb = _on_py_call
        self._lib.webview_bind(self._handle, b"__py_call", _on_py_call, None)

    def _return_result(self, seq_str: str, status: int, payload: Any) -> None:
        encoded_json = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        seq_b = seq_str.encode("utf-8")

        def _do_return() -> None:
            if not self._closed and self._handle:
                self._lib.webview_return(self._handle, seq_b, int(status), encoded_json)

        self._dispatch_on_ui(_do_return)

    def evaluate_js(self, script: str) -> None:
        """백그라운드 스레드에서도 안전하게 WebView2 내에서 JS를 실행한다."""
        script_b = script.encode("utf-8")

        def _do_eval() -> None:
            if not self._closed and self._handle:
                self._lib.webview_eval(self._handle, script_b)

        self._dispatch_on_ui(_do_eval)

    def destroy(self) -> None:
        """창과 메시지 루프를 안전하게 종료한다."""

        def _do_terminate() -> None:
            if not self._closed and self._handle:
                self._lib.webview_terminate(self._handle)

        self._dispatch_on_ui(_do_terminate)

    def run(self, on_ready: Optional[Callable[["NativeWebViewWindow"], None]] = None) -> None:
        if on_ready is not None:
            threading.Thread(target=on_ready, args=(self,), daemon=True).start()
        try:
            if self._handle:
                self._lib.webview_run(self._handle)
        finally:
            with self._lock:
                self._closed = True
                handle = self._handle
                self._handle = None
                self._dispatch_refs.clear()
            if handle:
                try:
                    self._lib.webview_unbind(handle, b"__py_call")
                except Exception:
                    pass
                try:
                    self._lib.webview_destroy(handle)
                except Exception:
                    pass
            if self._dll_dir_handle is not None:
                try:
                    self._dll_dir_handle.close()
                except Exception:
                    pass
                self._dll_dir_handle = None
            if self._temp_profile and self._temp_profile.exists():
                shutil.rmtree(self._temp_profile, ignore_errors=True)
            if self._on_closed is not None:
                try:
                    self._on_closed()
                except Exception:
                    pass
