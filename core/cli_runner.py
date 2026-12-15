# -*- coding: utf-8 -*-
"""요청 상세에서 CLI(agy · claude-code · codex)를 cmd 창 없이 백그라운드로 직접 실행·관리한다.

설계 원칙:
- 사용자가 'CLI로 시작' 버튼을 직접 눌렀을 때만 실행한다(자동 실행·상시 백그라운드 실행 금지).
- cmd/PowerShell 창을 띄우지 않고 백그라운드(CREATE_NO_WINDOW)로 실행하며, 표준 출력·오류를 실시간 수집해 앱 로그에 표시한다.
- 프롬프트는 임시 UTF-8 파일로 전달하고 셸 명령 문자열에 프롬프트를 이어 붙이지 않는다.
- 앱을 닫았을 때 백그라운드 작업이 몰래 계속 도는 구조를 금지한다: 종료 확인 후 모든 CLI 자식 프로세스 트리를 즉시 종료하고,
  Windows Job Object(KILL_ON_JOB_CLOSE)를 함께 적용해 비정상 종료 시에도 잔여 프로세스가 남지 않게 보장한다.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .inbox import InboxRequest

CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
STARTF_USESHOWWINDOW = getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
SW_HIDE = 0

MAX_CLI_OUTPUT_LINES = 400
_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_UUID_SEARCH_RE = re.compile(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")

AGY_BRAIN_DIR = Path.home() / ".gemini" / "antigravity-cli" / "brain"
CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
CODEX_SESSIONS_DIR = Path.home() / ".codex" / "sessions"
RESUME_SUPPORTED_CLIS = {"agy", "claude-code", "codex"}


def is_valid_session_uuid(value: Optional[str]) -> bool:
    """세션 ID가 엄격한 UUID 형식인지 검증한다(명령줄 인자 주입 방지)."""
    if not value or not isinstance(value, str):
        return False
    return bool(_UUID_RE.match(value.strip()))


def _strip_ansi(text: str) -> str:
    """터미널 ANSI 색상·커서 제어 시퀀스를 제거해 앱 로그에 깔끔하게 표시한다."""
    if not text:
        return ""
    cleaned = _ANSI_ESCAPE_RE.sub("", text)
    return cleaned.replace("\r", "").rstrip()


def _make_hidden_startupinfo() -> Any:
    """Windows에서 자식 콘솔 창을 완전히 숨기는 STARTUPINFO를 생성한다."""
    if sys.platform != "win32":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= STARTF_USESHOWWINDOW
    si.wShowWindow = SW_HIDE
    return si


class _ProcessJobGuard:
    """Windows Job Object(KILL_ON_JOB_CLOSE)로 앱 종료 시 모든 CLI 자식 프로세스를 OS 차원에서 종료한다."""

    def __init__(self) -> None:
        self._handle: int = 0
        if sys.platform != "win32":
            return
        try:
            from ctypes import wintypes

            class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            kernel32 = ctypes.windll.kernel32
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL

            h_job = kernel32.CreateJobObjectW(None, None)
            if not h_job:
                return
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                h_job,
                9,  # JobObjectExtendedLimitInformation
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if ok:
                self._handle = int(h_job)
            else:
                kernel32.CloseHandle(h_job)
        except Exception:
            self._handle = 0

    def assign(self, pid: int) -> bool:
        if sys.platform != "win32" or not self._handle or pid <= 0:
            return False
        try:
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            # PROCESS_SET_QUOTA | PROCESS_TERMINATE
            h_proc = kernel32.OpenProcess(0x0101, False, int(pid))
            if not h_proc:
                return False
            try:
                return bool(kernel32.AssignProcessToJobObject(self._handle, h_proc))
            finally:
                kernel32.CloseHandle(h_proc)
        except Exception:
            return False

    def close(self) -> None:
        if sys.platform != "win32" or not self._handle:
            return
        try:
            ctypes.windll.kernel32.CloseHandle(self._handle)
        except Exception:
            pass
        self._handle = 0


_RUNNER_PS1_TEMPLATE = r"""param(
    [Parameter(Mandatory=$true)][string]$CliPath,
    [Parameter(Mandatory=$true)][string]$PromptFile,
    [Parameter(Mandatory=$true)][string]$CliKind,
    [Parameter(Mandatory=$true)][string]$WorkDir,
    [string]$VaultDir = "",
    [string]$WindowTitle = "노트북 작업 관리 CLI"
)

$ErrorActionPreference = "Continue"
try {
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [Console]::InputEncoding = $utf8NoBom
    [Console]::OutputEncoding = $utf8NoBom
    $OutputEncoding = $utf8NoBom
} catch {}

if (Test-Path -LiteralPath $WorkDir -PathType Container) {
    Set-Location -LiteralPath $WorkDir
}

Write-Output "[시작] $WindowTitle"
Write-Output "[정보] CLI=$CliKind ($CliPath) | 폴더=$WorkDir"

if (-not (Test-Path -LiteralPath $PromptFile -PathType Leaf)) {
    Write-Output "[오류] 임시 프롬프트 파일을 찾을 수 없습니다: $PromptFile"
    exit 2
}

$utf8Reader = New-Object System.Text.UTF8Encoding($false)
$promptText = [System.IO.File]::ReadAllText($PromptFile, $utf8Reader)

