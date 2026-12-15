# -*- coding: utf-8 -*-
"""하이브리드 작업 시작 보조: 클립보드 프롬프트 생성, 작업 폴더 열기, 네이티브 앱 실행.

커스텀 앱은 작업을 대신 실행하지 않는다.
사용자가 원래 Antigravity(agy)·Claude 네이티브 GUI 앱에서 직접 작업할 수 있게 보조만 수행한다.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional, Tuple

from .inbox import InboxRequest

CREATE_NO_WINDOW = 0x08000000


def build_clipboard_prompt(
    req: InboxRequest,
    tool: str,
    queue_name: str,
    work_dir: Path,
    vault_dir: Path,
) -> str:
    """네이티브 agy·Claude 앱에 바로 붙여넣어 시작할 수 있는 요청 프롬프트를 생성한다."""
    owner_tag = f"{tool}-{queue_name}"
    lines = [
        f"아래 요청함 작업을 처리해 줘.",
        f"- 요청 파일: `{req.path}`",
        f"- 볼트 경로: `{vault_dir}`",
        f"- 작업 폴더: `{work_dir}`",
        f"- 담당 큐: `{owner_tag}`",
        "",
        "### 요청 원문",
        req.body.strip(),
        "",
        "### 완료 시 마무리 규칙 (하이브리드 자동 업로드 연동)",
        f"- 작업이 끝나면 요청 파일(`{req.path}`)의 frontmatter `status`를 `완료`(또는 `확인필요`·`실패`)로 바꾸고 맨 아래 `## 결과`에 요약을 적어 줘.",
        "- 노트북 작업 관리 앱이 열려 있으면 파일 변경을 자동 감지해 작업 시간(`started_at`·`completed_at`·`duration_min`), 뮤이 앞 알림 파일, 볼트 작업 기록을 자동으로 업로드한다.",
    ]
    return "\n".join(lines).strip() + "\n"


def open_path_in_explorer(path: Path) -> Tuple[bool, str]:
    """폴더 또는 파일을 OS 기본 탐색기/연결 프로그램으로 연다."""
    if not path.exists():
        return False, f"경로를 찾을 수 없습니다: {path}"
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True, f"열기 완료: {path}"
    except Exception as exc:
        return False, f"열기 실패: {exc}"


def launch_native_app(
    tool: str,
    cfg: Dict,
    work_dir: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Antigravity 또는 Claude 네이티브 GUI 앱을 콘솔 창 없이 실행한다."""
    key = "claudeAppPath" if tool == "claude" else "agyAppPath"
    label = "Claude" if tool == "claude" else "Antigravity (agy)"
    target = os.path.expandvars(str(cfg.get(key) or "")).strip()

    if not target:
        return False, f"{label} 앱 경로가 설정되어 있지 않습니다. 상단 [설정]에서 경로를 지정하세요."

    # Windows Store / MSIX AppUserModelID 실행 (예: shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude)
    if target.lower().startswith("shell:"):
        try:
            if sys.platform == "win32":
                os.startfile(target)  # type: ignore[attr-defined]
                return True, f"{label} 네이티브 앱 실행 요청: {target}"
            return False, "Windows 환경에서만 shell:AppsFolder 실행을 지원합니다."
        except Exception as exc:
            return False, f"{label} 앱 실행 실패: {exc}"

    exe_path = Path(target)
    if not exe_path.is_file():
        return False, f"{label} 실행 파일을 찾을 수 없습니다: {exe_path}"

    cwd_str = str(work_dir) if (work_dir and work_dir.is_dir()) else str(exe_path.parent)
    try:
        creation_flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
        subprocess.Popen(
            [str(exe_path)],
            cwd=cwd_str,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
            close_fds=True,
        )
        return True, f"{label} 네이티브 앱 실행: {exe_path.name}"
    except Exception as exc:
        return False, f"{label} 앱 실행 실패: {exc}"
