# -*- coding: utf-8 -*-
"""순수 Win32 ctypes 파일/폴더 선택 대화상자 (pythonnet·tkinter 비의존)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path

BIF_RETURNONLYFSDIRS = 0x00000001
BIF_EDITBOX = 0x00000010
BIF_NEWDIALOGSTYLE = 0x00000040
BFFM_INITIALIZED = 1
BFFM_SETSELECTIONW = 0x0467

OFN_FILEMUSTEXIST = 0x00001000
OFN_PATHMUSTEXIST = 0x00000800
OFN_NOCHANGEDIR = 0x00000008
OFN_HIDEREADONLY = 0x00000004

MAX_PATH_BUF = 32768

BFFCALLBACK = ctypes.WINFUNCTYPE(
    ctypes.c_int,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.LPARAM,
    wintypes.LPARAM,
)


class BROWSEINFOW(ctypes.Structure):
    _fields_ = [
        ("hwndOwner", wintypes.HWND),
        ("pidlRoot", ctypes.c_void_p),
        ("pszDisplayName", wintypes.LPWSTR),
        ("lpszTitle", wintypes.LPCWSTR),
        ("ulFlags", wintypes.UINT),
        ("lpfn", BFFCALLBACK),
        ("lParam", wintypes.LPARAM),
        ("iImage", ctypes.c_int),
    ]


class OPENFILENAMEW(ctypes.Structure):
    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", wintypes.LPWSTR),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", wintypes.LPWSTR),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", wintypes.LPWSTR),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]


def pick_folder(owner_hwnd: int = 0, title: str = "폴더 선택", initial_dir: str = "") -> str:
    """네이티브 Windows 폴더 선택 대화상자를 열고 선택된 경로를 반환한다."""
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    user32 = ctypes.windll.user32

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None

    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFOW)]
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
    shell32.SHGetPathFromIDListW.restype = wintypes.BOOL

    user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.SendMessageW.restype = ctypes.c_ssize_t

    init_path = ""
    if initial_dir and Path(initial_dir).is_dir():
        init_path = str(Path(initial_dir))

    init_buf = ctypes.create_unicode_buffer(init_path) if init_path else None

    @BFFCALLBACK
    def _cb(hwnd: int, msg: int, _lparam: int, lpdata: int) -> int:
        if msg == BFFM_INITIALIZED and lpdata:
            user32.SendMessageW(hwnd, BFFM_SETSELECTIONW, 1, lpdata)
        return 0

    ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    display_buf = ctypes.create_unicode_buffer(260)
    bi = BROWSEINFOW()
    bi.hwndOwner = owner_hwnd or 0
    bi.pszDisplayName = ctypes.cast(display_buf, wintypes.LPWSTR)
    bi.lpszTitle = title
    bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_EDITBOX
    bi.lpfn = _cb
    bi.lParam = ctypes.addressof(init_buf) if init_buf is not None else 0

    pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
    if not pidl:
        return ""
    try:
        out_buf = ctypes.create_unicode_buffer(MAX_PATH_BUF)
        if shell32.SHGetPathFromIDListW(pidl, out_buf):
            return out_buf.value
        return ""
    finally:
        ole32.CoTaskMemFree(pidl)


def pick_file(
    owner_hwnd: int = 0,
    title: str = "파일 선택",
    initial_dir: str = "",
    file_filter: str = "실행 파일 (*.exe;*.lnk)\0*.exe;*.lnk\0모든 파일 (*.*)\0*.*\0\0",
) -> str:
    """네이티브 Windows 파일 열기 대화상자를 열고 선택된 경로를 반환한다."""
    comdlg32 = ctypes.windll.comdlg32
    comdlg32.GetOpenFileNameW.argtypes = [ctypes.POINTER(OPENFILENAMEW)]
    comdlg32.GetOpenFileNameW.restype = wintypes.BOOL

    file_buf = ctypes.create_unicode_buffer(MAX_PATH_BUF)
    init_dir = str(Path(initial_dir)) if (initial_dir and Path(initial_dir).is_dir()) else None

    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.hwndOwner = owner_hwnd or 0
    ofn.lpstrFilter = file_filter
    ofn.nFilterIndex = 1
    ofn.lpstrFile = ctypes.cast(file_buf, wintypes.LPWSTR)
    ofn.nMaxFile = MAX_PATH_BUF
    ofn.lpstrInitialDir = init_dir
    ofn.lpstrTitle = title
    ofn.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_HIDEREADONLY

    if comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
        return file_buf.value
    return ""