$addVault = $false
if ($VaultDir -and (Test-Path -LiteralPath $VaultDir -PathType Container)) {
    try {
        $normWork = [System.IO.Path]::GetFullPath($WorkDir).TrimEnd('\').ToLowerInvariant()
        $normVault = [System.IO.Path]::GetFullPath($VaultDir).TrimEnd('\').ToLowerInvariant()
        if ($normWork -ne $normVault) {
            $addVault = $true
        }
    } catch {}
}

# 보안: 요청 본문을 명령줄 인자로 넘기지 않고 UTF-8 표준입력(stdin)으로만 전달한다.
# Windows PowerShell 5.1의 네이티브 인자 따옴표 미이스케이프로 인한 옵션 주입을 원천 차단한다.
$exitCode = 0
try {
    if ($CliKind -eq "agy") {
        if ($addVault) {
            $promptText | & $CliPath --add-dir $VaultDir -p 2>&1 | ForEach-Object { "$_" }
        } else {
            $promptText | & $CliPath -p 2>&1 | ForEach-Object { "$_" }
        }
    } elseif ($CliKind -eq "claude-code") {
        if ($addVault) {
            $promptText | & $CliPath --add-dir $VaultDir -p 2>&1 | ForEach-Object { "$_" }
        } else {
            $promptText | & $CliPath -p 2>&1 | ForEach-Object { "$_" }
        }
    } elseif ($CliKind -eq "codex") {
        $promptText | & $CliPath exec - 2>&1 | ForEach-Object { "$_" }
    } else {
        Write-Output "[오류] 지원하지 않는 CLI 종류입니다: $CliKind"
        exit 3
    }
    if ($null -ne $LASTEXITCODE) {
        $exitCode = [int]$LASTEXITCODE
    }
} catch {
    Write-Output "[오류] CLI 실행 중 예외가 발생했습니다: $_"
    $exitCode = 1
}

if ($exitCode -ne 0) {
    Write-Output "[종료] CLI가 종료 코드 $exitCode 로 종료되었습니다. 로그인 상태를 확인하거나 앱에서 'GUI로 시작'을 이용하세요."
}
exit $exitCode
"""


@dataclass(frozen=True)
class CliTarget:
    supported: bool
    cli_id: str
    command: str
    label: str
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "supported": self.supported,
            "cliId": self.cli_id,
            "command": self.command,
            "label": self.label,
            "reason": self.reason,
        }


def resolve_cli_target(to_agent: str) -> CliTarget:
    """요청의 frontmatter `to:` 값으로 실행할 CLI를 결정한다."""
    raw = (to_agent or "").strip()
    low = raw.lower()

    if low == "agy" or low.startswith("agy-"):
        return CliTarget(
            supported=True,
            cli_id="agy",
            command="agy",
            label="Antigravity CLI (agy)",
        )
    if low == "claude-code" or low.startswith("claude-code-"):
        return CliTarget(
            supported=True,
            cli_id="claude-code",
            command="claude",
            label="Claude Code CLI (claude)",
        )
    if low == "codex" or low.startswith("codex-"):
        return CliTarget(
            supported=True,
            cli_id="codex",
            command="codex",
            label="Codex CLI (codex)",
        )

    if not raw:
        return CliTarget(
            supported=False,
            cli_id="",
            command="",
            label="CLI 미지원",
            reason="요청의 수신자(to:)가 비어 있어 CLI를 선택할 수 없습니다. 'GUI로 시작' 버튼으로 진행해 주세요.",
        )

    if low == "claude" or low.startswith("claude-"):
        return CliTarget(
            supported=False,
            cli_id="",
            command="",
            label="CLI 미지원",
            reason=(
                f"수신자 `to: {raw}`는 Claude Code CLI(`claude-code`)가 아니라 "
                "Claude 데스크탑 앱 대상입니다. 'GUI로 시작' 버튼으로 진행해 주세요."
            ),
        )

    return CliTarget(
        supported=False,
        cli_id="",
        command="",
        label="CLI 미지원",
        reason=(
            f"수신자 `to: {raw}`는 CLI 실행을 지원하지 않습니다 "
            "(지원 대상: `agy`, `claude-code`, `codex`). 'GUI로 시작' 버튼으로 진행해 주세요."
        ),
    )


def _known_cli_candidates(cli_id: str) -> List[str]:
    if cli_id == "agy":
        return [
            r"%LOCALAPPDATA%\agy\bin\agy.exe",
            r"%USERPROFILE%\.local\bin\agy.exe",
        ]
    if cli_id == "claude-code":
        return [
            r"%USERPROFILE%\.local\bin\claude.exe",
            r"%LOCALAPPDATA%\Programs\claude-code\claude.exe",
            r"%APPDATA%\npm\claude.ps1",
            r"%APPDATA%\npm\claude.cmd",
        ]
    if cli_id == "codex":
        return [
            r"%USERPROFILE%\.local\bin\codex.exe",
            r"%APPDATA%\npm\codex.ps1",
            r"%APPDATA%\npm\codex.cmd",
        ]
    return []


def find_cli_executable(
    cli_id: str,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
) -> Optional[str]:
    """Windows 환경에서 .exe/.ps1 우선으로 설치된 CLI 실행 경로를 찾는다."""
    cmd_map = {"agy": "agy", "claude-code": "claude", "codex": "codex"}
    cmd = cmd_map.get(cli_id)
    if not cmd:
        return None

    # 1. PATH 조회 (.cmd보다 같은 폴더의 .exe/.ps1를 우선)
    found = which_fn(cmd)
    if found:
        p = Path(found)
        if p.suffix.lower() in {".cmd", ".bat"}:
            for preferred_ext in (".exe", ".ps1"):
                alt = p.with_suffix(preferred_ext)
                if alt.is_file():
                    return str(alt)
        return str(p)

    # 2. Windows 표준 설치 경로 폴백
    for raw in _known_cli_candidates(cli_id):
        expanded = os.path.expandvars(raw)
        if os.path.isfile(expanded):
            return expanded
    return None


def get_cli_missing_guidance(cli_id: str) -> str:
    if cli_id == "agy":
        return (
            "Antigravity CLI(`agy`)가 설치되어 있지 않거나 PATH에 등록되지 않았습니다. "
            "Antigravity CLI를 설치하고 `agy login`으로 로그인한 뒤 다시 시도하세요. "
            "지금 바로 진행하려면 'GUI로 시작' 버튼을 이용할 수 있습니다."
        )
    if cli_id == "claude-code":
        return (
            "Claude Code CLI(`claude`)가 설치되어 있지 않거나 PATH에 등록되지 않았습니다. "
            "`npm install -g @anthropic-ai/claude-code`로 설치한 뒤 터미널에서 `claude`를 실행해 로그인하세요. "
            "지금 바로 진행하려면 'GUI로 시작' 버튼을 이용할 수 있습니다."
        )
    if cli_id == "codex":
        return (
            "Codex CLI(`codex`)가 설치되어 있지 않거나 PATH에 등록되지 않았습니다. "
            "`npm install -g @openai/codex`로 설치한 뒤 `codex login`으로 로그인하세요. "
            "지금 바로 진행하려면 'GUI로 시작' 버튼을 이용할 수 있습니다."
        )
    return "지원하지 않는 CLI입니다. 'GUI로 시작' 버튼을 이용해 주세요."


def get_cli_login_hint(cli_id: str) -> str:
    if cli_id == "agy":
        return "터미널에서 `agy login`으로 로그인 상태를 확인해 주세요."
    if cli_id == "claude-code":
        return "터미널에서 `claude`를 실행해 로그인 상태를 확인해 주세요."
    if cli_id == "codex":
        return "터미널에서 `codex login`으로 로그인 상태를 확인해 주세요."
    return "CLI 로그인 상태를 확인해 주세요."


def detect_installed_clis(
    which_fn: Callable[[str], Optional[str]] = shutil.which,
) -> Dict[str, Dict[str, Any]]:
    """빠른 로컬 파일/PATH 조회만으로 각 CLI 설치 여부를 반환한다(서브프로세스 실행 없음)."""
    out: Dict[str, Dict[str, Any]] = {}
    for cli_id, label in (
        ("agy", "Antigravity CLI (agy)"),
        ("claude-code", "Claude Code CLI (claude)"),
        ("codex", "Codex CLI (codex)"),
    ):
        exe = find_cli_executable(cli_id, which_fn=which_fn)
        out[cli_id] = {
            "installed": bool(exe),
            "path": exe or "",
            "label": label,
        }
    return out


def resolve_and_validate_work_dir(
    req_work_folder: str,
    ui_work_dir: str,
    cfg: Dict[str, Any],
) -> Tuple[Optional[Path], str]:
    """요청의 작업폴더 또는 앱 기본 경로를 결정하고 실제 존재·접근 가능 여부를 확인한다."""
    raw = (
        (ui_work_dir or "").strip()
        or (req_work_folder or "").strip()
        or str(cfg.get("workDir") or "").strip()
        or str(cfg.get("vault") or "").strip()
        or str(cfg.get("inbox") or "").strip()
    )
    if not raw:
        return None, "작업 폴더가 비어 있습니다. 설정에서 기본 작업 폴더나 볼트 경로를 지정해 주세요."

    expanded = os.path.expandvars(raw)
    path = Path(expanded)
    if not path.exists():
        return (
            None,
            f"작업 폴더를 찾을 수 없습니다: {path}\n"
            "경로가 존재하는지 확인하거나 '폴더 선택'에서 접근 가능한 폴더를 지정해 주세요.",
        )
    if not path.is_dir():
        return None, f"지정한 경로가 폴더가 아닙니다: {path}"
    try:
        # 실제 읽기 접근 가능 여부 확인
        with os.scandir(path) as it:
            next(it, None)
    except OSError as exc:
        return None, f"작업 폴더에 접근할 수 없습니다: {path} ({exc})"
    return path, ""


def build_cli_prompt(
    req: InboxRequest,
    cli_id: str,
    queue_name: str,
    work_dir: Path,
    vault_dir: Path,
) -> str:
    """CLI에 직접 전달할 UTF-8 한국어 작업 프롬프트를 생성한다."""
    owner_tag = f"{cli_id}-{queue_name}"
    lines = [
        "아래 요청함 작업을 처리해 줘.",
        f"- 요청 파일: `{req.path}`",
        f"- 볼트 경로: `{vault_dir}`",
        f"- 작업 폴더: `{work_dir}`",
        f"- 담당 큐: `{owner_tag}`",
        "",
        "### 요청 원문",
        req.body.strip(),
        "",
        "### 완료 시 마무리 규칙 (노트북 작업 관리 자동 연동)",
        f"- 작업이 끝나면 요청 파일(`{req.path}`)의 frontmatter `status`를 `완료`(또는 `확인필요`·`실패`)로 바꾸고 맨 아래 `## 결과`에 요약을 적어 줘.",
        "- 노트북 작업 관리 앱이 열려 있으면 요청 파일 상태 변화를 감지해 작업 시간(`started_at`·`completed_at`·`duration_min`), 뮤이 앞 알림 파일, 볼트 작업 기록을 자동으로 업로드한다.",
    ]
    return "\n".join(lines).strip() + "\n"


def _normalize_req_key(req_path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(req_path)))


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _parse_iso_local(text: str) -> Optional[datetime]:
    if not text:
        return None
    s = text.strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except ValueError:
        return None


def _encode_claude_project_dir(work_dir: Path) -> str:
    return re.sub(r"[:\\/]", "-", str(work_dir))


def find_agy_session_id(
    req_name: str,
    started_dt: Optional[datetime] = None,
    prompt_file_hint: str = "",
    brain_dir: Optional[Path] = None,
) -> Optional[str]:
    """~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/transcript.jsonl에서 세션 ID를 찾는다."""
    root = brain_dir if brain_dir is not None else AGY_BRAIN_DIR
    if not root.exists():
        return None

    try:
        dirs = list(root.iterdir())
    except OSError:
        return None

    best_id: Optional[str] = None
    best_score = -1.0
    hint_norm = (prompt_file_hint or "").strip().lower()
    hint_dir_name = Path(prompt_file_hint).parent.name.lower() if prompt_file_hint else ""

    for conv_dir in dirs:
        if not conv_dir.is_dir():
            continue
        uuid_str = conv_dir.name
        if not _UUID_RE.match(uuid_str):
            continue
        transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        if not transcript.is_file():
            continue

        try:
            with open(transcript, "rb") as f:
                head = f.read(32_768).decode("utf-8", errors="replace")
        except OSError:
            continue

        if not head:
            continue

        created_dt: Optional[datetime] = None
        first_line = head.splitlines()[0]
        try:
            obj = json.loads(first_line)
            created_dt = _parse_iso_local(str(obj.get("created_at", "")))
        except ValueError:
            pass

        head_low = head.lower()
        # 1순위: 임시 프롬프트 폴더/경로 정확 일치 (ltm_cli_XXXX)
        if hint_dir_name and hint_dir_name in head_low:
            return uuid_str
        if hint_norm and hint_norm in head_low:
            return uuid_str

        diff_sec: Optional[float] = None
        if created_dt and started_dt:
            diff_sec = abs((created_dt - started_dt).total_seconds())

        score = -1.0
        if req_name and req_name in head:
            if diff_sec is None:
                # 과거 실행 이어받기: 가장 최근 수정된 세션 우선
                try:
                    score = 150.0 + (transcript.stat().st_mtime / 1e12)
                except OSError:
                    score = 150.0
            elif diff_sec <= 300:
                score = 200.0 - (diff_sec / 2.0)
        elif "ltm_cli_" in head_low and diff_sec is not None and diff_sec <= 45:
            score = 100.0 - diff_sec

        if score > best_score:
            best_score = score
            best_id = uuid_str

    return best_id


def _find_claude_session_id_in(
    req_name: str,
    work_dir: Path,
    started_dt: Optional[datetime] = None,
    projects_dir: Optional[Path] = None,
) -> Optional[str]:
    root = projects_dir if projects_dir is not None else CLAUDE_PROJECTS_DIR
    proj_dir = root / _encode_claude_project_dir(work_dir)
    if not proj_dir.is_dir():
        return None

    try:
        files = list(proj_dir.glob("*.jsonl"))
    except OSError:
        return None

    best_id: Optional[str] = None
    best_score = -1.0

    for jf in files:
        uuid_str = jf.stem
        if not _UUID_RE.match(uuid_str):
            continue
        try:
            with open(jf, "rb") as f:
                head_text = f.read(49_152).decode("utf-8", errors="replace")
        except OSError:
            continue

        start_dt: Optional[datetime] = None
        for line in head_text.splitlines()[:12]:
            m_ts = re.search(r'"timestamp"\s*:\s*"([^"]+)"', line)
            if m_ts:
                dt = _parse_iso_local(m_ts.group(1))
                if dt and (start_dt is None or dt < start_dt):
                    start_dt = dt

        diff_sec: Optional[float] = None
        if start_dt and started_dt:
            diff_sec = abs((start_dt - started_dt).total_seconds())

        score = -1.0
        if req_name and req_name in head_text:
            if diff_sec is None:
                try:
                    score = 150.0 + (jf.stat().st_mtime / 1e12)
                except OSError:
                    score = 150.0
            elif diff_sec <= 300:
                score = 200.0 - (diff_sec / 2.0)
        elif "ltm_cli_" in head_text.lower() and diff_sec is not None and diff_sec <= 45:
            score = 100.0 - diff_sec

        if score > best_score:
            best_score = score
            best_id = uuid_str

    return best_id


def find_claude_session_id(
    req_name: str,
    work_dir: Optional[Path] = None,
    started_dt: Optional[datetime] = None,
    projects_dir: Optional[Path] = None,
) -> Tuple[Optional[str], Optional[Path]]:
    """~/.claude/projects/<encoded-workdir>/<uuid>.jsonl에서 세션 ID와 매칭 작업 폴더를 찾는다."""
    root = projects_dir if projects_dir is not None else CLAUDE_PROJECTS_DIR
    if not root.exists():
        return None, work_dir

    candidates: List[Path] = []
    for d in (work_dir, Path.home() / "Desktop", Path.home()):
        if d and d not in candidates:
            candidates.append(d)
    for cand in candidates:
        found = _find_claude_session_id_in(req_name, cand, started_dt=started_dt, projects_dir=root)
        if found:
            return found, cand
    return None, work_dir


def find_codex_session_id(
    req_name: str,
    started_dt: Optional[datetime] = None,
    sessions_dir: Optional[Path] = None,
) -> Optional[str]:
    """~/.codex/sessions 아래 JSONL 파일에서 해당 요청의 Codex 세션 ID를 찾는다."""
    root = sessions_dir if sessions_dir is not None else CODEX_SESSIONS_DIR
    if not root.exists():
        return None

    try:
        files = sorted(root.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:80]
    except OSError:
        return None

    best_id: Optional[str] = None
    best_score = -1.0

    for jf in files:
        try:
            with open(jf, "rb") as f:
                head_text = f.read(32_768).decode("utf-8", errors="replace")
        except OSError:
            continue
        if not head_text:
            continue

        sid: Optional[str] = None
        created_dt: Optional[datetime] = None
        first_line = head_text.splitlines()[0]
        try:
            obj = json.loads(first_line)
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
            raw_id = payload.get("id") or obj.get("id") or obj.get("session_id")
            if raw_id:
                sid = str(raw_id).strip()
            raw_ts = payload.get("timestamp") or obj.get("timestamp") or obj.get("created_at")
            if raw_ts:
                created_dt = _parse_iso_local(str(raw_ts))
        except ValueError:
            pass
        if not sid:
            m_uuid = _UUID_SEARCH_RE.search(jf.name)
            if m_uuid:
                sid = m_uuid.group(1)
        if not sid:
            continue

        diff_sec: Optional[float] = None
        if created_dt and started_dt:
            diff_sec = abs((created_dt - started_dt).total_seconds())

        score = -1.0
        if req_name and req_name in head_text:
            if diff_sec is None:
                try:
                    score = 150.0 + (jf.stat().st_mtime / 1e12)
                except OSError:
                    score = 150.0
            elif diff_sec <= 300:
                score = 200.0 - (diff_sec / 2.0)
        elif "ltm_cli_" in head_text.lower() and diff_sec is not None and diff_sec <= 45:
            score = 100.0 - diff_sec

        if score > best_score:
            best_score = score
            best_id = sid

    return best_id


def resolve_cli_session_id(
    cli_id: str,
    req_name: str,
    work_dir: Optional[Path] = None,
    started_dt: Optional[datetime] = None,
    prompt_file_hint: str = "",
    *,
    agy_brain_dir: Optional[Path] = None,
    claude_projects_dir: Optional[Path] = None,
    codex_sessions_dir: Optional[Path] = None,
) -> Tuple[Optional[str], Optional[Path]]:
    """CLI 종류별 로컬 세션 저장소에서 대화 세션 ID를 탐색한다."""
    if cli_id == "agy":
        return (
            find_agy_session_id(
                req_name,
                started_dt=started_dt,
                prompt_file_hint=prompt_file_hint,
                brain_dir=agy_brain_dir,
            ),
            work_dir,
        )
    if cli_id == "claude-code":
        return find_claude_session_id(
            req_name,
            work_dir=work_dir,
            started_dt=started_dt,
            projects_dir=claude_projects_dir,
        )
    if cli_id == "codex":
        return (
            find_codex_session_id(
                req_name,
                started_dt=started_dt,
                sessions_dir=codex_sessions_dir,
            ),
            work_dir,
        )
    return None, work_dir


def build_resume_command(
    cli_id: str,
    cli_label: str,
    req_name: str,
    work_dir: Path,
    session_id: Optional[str] = None,
    *,
    is_running: bool = False,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
) -> Tuple[str, str, Path]:
    """(표시용 명령 문자열, PowerShell 실행 스크립트, 작업 폴더)를 반환한다."""
    resolved_wd = work_dir if (work_dir and work_dir.is_dir()) else Path.home()
    exe = find_cli_executable(cli_id, which_fn=which_fn)
    if not exe:
        return "", "", resolved_wd

    safe_sid: Optional[str] = session_id.strip() if (session_id and is_valid_session_uuid(session_id)) else None
    session_id = safe_sid

    q_exe = _ps_quote(exe)
    header_title = f"[{cli_label}] {req_name}"
    ps_lines = [
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8",
        "[Console]::InputEncoding = [Text.Encoding]::UTF8",
        f"Write-Host {_ps_quote('=== 세션 이어받기: ' + header_title + ' ===')} -ForegroundColor Cyan",
    ]
    if is_running:
        ps_lines.append(
            f"Write-Host {_ps_quote('⚠ 주의: 이 작업은 아직 백그라운드에서 실행 중입니다. 동시 입력 시 작업이 꼬일 수 있습니다.')} -ForegroundColor Yellow"
        )

    if cli_id == "agy":
        if session_id:
            display_cmd = f"agy --resume {session_id}"
            ps_lines.append(f"Write-Host {_ps_quote('실행: ' + display_cmd)} -ForegroundColor DarkGray")
            ps_lines.append(f"& {q_exe} --resume {_ps_quote(session_id)}")
        else:
            display_cmd = "agy conversations list (세션 ID 선택 안내)"
            ps_lines.append(
                f"Write-Host {_ps_quote('이 작업의 세션 ID를 자동으로 찾지 못해 저장된 대화 목록을 표시합니다.')} -ForegroundColor Yellow"
            )
            ps_lines.append(f"& {q_exe} conversations list")
            ps_lines.append(
                f"Write-Host {_ps_quote('위 목록에서 ID를 확인한 뒤: agy --resume <ID>  (가장 최근 세션은 agy --continue)')} -ForegroundColor Green"
            )
    elif cli_id == "claude-code":
        if session_id:
            display_cmd = f"claude --resume {session_id}"
            ps_lines.append(f"Write-Host {_ps_quote('실행: ' + display_cmd)} -ForegroundColor DarkGray")
            ps_lines.append(f"& {q_exe} --resume {_ps_quote(session_id)}")
        else:
            display_cmd = "claude --resume"
            ps_lines.append(
                f"Write-Host {_ps_quote('세션 ID를 자동으로 찾지 못해 Claude Code 세션 선택 화면을 엽니다.')} -ForegroundColor Yellow"
            )
            ps_lines.append(f"& {q_exe} --resume")
    elif cli_id == "codex":
        if session_id:
            display_cmd = f"codex resume {session_id}"
            ps_lines.append(f"Write-Host {_ps_quote('실행: ' + display_cmd)} -ForegroundColor DarkGray")
            ps_lines.append(f"& {q_exe} resume {_ps_quote(session_id)}")
        else:
            display_cmd = "codex resume --last"
            ps_lines.append(
                f"Write-Host {_ps_quote('세션 ID를 자동으로 찾지 못해 가장 최근 Codex 세션을 이어받습니다.')} -ForegroundColor Yellow"
            )
            ps_lines.append(f"& {q_exe} resume --last")
    else:
        display_cmd = ""

    return display_cmd, "\n".join(ps_lines), resolved_wd


def launch_resume_terminal(
    cli_id: str,
    cli_label: str,
    req_name: str,
    work_dir: Path,
    session_id: Optional[str] = None,
    *,
    is_running: bool = False,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    spawn_fn: Optional[Callable[..., Any]] = None,
) -> Tuple[bool, str]:
    """사용자가 '세션 이어받기'를 눌렀을 때만 눈에 보이는 새 터미널 창을 열어 세션을 이어받는다."""
    display_cmd, ps_script, resolved_wd = build_resume_command(
        cli_id=cli_id,
        cli_label=cli_label,
        req_name=req_name,
        work_dir=work_dir,
        session_id=session_id,
        is_running=is_running,
        which_fn=which_fn,
    )
    if not display_cmd:
        if cli_id in RESUME_SUPPORTED_CLIS:
            return False, get_cli_missing_guidance(cli_id)
        return False, "이 항목은 CLI 세션 이어받기를 지원하지 않습니다."

    # wt.exe는 인자 안의 세미콜론(;)을 자체 명령 구분자로 해석하므로 Base64(-EncodedCommand)로 전달한다.
    tab_title = f"세션 이어받기 - {cli_label}".replace(";", " ")
    encoded_cmd = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    wt_exe = which_fn("wt.exe")
    ps_exe = which_fn("powershell.exe") or which_fn("powershell") or "powershell.exe"
    launcher = spawn_fn or subprocess.Popen

    try:
        if wt_exe:
            launcher(
                [
                    wt_exe,
                    "-w",
                    "new",
                    "new-tab",
                    "--title",
                    tab_title,
                    "-d",
                    str(resolved_wd),
                    ps_exe,
                    "-NoLogo",
                    "-NoExit",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-EncodedCommand",
                    encoded_cmd,
                ],
                cwd=str(resolved_wd),
            )
        else:
            launcher(
                [
                    ps_exe,
                    "-NoLogo",
                    "-NoExit",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-EncodedCommand",
                    encoded_cmd,
                ],
                cwd=str(resolved_wd),
                creationflags=CREATE_NEW_CONSOLE if sys.platform == "win32" else 0,
            )
        return True, display_cmd
    except OSError as exc:
        return False, f"이어받기 터미널을 열지 못했습니다: {exc}"


def _terminate_process_tree(pid: int, proc: Optional[subprocess.Popen[Any]] = None) -> None:
    """자식 프로세스까지 포함해 프로세스 트리를 확실하게 종료한다."""
    if sys.platform == "win32" and pid > 0:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                timeout=8,
                check=False,
            )
        except Exception:
            pass
    if proc is not None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass


@dataclass
class CliRunRecord:
    req_key: str
    req_path: str
    req_name: str
    cli_id: str
    cli_label: str
    cli_exe: str
    work_dir: str
    pid: int
    started_at: str
    started_dt: datetime = field(default_factory=datetime.now)
    state: str = "running"  # running | exited | stopped
    finished_at: str = ""
    exit_code: Optional[int] = None
    error_message: str = ""
    last_line: str = ""
    output_count: int = 0
    output_lines: List[str] = field(default_factory=list)
    session_id: Optional[str] = None
    prompt_file_hint: str = ""
    temp_dir: Optional[Path] = None
    prompt_file: Optional[Path] = None
    runner_file: Optional[Path] = None
    proc: Optional[subprocess.Popen[Any]] = None
    stop_requested: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "reqPath": self.req_path,
            "reqName": self.req_name,
            "cliId": self.cli_id,
            "cliLabel": self.cli_label,
            "workDir": self.work_dir,
            "pid": self.pid,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "state": self.state,
            "exitCode": self.exit_code,
            "errorMessage": self.error_message,
            "lastLine": self.last_line,
            "outputCount": self.output_count,
            "sessionId": self.session_id or "",
            "canResume": self.cli_id in RESUME_SUPPORTED_CLIS,
        }


class CliProcessManager:
    """요청별 백그라운드 CLI 자식 프로세스의 실행·실시간 출력 수집·세션 이어받기·중복 방지·중지·앱 종료 일괄 정리를 관리한다."""

    def __init__(
        self,
        on_log: Optional[Callable[[str], None]] = None,
        on_change: Optional[Callable[[CliRunRecord], None]] = None,
        on_output: Optional[Callable[[CliRunRecord], None]] = None,
        which_fn: Callable[[str], Optional[str]] = shutil.which,
        spawn_fn: Optional[Callable[..., Any]] = None,
        resume_spawn_fn: Optional[Callable[..., Any]] = None,
        agy_brain_dir: Optional[Path] = None,
        claude_projects_dir: Optional[Path] = None,
        codex_sessions_dir: Optional[Path] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._runs: Dict[str, CliRunRecord] = {}
        self._on_log = on_log or (lambda _msg: None)
        self._on_change = on_change or (lambda _rec: None)
        self._on_output = on_output or (lambda _rec: None)
        self._which_fn = which_fn
        self._spawn_fn = spawn_fn or subprocess.Popen
        self._resume_spawn_fn = resume_spawn_fn or subprocess.Popen
        self._agy_brain_dir = agy_brain_dir
        self._claude_projects_dir = claude_projects_dir
        self._codex_sessions_dir = codex_sessions_dir
        self._job_guard = _ProcessJobGuard()
        self._last_output_notify: float = 0.0

    def is_running(self, req_path: Path | str) -> bool:
        key = _normalize_req_key(req_path)
        with self._lock:
            rec = self._runs.get(key)
            return bool(rec and rec.state == "running")

    def running_count(self) -> int:
        with self._lock:
            return sum(1 for r in self._runs.values() if r.state == "running")

    def list_running(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [r.to_dict() for r in self._runs.values() if r.state == "running"]

    def get_run_info(self, req_path: Path | str) -> Optional[Dict[str, Any]]:
        key = _normalize_req_key(req_path)
        with self._lock:
            rec = self._runs.get(key)
            return rec.to_dict() if rec else None

    def get_run_output(self, req_path: Path | str) -> List[str]:
        key = _normalize_req_key(req_path)
        with self._lock:
            rec = self._runs.get(key)
            return list(rec.output_lines) if rec else []

    def _cleanup_temp_dir(self, rec: CliRunRecord) -> None:
        td = rec.temp_dir
        if td is None:
            return
        rec.temp_dir = None
        try:
            shutil.rmtree(td, ignore_errors=True)
        except Exception:
            pass

    def _prepare_temp_files(self, prompt_text: str) -> Tuple[Path, Path, Path]:
        temp_dir = Path(tempfile.mkdtemp(prefix="ltm_cli_"))
        prompt_file = temp_dir / "prompt.md"
        runner_file = temp_dir / "run_cli.ps1"
        prompt_file.write_text(prompt_text, encoding="utf-8", newline="\n")
        # Windows PowerShell 5.1이 한글 문자열을 깨짐 없이 파싱하도록 UTF-8 BOM으로 기록
        runner_file.write_text(_RUNNER_PS1_TEMPLATE, encoding="utf-8-sig", newline="\r\n")
        return temp_dir, prompt_file, runner_file

    def start(
        self,
        *,
        req: InboxRequest,
        queue_name: str,
        ui_work_dir: str,
        cfg: Dict[str, Any],
    ) -> Dict[str, Any]:
        key = _normalize_req_key(req.path)

        # 1. 중복 실행 방지
        with self._lock:
            existing = self._runs.get(key)
            if existing and existing.state == "running":
                return {
                    "ok": False,
                    "errorCode": "ALREADY_RUNNING",
                    "message": (
                        f"이미 이 요청을 {existing.cli_label}(PID {existing.pid})로 실행 중입니다. "
                        "중복 실행할 수 없습니다."
                    ),
                    "cliRun": existing.to_dict(),
                }

        # 2. 수신자(to:) 기반 CLI 선택
        target = resolve_cli_target(req.to_agent)
        if not target.supported:
            self._on_log(f"[CLI 미지원] {req.name} · to={req.to_agent or '(없음)'}")
            return {
                "ok": False,
                "errorCode": "UNSUPPORTED_TARGET",
                "message": target.reason,
                "cliTarget": target.to_dict(),
            }

        # 3. 작업 폴더 유효성 및 접근 가능 여부 검증
        work_dir, wd_err = resolve_and_validate_work_dir(req.work_folder, ui_work_dir, cfg)
        if work_dir is None:
            self._on_log(f"[CLI 경로 오류] {req.name} · {wd_err}")
            return {
                "ok": False,
                "errorCode": "INVALID_WORKDIR",
                "message": wd_err,
                "cliTarget": target.to_dict(),
            }

        # 4. CLI 설치 여부 확인
        cli_exe = find_cli_executable(target.cli_id, which_fn=self._which_fn)
        if not cli_exe:
            msg = get_cli_missing_guidance(target.cli_id)
            self._on_log(f"[CLI 미설치] {target.label} 미탐지 · GUI 시작 안내")
            return {
                "ok": False,
                "errorCode": "CLI_NOT_FOUND",
                "message": msg,
                "cliTarget": target.to_dict(),
            }

        vault_dir = Path(str(cfg.get("vault") or ""))
        prompt_text = build_cli_prompt(req, target.cli_id, queue_name, work_dir, vault_dir)
        temp_dir, prompt_file, runner_file = self._prepare_temp_files(prompt_text)

        title = f"[노트북 작업 관리] {target.label} - {req.name}"
        powershell_exe = self._which_fn("powershell.exe") or self._which_fn("powershell") or "powershell.exe"
        cmd = [
            powershell_exe,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(runner_file),
            "-CliPath",
            cli_exe,
            "-PromptFile",
            str(prompt_file),
            "-CliKind",
            target.cli_id,
            "-WorkDir",
            str(work_dir),
            "-VaultDir",
            str(vault_dir) if vault_dir.is_dir() else "",
            "-WindowTitle",
            title,
        ]

        # 5. cmd 창을 띄우지 않는 백그라운드 실행 (CREATE_NO_WINDOW + SW_HIDE + 파이프 수집)
        creation_flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
        startupinfo = _make_hidden_startupinfo()
        spawn_kwargs: Dict[str, Any] = {
            "cwd": str(work_dir),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "creationflags": creation_flags,
        }
        if startupinfo is not None:
            spawn_kwargs["startupinfo"] = startupinfo

        try:
            proc = self._spawn_fn(cmd, **spawn_kwargs)
        except Exception as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            msg = f"{target.label} 실행에 실패했습니다: {exc}. 'GUI로 시작' 버튼으로 진행할 수 있습니다."
            self._on_log(f"[CLI 실행 실패] {req.name} · {exc}")
            return {
                "ok": False,
                "errorCode": "SPAWN_FAILED",
                "message": msg,
                "cliTarget": target.to_dict(),
            }

        pid = int(getattr(proc, "pid", 0) or 0)
        if pid > 0:
            self._job_guard.assign(pid)

        now_dt = datetime.now()
        rec = CliRunRecord(
            req_key=key,
            req_path=str(req.path),
            req_name=req.name,
            cli_id=target.cli_id,
            cli_label=target.label,
            cli_exe=cli_exe,
            work_dir=str(work_dir),
            pid=pid,
            started_at=now_dt.strftime("%H:%M:%S"),
            started_dt=now_dt,
            state="running",
            prompt_file_hint=str(prompt_file),
            temp_dir=temp_dir,
            prompt_file=prompt_file,
            runner_file=runner_file,
            proc=proc,
        )
        with self._lock:
            self._runs[key] = rec

        self._on_log(
            f"[CLI 백그라운드 시작] {req.name} · {target.label} · PID={rec.pid} · 폴더={work_dir}"
        )

        # 출력 스트리밍 및 프로세스 종료 대기·정리용 단발 감시 스레드 (프로세스 종료 즉시 소멸)
        threading.Thread(target=self._wait_and_finalize, args=(rec,), daemon=True).start()

        return {
            "ok": True,
            "message": f"{target.label}를 백그라운드에서 시작했습니다 (PID {rec.pid}). 진행 상태는 아래 로그에 표시됩니다.",
            "cliTarget": target.to_dict(),
            "cliRun": rec.to_dict(),
            "workDir": str(work_dir),
        }

    def _consume_output(self, rec: CliRunRecord, stream: Any) -> None:
        """백그라운드 CLI의 stdout/stderr 스트림을 UTF-8 줄 단위로 읽어 앱 로그에 실시간 반영한다."""
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                if isinstance(raw, bytes):
                    text = raw.decode("utf-8", errors="replace")
                else:
                    text = str(raw)
                cleaned = _strip_ansi(text)
                if not cleaned:
                    continue
                with self._lock:
                    rec.output_lines.append(cleaned)
                    if len(rec.output_lines) > MAX_CLI_OUTPUT_LINES:
                        rec.output_lines = rec.output_lines[-MAX_CLI_OUTPUT_LINES:]
                    rec.last_line = cleaned
                    rec.output_count += 1
                self._on_log(f"[CLI:{rec.cli_id}] {cleaned}")

                now = time.monotonic()
                if now - self._last_output_notify >= 0.25:
                    self._last_output_notify = now
                    try:
                        self._on_output(rec)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _wait_and_finalize(self, rec: CliRunRecord) -> None:
        proc = rec.proc
        exit_code: Optional[int] = None
        if proc is not None:
            stream = getattr(proc, "stdout", None)
            if stream is not None:
                self._consume_output(rec, stream)
            try:
                exit_code = int(proc.wait())
            except Exception:
                exit_code = -1

        finished = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            rec.exit_code = exit_code
            rec.finished_at = finished
            if rec.stop_requested:
                rec.state = "stopped"
                rec.error_message = "사용자가 CLI 실행을 중지했습니다."
            else:
                rec.state = "exited"
                if exit_code is not None and exit_code != 0:
                    rec.error_message = (
                        f"{rec.cli_label}가 종료 코드 {exit_code}로 종료되었습니다. "
                        f"{get_cli_login_hint(rec.cli_id)} 'GUI로 시작'으로도 계속 진행할 수 있습니다."
                    )
            self._cleanup_temp_dir(rec)

        if rec.state == "stopped":
            self._on_log(f"[CLI 중지 완료] {rec.req_name} · {rec.cli_label} (종료 코드 {exit_code})")
        elif exit_code == 0:
            self._on_log(f"[CLI 종료] {rec.req_name} · {rec.cli_label} · 종료 코드 0")
        else:
            self._on_log(
                f"[CLI 오류 종료] {rec.req_name} · {rec.cli_label} · 종료 코드 {exit_code} · "
                f"{get_cli_login_hint(rec.cli_id)}"
            )

        self._resolve_record_session(rec)

        try:
            self._on_change(rec)
        except Exception:
            pass

    def _resolve_record_session(self, rec: CliRunRecord) -> Optional[str]:
        """실행 레코드에 대응하는 CLI 로컬 세션 ID를 탐색해 캐시한다."""
        with self._lock:
            if rec.session_id:
                return rec.session_id
            cli_id = rec.cli_id
            req_name = rec.req_name
            work_dir = Path(rec.work_dir) if rec.work_dir else None
            started_dt = rec.started_dt
            hint = rec.prompt_file_hint

        sid, matched_wd = resolve_cli_session_id(
            cli_id=cli_id,
            req_name=req_name,
            work_dir=work_dir,
            started_dt=started_dt,
            prompt_file_hint=hint,
            agy_brain_dir=self._agy_brain_dir,
            claude_projects_dir=self._claude_projects_dir,
            codex_sessions_dir=self._codex_sessions_dir,
        )
        if sid:
            with self._lock:
                rec.session_id = sid
                if matched_wd:
                    rec.work_dir = str(matched_wd)
        return sid

    def get_session_id(self, req_path: Path | str) -> str:
        """요청 경로에 매칭된 세션 ID를 반환한다(미탐지 시 1회 재탐색)."""
        key = _normalize_req_key(req_path)
        with self._lock:
            rec = self._runs.get(key)
        if not rec:
            return ""
        return self._resolve_record_session(rec) or ""

    def resume(
        self,
        req_path: Path | str,
        *,
        req_name: str,
        cli_id: str,
        work_dir: Path,
        session_id: Optional[str] = None,
        started_dt: Optional[datetime] = None,
        force_while_running: bool = False,
        stop_running_first: bool = False,
    ) -> Dict[str, Any]:
        """백그라운드 CLI 세션을 새 대화형 터미널에서 이어받는다(실행 중 충돌 방지 포함)."""
        target = resolve_cli_target(cli_id)
        if not target.supported:
            return {
                "ok": False,
                "errorCode": "UNSUPPORTED_TARGET",
                "message": "이 요청은 CLI 세션 이어받기를 지원하지 않습니다 (지원: agy · claude-code · codex).",
            }

        key = _normalize_req_key(req_path) if str(req_path or "").strip() else ""
        with self._lock:
            existing = self._runs.get(key) if key else None
            is_running = bool(existing and existing.state == "running")
            rec_sid = existing.session_id if existing else None
            rec_wd = Path(existing.work_dir) if (existing and existing.work_dir) else None
            rec_started = existing.started_dt if existing else None
            rec_hint = existing.prompt_file_hint if existing else ""

        raw_sid = (session_id or "").strip()
        if raw_sid and not is_valid_session_uuid(raw_sid):
            self._on_log(f"[세션 이어받기 차단] 유효하지 않은 세션 ID 형식 거부: {req_name}")
            return {
                "ok": False,
                "errorCode": "INVALID_SESSION_ID",
                "message": "세션 ID 형식이 올바르지 않습니다. UUID 형식(8-4-4-4-12)만 허용됩니다.",
            }

        resolved_wd = rec_wd if (rec_wd and rec_wd.is_dir()) else work_dir
        valid_rec_sid = rec_sid.strip() if (rec_sid and is_valid_session_uuid(rec_sid)) else ""
        resolved_sid = raw_sid or valid_rec_sid
        if not resolved_sid:
            found_sid, matched_wd = resolve_cli_session_id(
                cli_id=target.cli_id,
                req_name=req_name,
                work_dir=resolved_wd,
                started_dt=started_dt or rec_started,
                prompt_file_hint=rec_hint,
                agy_brain_dir=self._agy_brain_dir,
                claude_projects_dir=self._claude_projects_dir,
                codex_sessions_dir=self._codex_sessions_dir,
            )
            if found_sid:
                resolved_sid = found_sid
                if matched_wd and matched_wd.is_dir():
                    resolved_wd = matched_wd
                if existing is not None:
                    with self._lock:
                        existing.session_id = resolved_sid
                        existing.work_dir = str(resolved_wd)

        preview_cmd, _, _ = build_resume_command(
            cli_id=target.cli_id,
            cli_label=target.label,
            req_name=req_name,
            work_dir=resolved_wd,
            session_id=resolved_sid or None,
            is_running=is_running,
            which_fn=self._which_fn,
        )
        if not preview_cmd:
            msg = get_cli_missing_guidance(target.cli_id)
            self._on_log(f"[세션 이어받기 실패] {req_name} · {target.label} 미탐지")
            return {
                "ok": False,
                "errorCode": "CLI_NOT_FOUND",
                "message": msg,
            }

        stopped_before = False
        if is_running:
            if stop_running_first:
                self.stop(req_path)
                stopped_before = True
                is_running = False
                # 종료 직후 세션 파일이 방금 기록되었을 수 있으므로 1회 재탐색
                if not resolved_sid and existing is not None:
                    resolved_sid = self._resolve_record_session(existing) or ""
            elif not force_while_running:
                return {
                    "ok": False,
                    "errorCode": "RUNNING_CONFLICT",
                    "isRunning": True,
                    "cliId": target.cli_id,
                    "cliLabel": target.label,
                    "displayCmd": preview_cmd,
                    "sessionId": resolved_sid,
                    "message": (
                        "이 작업은 현재 백그라운드에서 실행 중입니다. "
                        "같은 세션을 동시에 이어받으면 작업 내용이나 파일 수정이 꼬일 수 있습니다."
                    ),
                }

        ok, cmd_or_err = launch_resume_terminal(
            cli_id=target.cli_id,
            cli_label=target.label,
            req_name=req_name,
            work_dir=resolved_wd,
            session_id=resolved_sid or None,
            is_running=is_running,
            which_fn=self._which_fn,
            spawn_fn=self._resume_spawn_fn,
        )
        if not ok:
            self._on_log(f"[세션 이어받기 오류] {req_name} · {cmd_or_err}")
            return {
                "ok": False,
                "errorCode": "RESUME_LAUNCH_FAILED",
                "message": cmd_or_err,
            }

        self._on_log(
            f"[CLI 세션 이어받기] {req_name} · {target.label} · {cmd_or_err}"
            + (" (백그라운드 중지 후 이어받기)" if stopped_before else "")
            + (" (실행 중 동시 이어받기 주의)" if is_running else "")
        )
        return {
            "ok": True,
            "cliId": target.cli_id,
            "cliLabel": target.label,
            "displayCmd": cmd_or_err,
            "sessionId": resolved_sid,
            "workDir": str(resolved_wd),
            "stoppedBeforeResume": stopped_before,
            "message": (
                f"백그라운드 CLI를 중지하고 새 터미널에서 세션을 이어받았습니다: {cmd_or_err}"
                if stopped_before
                else f"새 터미널에서 세션을 이어받았습니다: {cmd_or_err}"
            ),
        }

    def stop(self, req_path: Path | str) -> Dict[str, Any]:
        """실행 중인 특정 요청의 CLI 자식 프로세스를 즉시 종료한다."""
        key = _normalize_req_key(req_path)
        with self._lock:
            rec = self._runs.get(key)
            if not rec or rec.state != "running":
                return {
                    "ok": False,
                    "message": "현재 이 요청으로 실행 중인 CLI 프로세스가 없습니다.",
                }
            rec.stop_requested = True
            pid = rec.pid
            proc = rec.proc

        self._on_log(f"[CLI 중지 요청] {rec.req_name} · {rec.cli_label} (PID {pid})")
        _terminate_process_tree(pid, proc)
        with self._lock:
            if rec.state == "running":
                rec.state = "stopped"
                rec.finished_at = datetime.now().strftime("%H:%M:%S")
                rec.error_message = "사용자가 CLI 실행을 중지했습니다."
            self._cleanup_temp_dir(rec)
            payload = rec.to_dict()

        return {
            "ok": True,
            "message": f"{rec.cli_label} 실행을 중지했습니다.",
            "cliRun": payload,
        }

    def terminate_all(self) -> int:
        """앱 종료 시 실행 중인 모든 CLI 자식 프로세스와 임시 파일을 정리한다."""
        with self._lock:
            targets = [r for r in self._runs.values() if r.state == "running"]
            for rec in targets:
                rec.stop_requested = True

        for rec in targets:
            _terminate_process_tree(rec.pid, rec.proc)
            with self._lock:
                rec.state = "stopped"
                rec.finished_at = datetime.now().strftime("%H:%M:%S")
                self._cleanup_temp_dir(rec)

        # 혹시 남은 임시 디렉터리도 모두 정리하고 Job Object를 닫아 잔여 프로세스를 완전히 차단
        with self._lock:
            for rec in self._runs.values():
                self._cleanup_temp_dir(rec)
        self._job_guard.close()

        return len(targets)
