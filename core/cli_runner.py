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

import ctypes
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

$ext = [System.IO.Path]::GetExtension($CliPath).ToLowerInvariant()
$useFileRef = ($ext -eq ".cmd" -or $ext -eq ".bat" -or $promptText.Length -gt 8000)
if ($useFileRef) {
    $argPrompt = "Read the UTF-8 Korean instruction file at $PromptFile and follow every requirement."
} else {
    $argPrompt = $promptText
}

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

$exitCode = 0
try {
    if ($CliKind -eq "agy") {
        if ($addVault) {
            & $CliPath --add-dir $VaultDir -p $argPrompt 2>&1 | ForEach-Object { "$_" }
        } else {
            & $CliPath -p $argPrompt 2>&1 | ForEach-Object { "$_" }
        }
    } elseif ($CliKind -eq "claude-code") {
        if ($addVault) {
            & $CliPath --add-dir $VaultDir -p $argPrompt 2>&1 | ForEach-Object { "$_" }
        } else {
            & $CliPath -p $argPrompt 2>&1 | ForEach-Object { "$_" }
        }
    } elseif ($CliKind -eq "codex") {
        & $CliPath exec $argPrompt 2>&1 | ForEach-Object { "$_" }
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
    state: str = "running"  # running | exited | stopped
    finished_at: str = ""
    exit_code: Optional[int] = None
    error_message: str = ""
    last_line: str = ""
    output_count: int = 0
    output_lines: List[str] = field(default_factory=list)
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
        }


class CliProcessManager:
    """요청별 백그라운드 CLI 자식 프로세스의 실행·실시간 출력 수집·중복 방지·중지·앱 종료 일괄 정리를 관리한다."""

    def __init__(
        self,
        on_log: Optional[Callable[[str], None]] = None,
        on_change: Optional[Callable[[CliRunRecord], None]] = None,
        on_output: Optional[Callable[[CliRunRecord], None]] = None,
        which_fn: Callable[[str], Optional[str]] = shutil.which,
        spawn_fn: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._runs: Dict[str, CliRunRecord] = {}
        self._on_log = on_log or (lambda _msg: None)
        self._on_change = on_change or (lambda _rec: None)
        self._on_output = on_output or (lambda _rec: None)
        self._which_fn = which_fn
        self._spawn_fn = spawn_fn or subprocess.Popen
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

        rec = CliRunRecord(
            req_key=key,
            req_path=str(req.path),
            req_name=req.name,
            cli_id=target.cli_id,
            cli_label=target.label,
            cli_exe=cli_exe,
            work_dir=str(work_dir),
            pid=pid,
            started_at=datetime.now().strftime("%H:%M:%S"),
            state="running",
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

        try:
            self._on_change(rec)
        except Exception:
            pass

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
