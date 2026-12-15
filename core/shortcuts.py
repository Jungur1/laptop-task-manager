# -*- coding: utf-8 -*-
"""앱 내부 작업 실행 단축키 정규화·충돌 검사·실행 방식 결정 유틸리티.

전역 핫키를 사용하지 않으며, 앱 창이 포커스일 때만 동작하는 UI 단축키 설정을 검증한다.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

DEFAULT_START_SHORTCUT = "Ctrl+Enter"
DEFAULT_GUI_START_SHORTCUT = "Ctrl+G"
DEFAULT_CLI_START_SHORTCUT = "Ctrl+C"
CONFIRM_SHORTCUT_KEY = "Enter"
DEFAULT_SHORTCUT_START_MODE = "last"
VALID_SHORTCUT_START_MODES = ("last", "gui", "cli")
VALID_LAST_START_MODES = ("", "gui", "cli")

# 앱 기존 단축키와 겹치는 조합 (정규화된 문자열 -> 안내 라벨)
RESERVED_SHORTCUTS: Dict[str, str] = {
    "F5": "요청함 새로고침 (F5)",
    "Ctrl+K": "요청 검색 포커스 (Ctrl+K)",
    "ArrowUp": "요청 목록 위로 이동 (↑)",
    "ArrowDown": "요청 목록 아래로 이동 (↓)",
    "Escape": "모달 닫기 / 키 변경 취소 (Esc)",
}

_MODIFIER_ALIASES = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "option": "Alt",
    "shift": "Shift",
    "meta": "Meta",
    "cmd": "Meta",
    "command": "Meta",
    "win": "Meta",
}

_MODIFIER_ORDER = ("Ctrl", "Alt", "Shift")

_KEY_ALIASES = {
    "enter": "Enter",
    "return": "Enter",
    "esc": "Escape",
    "escape": "Escape",
    "space": "Space",
    "spacebar": "Space",
    " ": "Space",
    "tab": "Tab",
    "backspace": "Backspace",
    "del": "Delete",
    "delete": "Delete",
    "ins": "Insert",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pgup": "PageUp",
    "pagedown": "PageDown",
    "pgdn": "PageDown",
    "up": "ArrowUp",
    "arrowup": "ArrowUp",
    "down": "ArrowDown",
    "arrowdown": "ArrowDown",
    "left": "ArrowLeft",
    "arrowleft": "ArrowLeft",
    "right": "ArrowRight",
    "arrowright": "ArrowRight",
}

_FUNCTION_KEY_RE = re.compile(r"^f([1-9]|1[0-2])$", re.IGNORECASE)
_SINGLE_CHAR_RE = re.compile(r"^[a-z0-9`\-=\[\]\\;',./]$", re.IGNORECASE)
_SHIFT_ONLY_ALLOWED_KEYS = {
    "Enter",
    "Space",
    "Tab",
    "Insert",
    "Delete",
    "Home",
    "End",
    "PageUp",
    "PageDown",
}


def normalize_key_token(raw_key: str) -> str:
    """단일 키 토큰을 표준 표기(예: Enter, A, F6, ArrowUp)로 정규화한다."""
    token = (raw_key or "").strip()
    if not token:
        return ""
    low = token.lower()
    if low in _MODIFIER_ALIASES:
        return ""
    if low in _KEY_ALIASES:
        return _KEY_ALIASES[low]
    m = _FUNCTION_KEY_RE.match(low)
    if m:
        return f"F{m.group(1)}"
    if len(token) == 1 and _SINGLE_CHAR_RE.match(token):
        return token.upper()
    return ""


def parse_shortcut(raw: str) -> Tuple[List[str], str, bool]:
    """단축키 문자열을 (정렬된 조합키 목록, 메인키, Meta 포함 여부)로 파싱한다."""
    text = (raw or "").strip()
    if not text:
        return [], "", False
    parts = [p.strip() for p in text.split("+") if p.strip()]
    if not parts:
        return [], "", False

    mods_found: set[str] = set()
    has_meta = False
    main_key = ""
    for part in parts:
        low = part.lower()
        if low in _MODIFIER_ALIASES:
            mapped = _MODIFIER_ALIASES[low]
            if mapped == "Meta":
                has_meta = True
            else:
                mods_found.add(mapped)
        else:
            norm = normalize_key_token(part)
            if not norm or main_key:
                return [], "", has_meta
            main_key = norm

    ordered_mods = [m for m in _MODIFIER_ORDER if m in mods_found]
    return ordered_mods, main_key, has_meta


def normalize_shortcut(raw: str) -> str:
    """단축키 문자열을 표준 형식(예: Ctrl+Shift+Enter)으로 정규화한다."""
    mods, main_key, has_meta = parse_shortcut(raw)
    if has_meta or not main_key:
        return ""
    return "+".join([*mods, main_key]) if mods else main_key


def validate_shortcut(raw: str) -> Dict[str, Any]:
    """단축키 유효성, 기존 단축키 충돌, 단일 문자 키 오작동 위험을 검사한다."""
    mods, main_key, has_meta = parse_shortcut(raw)
    if has_meta:
        return {
            "ok": False,
            "code": "UNSUPPORTED_MODIFIER",
            "normalized": "",
            "message": "Windows(Meta) 키는 OS 단축키와 충돌할 수 있어 사용할 수 없습니다. Ctrl·Alt·Shift 조합을 사용하세요.",
        }
    if not main_key:
        return {
            "ok": False,
            "code": "INVALID_KEY",
            "normalized": "",
            "message": "유효한 단축키 조합이 아닙니다. 예: Ctrl+Enter, Alt+Enter, Ctrl+Shift+R",
        }

    normalized = "+".join([*mods, main_key]) if mods else main_key

    # 1. 기존 앱 단축키 충돌 검사
    if normalized in RESERVED_SHORTCUTS:
        conflict_label = RESERVED_SHORTCUTS[normalized]
        return {
            "ok": False,
            "code": "CONFLICT",
            "normalized": normalized,
            "conflictWith": conflict_label,
            "message": f"기존 단축키 '{conflict_label}'와 겹쳐 등록할 수 없습니다.",
        }

    # 2. 조합 키 없이 문자/일반 키 단독 등록 방지
    is_fn_key = bool(_FUNCTION_KEY_RE.match(main_key))
    has_ctrl_or_alt = ("Ctrl" in mods) or ("Alt" in mods)
    has_shift_only = mods == ["Shift"]

    if not mods and not is_fn_key:
        return {
            "ok": False,
            "code": "MODIFIER_REQUIRED",
            "normalized": normalized,
            "message": "Ctrl·Alt·Shift 같은 조합 키 없이 단일 키만 등록하면 입력 중 오작동할 수 있습니다. 조합 키와 함께 누르거나 F1~F12 키를 사용하세요.",
        }
    if has_shift_only and not is_fn_key and main_key not in _SHIFT_ONLY_ALLOWED_KEYS:
        return {
            "ok": False,
            "code": "MODIFIER_REQUIRED",
            "normalized": normalized,
            "message": "Shift와 문자 키 조합은 입력 중 오작동할 수 있습니다. Ctrl 또는 Alt 조합 키와 함께 등록하세요.",
        }

    if not has_ctrl_or_alt and not is_fn_key and not has_shift_only:
        return {
            "ok": False,
            "code": "MODIFIER_REQUIRED",
            "normalized": normalized,
            "message": "Ctrl·Alt·Shift 조합 키와 함께 등록하세요.",
        }

    return {
        "ok": True,
        "code": "OK",
        "normalized": normalized,
        "message": "",
    }


def sanitize_start_shortcut(raw: str) -> str:
    """저장/로드 시 잘못된 단축키가 들어있으면 기본값(Ctrl+Enter)으로 복구한다."""
    res = validate_shortcut(raw)
    return str(res["normalized"]) if res["ok"] else DEFAULT_START_SHORTCUT


def sanitize_gui_start_shortcut(raw: str) -> str:
    """저장/로드 시 잘못된 GUI 시작 단축키가 들어있으면 기본값(Ctrl+G)으로 복구한다."""
    res = validate_shortcut(raw)
    return str(res["normalized"]) if res["ok"] else DEFAULT_GUI_START_SHORTCUT


def sanitize_cli_start_shortcut(raw: str) -> str:
    """저장/로드 시 잘못된 CLI 시작 단축키가 들어있으면 기본값(Ctrl+C)으로 복구한다."""
    res = validate_shortcut(raw)
    return str(res["normalized"]) if res["ok"] else DEFAULT_CLI_START_SHORTCUT


def validate_shortcut_pair(gui_raw: str, cli_raw: str) -> Dict[str, Any]:
    """GUI·CLI 순차 실행 단축키(첫 키 조합) 두 개를 각각 검증하고 상호 충돌을 검사한다."""
    gui_check = validate_shortcut(gui_raw)
    if not gui_check["ok"]:
        return {
            "ok": False,
            "target": "gui",
            "code": gui_check.get("code", "INVALID_KEY"),
            "gui": "",
            "cli": "",
            "message": f"GUI 실행 단축키 오류: {gui_check.get('message', '유효하지 않은 단축키입니다.')}",
        }
    cli_check = validate_shortcut(cli_raw)
    if not cli_check["ok"]:
        return {
            "ok": False,
            "target": "cli",
            "code": cli_check.get("code", "INVALID_KEY"),
            "gui": gui_check["normalized"],
            "cli": "",
            "message": f"CLI 실행 단축키 오류: {cli_check.get('message', '유효하지 않은 단축키입니다.')}",
        }
    gui_norm = str(gui_check["normalized"])
    cli_norm = str(cli_check["normalized"])
    if gui_norm == cli_norm:
        return {
            "ok": False,
            "target": "pair",
            "code": "DUPLICATE_SHORTCUT",
            "gui": gui_norm,
            "cli": cli_norm,
            "message": f"GUI 실행 단축키와 CLI 실행 단축키에 같은 조합('{gui_norm}')을 설정할 수 없습니다. 서로 다른 첫 키 조합을 지정하세요.",
        }
    return {
        "ok": True,
        "target": "",
        "code": "OK",
        "gui": gui_norm,
        "cli": cli_norm,
        "message": "",
    }


def sanitize_shortcut_pair(gui_raw: str, cli_raw: str) -> Tuple[str, str]:
    """GUI·CLI 단축키 쌍을 안전하게 정규화한다. 유효하지 않거나 서로 겹치면 기본값으로 복구한다."""
    gui_norm = sanitize_gui_start_shortcut(gui_raw)
    cli_norm = sanitize_cli_start_shortcut(cli_raw)
    if gui_norm == cli_norm:
        return DEFAULT_GUI_START_SHORTCUT, DEFAULT_CLI_START_SHORTCUT
    return gui_norm, cli_norm


def sanitize_shortcut_start_mode(raw: str) -> str:
    cleaned = (raw or "").strip().lower()
    if cleaned in VALID_SHORTCUT_START_MODES:
        return cleaned
    return DEFAULT_SHORTCUT_START_MODE


def sanitize_last_start_mode(raw: str) -> str:
    cleaned = (raw or "").strip().lower()
    if cleaned in VALID_LAST_START_MODES:
        return cleaned
    return ""


def resolve_effective_start_mode(shortcut_mode: str, last_mode: str) -> str:
    """설정된 단축키 실행 방식과 마지막 사용 방식을 바탕으로 실제 실행 방식(gui|cli)을 결정한다."""
    mode = sanitize_shortcut_start_mode(shortcut_mode)
    if mode in ("gui", "cli"):
        return mode
    last = sanitize_last_start_mode(last_mode)
    return "cli" if last == "cli" else "gui"
