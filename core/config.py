# -*- coding: utf-8 -*-
"""앱 설정 로드·저장 및 네이티브 앱(Antigravity·Claude) 자동 탐지.

비밀키·토큰은 일절 저장하지 않으며 로컬 경로와 UI 설정만 보관한다.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict

from .shortcuts import (
    DEFAULT_CLI_START_SHORTCUT,
    DEFAULT_GUI_START_SHORTCUT,
    DEFAULT_SHORTCUT_START_MODE,
    DEFAULT_START_SHORTCUT,
    sanitize_last_start_mode,
    sanitize_shortcut_pair,
    sanitize_shortcut_start_mode,
    sanitize_start_shortcut,
)
from .updater import sanitize_update_cache


def get_app_dir() -> Path:
    """사용자 설정(config.json)과 로컬 데이터(data/)가 저장되는 앱 루트 폴더."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_bundle_dir() -> Path:
    """UI 정적 파일(ui/, assets/)이 위치한 번들 리소스 폴더."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


APP_DIR = get_app_dir()
BUNDLE_DIR = get_bundle_dir()
CONFIG_PATH = APP_DIR / "config.json"
EXAMPLE_CONFIG_PATH = APP_DIR / "config.example.json"
DATA_DIR = APP_DIR / "data"

# 데스크탑 감시자 큐(q1, q2, q3)와 절대 겹치지 않는 노트북 전용 큐 이름
LAPTOP_QUEUE_NAME = "laptop"
DESKTOP_RESERVED_QUEUES = {"q1", "q2", "q3", "1", "2", "3"}

# Windows Store / MSIX 설치 시 기본 AppUserModelID 폴백
DEFAULT_AGY_APP_ID = r"shell:AppsFolder\electron.app.Antigravity"
DEFAULT_CLAUDE_APP_ID = r"shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude"


def _detect_app(candidates: list[str], fallback_app_id: str, which_name: str = "") -> str:
    for raw in candidates:
        expanded = os.path.expandvars(raw)
        if os.path.isfile(expanded):
            return expanded
    if which_name:
        found = shutil.which(which_name)
        if found:
            return found
    return fallback_app_id


def default_config() -> Dict[str, Any]:
    home = str(Path.home())
    agy_app = _detect_app(
        [
            r"%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe",
            r"%LOCALAPPDATA%\Antigravity\Antigravity.exe",
            r"%LOCALAPPDATA%\Programs\Antigravity IDE\Antigravity.exe",
        ],
        fallback_app_id=DEFAULT_AGY_APP_ID,
    )
    claude_app = _detect_app(
        [
            r"%LOCALAPPDATA%\AnthropicClaude\claude.exe",
            r"%LOCALAPPDATA%\Programs\claude-desktop\Claude.exe",
            r"%LOCALAPPDATA%\Programs\Claude\Claude.exe",
        ],
        fallback_app_id=DEFAULT_CLAUDE_APP_ID,
    )
    return {
        "vault": "",
        "inbox": "",
        "workDir": os.path.join(home, "Desktop"),
        "queueName": LAPTOP_QUEUE_NAME,
        "agyAppPath": agy_app,
        "claudeAppPath": claude_app,
        "watchIntervalSec": 4.0,
        "lookbackDays": 14,
        "autoCreateAlert": True,
        "autoAppendWorkLog": True,
        "openAppOnStart": True,
        "autoCheckUpdates": True,
        "updateCheckCache": {},
        "onboardingDone": False,
        "guiStartShortcut": DEFAULT_GUI_START_SHORTCUT,
        "cliStartShortcut": DEFAULT_CLI_START_SHORTCUT,
        "startShortcut": DEFAULT_START_SHORTCUT,
        "shortcutStartMode": DEFAULT_SHORTCUT_START_MODE,
        "lastStartMode": "",
        "laptopTargets": [
            "laptop",
            "노트북",
            "agy-laptop",
            "claude-laptop",
            "claude-code-laptop",
            "codex-laptop",
        ],
        "laptopQueueTags": [
            "laptop",
            "노트북",
            "nb",
            "nb1",
        ],
    }


def sanitize_queue_name(name: str) -> str:
    cleaned = (name or "").strip().lower()
    if not cleaned or cleaned in DESKTOP_RESERVED_QUEUES:
        return LAPTOP_QUEUE_NAME
    return cleaned


def load_config(path: Path | None = None) -> Dict[str, Any]:
    target = path or CONFIG_PATH
    cfg = default_config()
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    cfg["queueName"] = sanitize_queue_name(str(cfg.get("queueName", LAPTOP_QUEUE_NAME)))
    gui_sc, cli_sc = sanitize_shortcut_pair(
        str(cfg.get("guiStartShortcut", DEFAULT_GUI_START_SHORTCUT)),
        str(cfg.get("cliStartShortcut", DEFAULT_CLI_START_SHORTCUT)),
    )
    cfg["guiStartShortcut"] = gui_sc
    cfg["cliStartShortcut"] = cli_sc
    cfg["startShortcut"] = sanitize_start_shortcut(str(cfg.get("startShortcut", DEFAULT_START_SHORTCUT)))
    cfg["shortcutStartMode"] = sanitize_shortcut_start_mode(
        str(cfg.get("shortcutStartMode", DEFAULT_SHORTCUT_START_MODE))
    )
    cfg["lastStartMode"] = sanitize_last_start_mode(str(cfg.get("lastStartMode", "")))
    cfg["autoCheckUpdates"] = bool(cfg.get("autoCheckUpdates", True))
    cfg["updateCheckCache"] = sanitize_update_cache(cfg.get("updateCheckCache"))
    return cfg


def save_config(cfg: Dict[str, Any], path: Path | None = None) -> Path:
    target = path or CONFIG_PATH
    clean = dict(cfg)
    clean["queueName"] = sanitize_queue_name(str(clean.get("queueName", LAPTOP_QUEUE_NAME)))
    gui_sc, cli_sc = sanitize_shortcut_pair(
        str(clean.get("guiStartShortcut", DEFAULT_GUI_START_SHORTCUT)),
        str(clean.get("cliStartShortcut", DEFAULT_CLI_START_SHORTCUT)),
    )
    clean["guiStartShortcut"] = gui_sc
    clean["cliStartShortcut"] = cli_sc
    clean["startShortcut"] = sanitize_start_shortcut(str(clean.get("startShortcut", DEFAULT_START_SHORTCUT)))
    clean["shortcutStartMode"] = sanitize_shortcut_start_mode(
        str(clean.get("shortcutStartMode", DEFAULT_SHORTCUT_START_MODE))
    )
    clean["lastStartMode"] = sanitize_last_start_mode(str(clean.get("lastStartMode", "")))
    clean["autoCheckUpdates"] = bool(clean.get("autoCheckUpdates", True))
    clean["updateCheckCache"] = sanitize_update_cache(clean.get("updateCheckCache"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(clean, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target
