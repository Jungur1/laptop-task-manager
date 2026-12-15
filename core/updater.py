# -*- coding: utf-8 -*-
"""GitHub Releases 공개 API 기반 앱 내 업데이트 확인 및 자동 업데이트 모듈.

설계 원칙:
- GitHub 인증 토큰 없이 공개 Releases API만 읽는다.
- 요청함·볼트 내용 등 로컬 데이터는 절대 외부로 전송하지 않는다.
- 상시 백그라운드 폴링이나 사용자 동의 없는 자동 설치를 하지 않는다.
- 업데이트 알림에서 사용자가 '업데이트' 버튼을 누른 경우에만 GitHub 릴리스 패키지를
  내려받아 SHA-256 무결성을 검증하고, config.json·data/를 보존한 채 교체한 뒤
  새 버전으로 자동 재시작한다.
- 다운로드·검증·교체 어느 단계에서든 실패하면 기존 버전과 사용자 데이터를 유지하고
  복구 안내를 제공한다.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .version import (
    APP_VERSION,
    GITHUB_LATEST_RELEASE_API,
    GITHUB_RELEASES_URL,
    GITHUB_REPO_URL,
)

SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)$")
SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
SHA256_NOTES_RE = re.compile(r"SHA-?256\s*[:：]\s*`?([0-9a-fA-F]{64})`?", re.IGNORECASE)
DEFAULT_TIMEOUT_SEC = 5.0
DOWNLOAD_TIMEOUT_SEC = 30.0
ALLOWED_OPEN_PREFIXES = (
    "https://github.com/",
    "https://objects.githubusercontent.com/",
    "https://release-assets.githubusercontent.com/",
    "https://api.github.com/",
)
LOCAL_TEST_PREFIXES = (
    "http://127.0.0.1:",
    "http://localhost:",
)
PRESERVE_ENTRY_NAMES = ("config.json", "data")
UPDATE_RESULT_FILENAME = "update_result.json"

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


class UpdateError(Exception):
    """자동 업데이트 단계별 오류(복구 안내 포함)."""

    def __init__(self, code: str, message: str, recovery: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recovery = recovery or default_recovery_guide(code)


def default_recovery_guide(error_code: str) -> str:
    """실패 유형별 복구 안내 문구를 반환한다."""
    if error_code in {"SHA256_MISMATCH", "SHA256_MISSING"}:
        return (
            "기존 버전과 설정(config.json)·데이터(data/)는 변경되지 않았습니다. "
            "잠시 후 다시 시도하거나 GitHub 릴리스 페이지에서 패키지와 SHA-256 값을 직접 확인한 뒤 수동 교체하세요."
        )
    if error_code in {"NETWORK_ERROR", "TIMEOUT", "DOWNLOAD_FAILED"}:
        return (
            "기존 버전은 그대로 유지되었습니다. 인터넷 연결을 확인한 뒤 '다시 시도'를 누르거나 "
            "GitHub 릴리스 페이지에서 수동으로 내려받아 교체하세요."
        )
    if error_code == "SOURCE_MODE_UNSUPPORTED":
        return (
            "Python 소스 실행 모드에서는 자동 파일 교체를 수행하지 않습니다. "
            "git pull로 갱신하거나 GitHub 릴리스에서 패키징된 EXE 버전을 내려받으세요."
        )
    return (
        "기존 버전과 설정(config.json)·데이터(data/)는 안전하게 유지되었습니다. "
        "다시 시도하거나 GitHub 릴리스 페이지에서 최신 .zip을 내려받아 수동 교체할 수 있습니다."
    )


def parse_semver(version_str: str) -> Optional[Tuple[int, int, int]]:
    """엄격한 의미 버전(major.minor.patch, 선택적 앞 v)만 파싱한다.

    사전 릴리스 접미사(-alpha, -beta 등)나 비표준 문자열은 None을 반환해
    잘못된 업데이트 알림을 방지한다.
    """
    raw = str(version_str or "").strip()
    m = SEMVER_RE.match(raw)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def compare_semver(current_version: str, latest_version: str) -> Optional[int]:
    """current_version과 latest_version을 비교한다.

    반환값:
    - 1: latest_version > current_version (새 버전 있음)
    - 0: latest_version == current_version (최신)
    - -1: latest_version < current_version (현재가 더 높음)
    - None: 둘 중 하나라도 올바른 semver 형식이 아님
    """
    cur = parse_semver(current_version)
    lat = parse_semver(latest_version)
    if cur is None or lat is None:
        return None
    if lat > cur:
        return 1
    if lat < cur:
        return -1
    return 0


def _format_published_date(raw_iso: str) -> str:
    raw = str(raw_iso or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return raw[:10] if len(raw) >= 10 else raw


def _extract_digest_sha256(asset: Dict[str, Any]) -> str:
    """GitHub Releases asset의 digest 필드('sha256:<hex>')에서 64자리 hex를 추출한다."""
    digest = str(asset.get("digest") or "").strip()
    if digest.lower().startswith("sha256:"):
        candidate = digest.split(":", 1)[1].strip()
        if SHA256_HEX_RE.match(candidate):
            return candidate.lower()
    return ""


def parse_sha256_text(text: str, asset_name: str = "") -> str:
    """SHA256SUMS.txt 또는 .sha256 파일 텍스트에서 대상 파일의 SHA-256 해시를 추출한다."""
    target_lower = str(asset_name or "").strip().lower()
    fallback_hash = ""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    for ln in lines:
        parts = ln.split()
        if not parts:
            continue
        candidate = parts[0].strip().lower()
        if not SHA256_HEX_RE.match(candidate):
            continue
        if len(parts) == 1:
            if not fallback_hash:
                fallback_hash = candidate
            continue
        fname = parts[-1].lstrip("*").strip()
        fname_base = Path(fname).name.lower()
        if target_lower and (fname.lower() == target_lower or fname_base == target_lower):
            return candidate
        if not fallback_hash:
            fallback_hash = candidate
    return fallback_hash


def extract_sha256_from_notes(notes: str, asset_name: str = "") -> str:
    """릴리스 노트 본문에 기재된 SHA-256 해시를 추출한다."""
    text = str(notes or "")
    if not text:
        return ""
    if asset_name:
        # 파일명이 같은 줄이나 바로 앞 줄에 있는 경우 우선 매칭
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if asset_name.lower() in line.lower():
                window = "\n".join(lines[max(0, idx - 1) : min(len(lines), idx + 3)])
                m = SHA256_NOTES_RE.search(window)
                if m:
                    return m.group(1).lower()
    m = SHA256_NOTES_RE.search(text)
    if m:
        return m.group(1).lower()
    return ""


def _pick_download_asset(release: Dict[str, Any]) -> Tuple[str, str, int, str, str]:
    """릴리스 자산 중 .zip 패키지 주소·파일명·크기·SHA-256 및 체크섬 자산 URL을 선택한다."""
    assets = release.get("assets")
    checksum_url = ""
    if isinstance(assets, list):
        zip_assets = [
            a
            for a in assets
            if isinstance(a, dict)
            and str(a.get("name", "")).lower().endswith(".zip")
            and str(a.get("browser_download_url", "")).startswith("https://")
        ]
        checksum_assets = [
            a
            for a in assets
            if isinstance(a, dict)
            and (
                str(a.get("name", "")).lower().endswith(".sha256")
                or str(a.get("name", "")).lower() in {"sha256sums.txt", "sha256sums", "checksums.txt"}
            )
            and str(a.get("browser_download_url", "")).startswith("https://")
        ]
        if checksum_assets:
            checksum_url = str(checksum_assets[0].get("browser_download_url", "")).strip()
        if zip_assets:
            first = zip_assets[0]
            asset_name = str(first.get("name", "")).strip()
            for ca in checksum_assets:
                cname = str(ca.get("name", "")).lower()
                if asset_name and asset_name.lower() in cname:
                    checksum_url = str(ca.get("browser_download_url", "")).strip()
                    break
            try:
                asset_size = int(first.get("size") or 0)
            except Exception:
                asset_size = 0
            asset_sha = _extract_digest_sha256(first)
            if not asset_sha:
                asset_sha = extract_sha256_from_notes(str(release.get("body") or ""), asset_name)
            return (
                str(first.get("browser_download_url", "")).strip(),
                asset_name,
                asset_size,
                asset_sha,
                checksum_url,
            )
    html_url = str(release.get("html_url", "")).strip()
    if html_url.startswith("https://"):
        return (html_url, "", 0, "", checksum_url)
    return (GITHUB_RELEASES_URL, "", 0, "", checksum_url)


def parse_release_payload(
    payload: Any,
    current_version: str = APP_VERSION,
    checked_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """GitHub Releases API 응답 JSON을 해석해 표준 업데이트 결과 dict를 반환한다."""
    now = checked_at or datetime.now()
    checked_at_str = now.strftime("%Y-%m-%d %H:%M")
    checked_date_str = now.strftime("%Y-%m-%d")

    release: Optional[Dict[str, Any]] = None
    if isinstance(payload, list):
        # 리스트 응답이 들어온 경우 draft·prerelease를 제외하고 첫 안정 릴리스 선택
        for item in payload:
            if not isinstance(item, dict):
                continue
            if item.get("draft") or item.get("prerelease"):
                continue
            release = item
            break
        if release is None:
            return _error_result(
                current_version=current_version,
                error_code="NO_STABLE_RELEASE",
                error_message="안정 릴리스(정식 버전)가 아직 게시되지 않았습니다.",
                checked_at=now,
            )
    elif isinstance(payload, dict):
        if payload.get("draft") or payload.get("prerelease"):
            return _error_result(
                current_version=current_version,
                error_code="PRERELEASE_OR_DRAFT",
                error_message="사전 릴리스 또는 초안은 최신 업데이트 대상으로 취급하지 않습니다.",
                checked_at=now,
            )
        release = payload
    else:
        return _error_result(
            current_version=current_version,
            error_code="INVALID_RESPONSE",
            error_message="GitHub 릴리스 응답 형식이 올바르지 않습니다.",
            checked_at=now,
        )

    tag_name = str(release.get("tag_name") or "").strip()
    parsed_latest = parse_semver(tag_name)
    if parsed_latest is None:
        return _error_result(
            current_version=current_version,
            error_code="INVALID_VERSION",
            error_message=f"릴리스 버전 형식({tag_name or '없음'})을 해석할 수 없습니다.",
            checked_at=now,
        )

    latest_version = f"{parsed_latest[0]}.{parsed_latest[1]}.{parsed_latest[2]}"
    cmp_val = compare_semver(current_version, latest_version)
    if cmp_val is None:
        return _error_result(
            current_version=current_version,
            error_code="INVALID_CURRENT_VERSION",
            error_message="현재 앱 버전 형식이 올바르지 않습니다.",
            checked_at=now,
        )

    has_update = cmp_val > 0
    release_name = str(release.get("name") or "").strip() or f"v{latest_version}"
    published_raw = str(release.get("published_at") or release.get("created_at") or "").strip()
    published_date = _format_published_date(published_raw)
    release_notes = str(release.get("body") or "").strip()
    release_url = str(release.get("html_url") or "").strip()
    if not release_url.startswith("https://"):
        release_url = GITHUB_RELEASES_URL
    download_url, asset_name, asset_size, asset_sha256, checksum_url = _pick_download_asset(release)

    return {
        "ok": True,
        "status": "update_available" if has_update else "up_to_date",
        "hasUpdate": has_update,
        "currentVersion": current_version,
        "latestVersion": latest_version,
        "latestTag": tag_name if tag_name.startswith(("v", "V")) else f"v{latest_version}",
        "releaseName": release_name,
        "publishedAt": published_date,
        "publishedAtRaw": published_raw,
        "releaseNotes": release_notes,
        "releaseUrl": release_url,
        "downloadUrl": download_url,
        "assetName": asset_name,
        "assetSize": asset_size,
        "assetSha256": asset_sha256,
        "checksumUrl": checksum_url,
        "repoUrl": GITHUB_REPO_URL,
        "checkedAt": checked_at_str,
        "checkedDate": checked_date_str,
        "fromCache": False,
        "errorCode": "",
        "errorMessage": "",
    }


def _error_result(
    current_version: str,
    error_code: str,
    error_message: str,
    checked_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = checked_at or datetime.now()
    return {
        "ok": False,
        "status": "error",
        "hasUpdate": False,
        "currentVersion": current_version,
        "latestVersion": "",
        "latestTag": "",
        "releaseName": "",
        "publishedAt": "",
        "publishedAtRaw": "",
        "releaseNotes": "",
        "releaseUrl": GITHUB_RELEASES_URL,
        "downloadUrl": GITHUB_RELEASES_URL,
        "assetName": "",
        "assetSize": 0,
        "assetSha256": "",
        "checksumUrl": "",
        "repoUrl": GITHUB_REPO_URL,
        "checkedAt": now.strftime("%Y-%m-%d %H:%M"),
        "checkedDate": now.strftime("%Y-%m-%d"),
        "fromCache": False,
        "errorCode": error_code,
        "errorMessage": error_message,
    }


def is_cache_valid_for_today(
    cache: Any,
    current_version: str = APP_VERSION,
    today: Optional[str] = None,
) -> bool:
    """같은 날(로컬 날짜 기준)에 현재 버전으로 정상 조회한 캐시가 있는지 판정한다."""
    if not isinstance(cache, dict):
        return False
    today_str = today or datetime.now().strftime("%Y-%m-%d")
    if str(cache.get("checkedDate", "")) != today_str:
        return False
    if str(cache.get("status", "")) not in {"up_to_date", "update_available"}:
        return False
    if str(cache.get("currentVersion", "")) != current_version:
        return False
    if parse_semver(str(cache.get("latestVersion", ""))) is None:
        return False
    return True


def build_cached_result(
    cache: Dict[str, Any],
    current_version: str = APP_VERSION,
) -> Dict[str, Any]:
    """저장된 캐시 dict를 현재 버전 기준으로 재계산해 UI 응답 형태로 반환한다."""
    latest_ver = str(cache.get("latestVersion", "")).strip()
    cmp_val = compare_semver(current_version, latest_ver)
    has_update = bool(cmp_val is not None and cmp_val > 0)
    try:
        asset_size = int(cache.get("assetSize") or 0)
    except Exception:
        asset_size = 0
    return {
        "ok": True,
        "status": "update_available" if has_update else "up_to_date",
        "hasUpdate": has_update,
        "currentVersion": current_version,
        "latestVersion": latest_ver,
        "latestTag": str(cache.get("latestTag") or (f"v{latest_ver}" if latest_ver else "")),
        "releaseName": str(cache.get("releaseName") or ""),
        "publishedAt": str(cache.get("publishedAt") or ""),
        "publishedAtRaw": str(cache.get("publishedAtRaw") or ""),
        "releaseNotes": str(cache.get("releaseNotes") or ""),
        "releaseUrl": str(cache.get("releaseUrl") or GITHUB_RELEASES_URL),
        "downloadUrl": str(cache.get("downloadUrl") or GITHUB_RELEASES_URL),
        "assetName": str(cache.get("assetName") or ""),
        "assetSize": asset_size,
        "assetSha256": str(cache.get("assetSha256") or ""),
        "checksumUrl": str(cache.get("checksumUrl") or ""),
        "repoUrl": GITHUB_REPO_URL,
        "checkedAt": str(cache.get("checkedAt") or ""),
        "checkedDate": str(cache.get("checkedDate") or ""),
        "fromCache": True,
        "errorCode": "",
        "errorMessage": "",
    }


def sanitize_update_cache(raw: Any) -> Dict[str, Any]:
    """config.json에 저장할 업데이트 확인 캐시에서 허용 필드만 남긴다."""
    if not isinstance(raw, dict):
        return {}
    allowed_keys = (
        "status",
        "hasUpdate",
        "currentVersion",
        "latestVersion",
        "latestTag",
        "releaseName",
        "publishedAt",
        "publishedAtRaw",
        "releaseNotes",
        "releaseUrl",
        "downloadUrl",
        "assetName",
        "assetSize",
        "assetSha256",
        "checksumUrl",
        "checkedAt",
        "checkedDate",
        "errorCode",
        "errorMessage",
    )
    out: Dict[str, Any] = {}
    for k in allowed_keys:
        if k in raw:
            val = raw[k]
            if k == "releaseNotes" and isinstance(val, str) and len(val) > 8000:
                val = val[:8000] + "\n..."
            out[k] = val
    return out


def is_safe_update_url(url: str, allow_local_http: bool = False) -> bool:
    """업데이트 링크가 허용된 GitHub HTTPS 주소인지 검증한다."""
    cleaned = str(url or "").strip()
    if any(cleaned.startswith(prefix) for prefix in ALLOWED_OPEN_PREFIXES):
        return True
    if allow_local_http and any(cleaned.startswith(prefix) for prefix in LOCAL_TEST_PREFIXES):
        return True
    return False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """리다이렉트 대상 URL도 허용된 GitHub HTTPS 도메인인지 검증한다."""

    def __init__(self, allow_local_http: bool = False) -> None:
        super().__init__()
        self._allow_local_http = allow_local_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_safe_update_url(newurl, allow_local_http=self._allow_local_http):
            raise urllib.error.URLError(f"허용되지 않은 리다이렉트 주소: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_latest_release(
    api_url: str = GITHUB_LATEST_RELEASE_API,
    current_version: str = APP_VERSION,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    fetcher: Optional[Callable[[str, float], Tuple[int, str, Dict[str, str]]]] = None,
    checked_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """공개 GitHub Releases API에서 최신 릴리스 정보를 조회한다(토큰 미사용)."""
    now = checked_at or datetime.now()
    try:
        if fetcher is not None:
            status_code, body_text, headers = fetcher(api_url, timeout_sec)
        else:
            req = urllib.request.Request(
                api_url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"LaptopTaskManager/{current_version}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                status_code = int(getattr(resp, "status", 200))
                body_text = resp.read().decode("utf-8", errors="replace")
                headers = {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        hdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        if code == 404:
            return _error_result(
                current_version=current_version,
                error_code="NO_RELEASE",
                error_message="게시된 GitHub 릴리스가 아직 없습니다.",
                checked_at=now,
            )
        if code == 403 and hdrs.get("x-ratelimit-remaining") == "0":
            return _error_result(
                current_version=current_version,
                error_code="RATE_LIMITED",
                error_message="GitHub API 요청 제한(Rate Limit)에 도달했습니다. 잠시 후 다시 시도하세요.",
                checked_at=now,
            )
        if code == 429:
            return _error_result(
                current_version=current_version,
                error_code="RATE_LIMITED",
                error_message="GitHub API 요청이 너무 많습니다. 잠시 후 다시 시도하세요.",
                checked_at=now,
            )
        return _error_result(
            current_version=current_version,
            error_code=f"HTTP_{code}",
            error_message=f"GitHub 응답 오류 (HTTP {code})",
            checked_at=now,
        )
    except (TimeoutError, socket.timeout):
        return _error_result(
            current_version=current_version,
            error_code="TIMEOUT",
            error_message="업데이트 서버 응답 시간이 초과되었습니다.",
            checked_at=now,
        )
    except urllib.error.URLError:
        return _error_result(
            current_version=current_version,
            error_code="NETWORK_ERROR",
            error_message="네트워크에 연결할 수 없습니다. 인터넷 연결을 확인하세요.",
            checked_at=now,
        )
    except Exception as exc:
        return _error_result(
            current_version=current_version,
            error_code="UNKNOWN_ERROR",
            error_message=f"업데이트 확인 중 오류: {exc}",
            checked_at=now,
        )

    if status_code == 404:
        return _error_result(
            current_version=current_version,
            error_code="NO_RELEASE",
            error_message="게시된 GitHub 릴리스가 아직 없습니다.",
            checked_at=now,
        )
    if status_code in (403, 429):
        return _error_result(
            current_version=current_version,
            error_code="RATE_LIMITED",
            error_message="GitHub API 요청 제한에 도달했습니다. 잠시 후 다시 시도하세요.",
            checked_at=now,
        )
    if status_code < 200 or status_code >= 300:
        return _error_result(
            current_version=current_version,
            error_code=f"HTTP_{status_code}",
            error_message=f"GitHub 응답 오류 (HTTP {status_code})",
            checked_at=now,
        )

    try:
        payload = json.loads(body_text)
    except Exception:
        return _error_result(
            current_version=current_version,
            error_code="INVALID_JSON",
            error_message="GitHub 릴리스 응답을 JSON으로 해석할 수 없습니다.",
            checked_at=now,
        )

    return parse_release_payload(payload, current_version=current_version, checked_at=now)


# ---------- 자동 업데이트 다운로드 · SHA-256 검증 · 안전한 교체 ----------


def compute_sha256(path: Path) -> str:
    """파일의 SHA-256 해시(소문자 64자리 hex)를 계산한다."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def download_file_with_progress(
    url: str,
    dest_path: Path,
    *,
    expected_size: int = 0,
    timeout_sec: float = DOWNLOAD_TIMEOUT_SEC,
    on_progress: Optional[Callable[[int, int], None]] = None,
    allow_local_http: bool = False,
    current_version: str = APP_VERSION,
) -> Tuple[int, str]:
    """허용된 URL에서 파일을 내려받으며 진행률과 SHA-256을 함께 계산한다."""
    if not is_safe_update_url(url, allow_local_http=allow_local_http):
        raise UpdateError("INVALID_URL", f"허용되지 않은 다운로드 주소입니다: {url}")

    opener = urllib.request.build_opener(_SafeRedirectHandler(allow_local_http=allow_local_http))
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"LaptopTaskManager/{current_version}",
            "Accept": "application/octet-stream, */*",
        },
        method="GET",
    )
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    downloaded = 0
    total = max(0, int(expected_size or 0))
    last_cb_bytes = 0

    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            status = int(getattr(resp, "status", 200))
            if status < 200 or status >= 300:
                raise UpdateError("DOWNLOAD_FAILED", f"패키지 다운로드 실패 (HTTP {status})")
            cl = resp.headers.get("Content-Length")
            if cl and str(cl).isdigit():
                total = int(cl)
            with dest_path.open("wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
                    downloaded += len(chunk)
                    if on_progress and (downloaded - last_cb_bytes >= 131072 or (total > 0 and downloaded >= total)):
                        last_cb_bytes = downloaded
                        on_progress(downloaded, total)
    except UpdateError:
        raise
    except (TimeoutError, socket.timeout) as exc:
        raise UpdateError("TIMEOUT", f"다운로드 시간이 초과되었습니다: {exc}") from exc
    except urllib.error.HTTPError as exc:
        raise UpdateError("DOWNLOAD_FAILED", f"패키지 다운로드 오류 (HTTP {exc.code})") from exc
    except urllib.error.URLError as exc:
        raise UpdateError("NETWORK_ERROR", f"다운로드 중 네트워크 오류: {exc.reason}") from exc
    except Exception as exc:
        raise UpdateError("DOWNLOAD_FAILED", f"패키지 다운로드 중 오류: {exc}") from exc

    if downloaded <= 0:
        raise UpdateError("DOWNLOAD_FAILED", "다운로드된 패키지 파일이 비어 있습니다.")

    if on_progress:
        on_progress(downloaded, total or downloaded)
    return downloaded, h.hexdigest().lower()


def resolve_expected_sha256(
    update_info: Dict[str, Any],
    *,
    timeout_sec: float = 15.0,
    allow_local_http: bool = False,
    current_version: str = APP_VERSION,
) -> Tuple[str, str]:
    """릴리스 정보에서 기대 SHA-256 값과 출처('github_digest'|'checksum_asset'|'release_notes')를 구한다."""
    direct = str(update_info.get("assetSha256") or "").strip().lower()
    if SHA256_HEX_RE.match(direct):
        return direct, "github_digest"

    asset_name = str(update_info.get("assetName") or "").strip()
    checksum_url = str(update_info.get("checksumUrl") or "").strip()
    if checksum_url and is_safe_update_url(checksum_url, allow_local_http=allow_local_http):
        try:
            opener = urllib.request.build_opener(_SafeRedirectHandler(allow_local_http=allow_local_http))
            req = urllib.request.Request(
                checksum_url,
                headers={"User-Agent": f"LaptopTaskManager/{current_version}"},
                method="GET",
            )
            with opener.open(req, timeout=timeout_sec) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            parsed = parse_sha256_text(text, asset_name=asset_name)
            if parsed:
                return parsed, "checksum_asset"
        except Exception:
            pass

    from_notes = extract_sha256_from_notes(str(update_info.get("releaseNotes") or ""), asset_name=asset_name)
    if from_notes:
        return from_notes, "release_notes"

    return "", ""


def extract_and_validate_zip(zip_path: Path, extract_dir: Path) -> Path:
    """ZIP 무결성·경로 탈출(Zip Slip)을 검증하고 압축을 해제한 뒤 페이로드 루트를 반환한다."""
    extract_dir.mkdir(parents=True, exist_ok=True)
    extract_resolved = extract_dir.resolve()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise UpdateError("CORRUPT_ZIP", f"압축 파일이 손상되었습니다({bad}).")
            for info in zf.infolist():
                member_path = (extract_resolved / info.filename).resolve()
                if not (member_path == extract_resolved or extract_resolved in member_path.parents):
                    raise UpdateError("UNSAFE_ZIP_PATH", f"허용되지 않은 압축 경로가 포함되어 있습니다: {info.filename}")
            zf.extractall(extract_resolved)
    except UpdateError:
        raise
    except zipfile.BadZipFile as exc:
        raise UpdateError("CORRUPT_ZIP", f"유효한 ZIP 파일이 아닙니다: {exc}") from exc
    except Exception as exc:
        raise UpdateError("EXTRACT_FAILED", f"압축 해제 중 오류: {exc}") from exc

    # 페이로드 루트 탐지 (LaptopTaskManager/LaptopTaskManager.exe 또는 최상위 LaptopTaskManager.exe)
    payload_root: Optional[Path] = None
    candidates = [
        extract_resolved / "LaptopTaskManager",
        extract_resolved,
    ]
    for cand in candidates:
        if (cand / "LaptopTaskManager.exe").is_file():
            payload_root = cand
            break
    if payload_root is None:
        subdirs = [p for p in extract_resolved.iterdir() if p.is_dir()]
        if len(subdirs) == 1 and (subdirs[0] / "LaptopTaskManager.exe").is_file():
            payload_root = subdirs[0]

    if payload_root is None:
        raise UpdateError(
            "INVALID_PACKAGE",
            "다운로드한 패키지 안에서 LaptopTaskManager.exe를 찾을 수 없습니다.",
        )

    # 안전장치: 페이로드에 사용자 설정/데이터가 섞여 있더라도 절대 덮어쓰지 않도록 제거
    for preserve in PRESERVE_ENTRY_NAMES:
        for item in list(payload_root.iterdir()):
            if item.name.lower() == preserve.lower():
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    try:
                        item.unlink()
                    except Exception:
                        pass

    return payload_root


def _ps_quote(value: str) -> str:
    """PowerShell 단일 따옴표 문자열 리터럴로 안전하게 이스케이프한다."""
    return "'" + str(value).replace("'", "''") + "'"


def build_apply_script(
    *,
    old_pid: int,
    install_dir: Path,
    payload_dir: Path,
    staging_dir: Path,
    from_version: str,
    to_version: str,
    sha256: str,
    restart_after: bool = True,
    restart_args: Optional[List[str]] = None,
    wait_timeout_sec: int = 25,
) -> str:
    """앱 종료 대기 → 백업 → config.json·data/ 보존 교체 → 실패 시 자동 롤백 → 재시작 PowerShell 스크립트를 생성한다."""
    args_literal = "@(" + ", ".join(_ps_quote(a) for a in (restart_args or [])) + ")"
    restart_flag = "$true" if restart_after else "$false"

    return f"""# -*- coding: utf-8 -*-
$ErrorActionPreference = 'Stop'

$OldPid = {int(old_pid)}
$InstallDir = {_ps_quote(str(install_dir.resolve()))}
$PayloadDir = {_ps_quote(str(payload_dir.resolve()))}
$StagingDir = {_ps_quote(str(staging_dir.resolve()))}
$BackupDir = Join-Path $StagingDir 'backup'
$DataDir = Join-Path $InstallDir 'data'
$LogPath = Join-Path $DataDir 'update.log'
$ResultPath = Join-Path $DataDir {_ps_quote(UPDATE_RESULT_FILENAME)}
$ExePath = Join-Path $InstallDir 'LaptopTaskManager.exe'
$FromVersion = {_ps_quote(from_version)}
$ToVersion = {_ps_quote(to_version)}
$ExpectedSha = {_ps_quote(sha256)}
$RestartAfter = {restart_flag}
$RestartArgs = {args_literal}
$WaitTimeoutSec = {int(max(3, wait_timeout_sec))}
$PreserveNames = @('config.json', 'data')

if (-not (Test-Path -LiteralPath $DataDir)) {{
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}}

function Write-UpdateLog([string]$Msg) {{
    $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
    try {{
        Add-Content -LiteralPath $LogPath -Value "[$ts] $Msg" -Encoding UTF8
    }} catch {{}}
}}

function Write-ResultJson([hashtable]$Obj) {{
    try {{
        $json = $Obj | ConvertTo-Json -Depth 4
        [System.IO.File]::WriteAllText($ResultPath, $json, [System.Text.UTF8Encoding]::new($false))
    }} catch {{
        Write-UpdateLog "결과 파일 기록 실패: $_"
    }}
}}

function Is-Preserved([string]$Name) {{
    return ($PreserveNames -contains $Name.ToLowerInvariant())
}}

function Remove-WithRetry([string]$TargetPath) {{
    for ($i = 0; $i -lt 15; $i++) {{
        if (-not (Test-Path -LiteralPath $TargetPath)) {{ return }}
        try {{
            Remove-Item -LiteralPath $TargetPath -Recurse -Force -ErrorAction Stop
            return
        }} catch {{
            Start-Sleep -Milliseconds 300
        }}
    }}
    Remove-Item -LiteralPath $TargetPath -Recurse -Force -ErrorAction Stop
}}

function Launch-App() {{
    if (-not $RestartAfter) {{ return }}
    if (-not (Test-Path -LiteralPath $ExePath)) {{ return }}
    try {{
        if ($RestartArgs.Count -gt 0) {{
            Start-Process -FilePath $ExePath -ArgumentList $RestartArgs -WorkingDirectory $InstallDir
        }} else {{
            Start-Process -FilePath $ExePath -WorkingDirectory $InstallDir
        }}
        Write-UpdateLog "앱 재시작 실행 완료: $ExePath"
    }} catch {{
        Write-UpdateLog "앱 재시작 실패: $_"
    }}
}}

Write-UpdateLog "자동 업데이트 시작: v$FromVersion -> v$ToVersion (PID=$OldPid, SHA256=$ExpectedSha)"

# 1. 기존 프로세스 종료 대기
if ($OldPid -gt 0) {{
    $deadline = (Get-Date).AddSeconds($WaitTimeoutSec)
    while ((Get-Date) -lt $deadline) {{
        $proc = Get-Process -Id $OldPid -ErrorAction SilentlyContinue
        if (-not $proc) {{ break }}
        Start-Sleep -Milliseconds 250
    }}
    $stillRunning = Get-Process -Id $OldPid -ErrorAction SilentlyContinue
    if ($stillRunning) {{
        $errMsg = "기존 앱 프로세스(PID $OldPid)가 ${{WaitTimeoutSec}}초 안에 종료되지 않아 교체를 중단했습니다."
        Write-UpdateLog $errMsg
        Write-ResultJson @{{
            status = 'failed'
            errorCode = 'PROCESS_EXIT_TIMEOUT'
            errorMessage = $errMsg
            fromVersion = $FromVersion
            toVersion = $ToVersion
            rolledBack = $true
            recoveryGuide = '실행 중인 노트북 작업 관리 창을 모두 닫은 뒤 다시 시도하거나 GitHub 릴리스에서 수동 교체하세요.'
            updatedAt = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
        }}
        exit 1
    }}
}}

# 파일 핸들 해제 여유 시간
Start-Sleep -Milliseconds 400

# 2. 기존 파일 백업 (config.json, data/ 제외)
$backupReady = $false
try {{
    New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
    Get-ChildItem -LiteralPath $InstallDir -Force | ForEach-Object {{
        if (-not (Is-Preserved $_.Name)) {{
            Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $BackupDir $_.Name) -Recurse -Force -ErrorAction Stop
        }}
    }}
    $backupReady = $true
    Write-UpdateLog "기존 버전 백업 완료 (config.json·data/ 제외)"

    # 3. 기존 파일 정리 후 새 버전 복사 (config.json, data/ 절대 건드리지 않음)
    Get-ChildItem -LiteralPath $InstallDir -Force | ForEach-Object {{
        if (-not (Is-Preserved $_.Name)) {{
            Remove-WithRetry $_.FullName
        }}
    }}

    Get-ChildItem -LiteralPath $PayloadDir -Force | ForEach-Object {{
        if (-not (Is-Preserved $_.Name)) {{
            Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $InstallDir $_.Name) -Recurse -Force -ErrorAction Stop
        }}
    }}

    if (-not (Test-Path -LiteralPath $ExePath)) {{
        throw "교체 후 LaptopTaskManager.exe가 확인되지 않았습니다."
    }}

    Write-UpdateLog "새 버전 v$ToVersion 파일 교체 완료"
    Write-ResultJson @{{
        status = 'success'
        fromVersion = $FromVersion
        toVersion = $ToVersion
        sha256 = $ExpectedSha
        updatedAt = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }}

    Launch-App

    # 임시 페이로드·백업 정리 (실행 중인 스크립트 자체는 %TEMP%에 남아 OS가 추후 정리)
    try {{ Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue }} catch {{}}
    try {{ Remove-Item -LiteralPath $PayloadDir -Recurse -Force -ErrorAction SilentlyContinue }} catch {{}}
    exit 0
}} catch {{
    $errText = $_.Exception.Message
    Write-UpdateLog "교체 실패: $errText"
    $rolledBack = $false
    if ($backupReady -and (Test-Path -LiteralPath $BackupDir)) {{
        try {{
            Write-UpdateLog "기존 버전 자동 롤백 시작"
            Get-ChildItem -LiteralPath $InstallDir -Force | ForEach-Object {{
                if (-not (Is-Preserved $_.Name)) {{
                    try {{ Remove-WithRetry $_.FullName }} catch {{}}
                }}
            }}
            Get-ChildItem -LiteralPath $BackupDir -Force | ForEach-Object {{
                if (-not (Is-Preserved $_.Name)) {{
                    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $InstallDir $_.Name) -Recurse -Force -ErrorAction Stop
                }}
            }}
            $rolledBack = $true
            Write-UpdateLog "기존 버전 자동 롤백 완료"
        }} catch {{
            Write-UpdateLog "롤백 중 추가 오류: $_"
        }}
    }}
    Write-ResultJson @{{
        status = 'failed'
        errorCode = 'APPLY_FAILED'
        errorMessage = "파일 교체 중 오류가 발생했습니다: $errText"
        fromVersion = $FromVersion
        toVersion = $ToVersion
        rolledBack = $rolledBack
        recoveryGuide = '기존 버전과 설정(config.json)·데이터(data/)를 복구했습니다. 다른 프로그램이 설치 폴더를 사용 중인지 확인한 뒤 다시 시도하거나 GitHub 릴리스에서 수동 교체하세요.'
        updatedAt = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }}
    Launch-App
    exit 1
}}
"""


def launch_apply_script(script_path: Path) -> subprocess.Popen:
    """콘솔 창 없이 백그라운드로 교체 스크립트를 실행한다."""
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(script_path),
    ]
    creationflags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )


def read_and_consume_update_result(data_dir: Path) -> Optional[Dict[str, Any]]:
    """직전 자동 업데이트 결과 파일(data/update_result.json)을 1회 읽고 정리한다."""
    result_path = data_dir / UPDATE_RESULT_FILENAME
    if not result_path.is_file():
        return None
    try:
        raw = json.loads(result_path.read_text(encoding="utf-8-sig"))
    except Exception:
        raw = None
    try:
        result_path.unlink()
    except Exception:
        pass
    return raw if isinstance(raw, dict) else None


def prepare_and_apply_update(
    update_info: Dict[str, Any],
    *,
    install_dir: Path,
    current_version: str = APP_VERSION,
    current_pid: Optional[int] = None,
    is_frozen: Optional[bool] = None,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    allow_local_http: bool = False,
    restart_after: bool = True,
    restart_args: Optional[List[str]] = None,
    launch_helper: bool = True,
    staging_root: Optional[Path] = None,
    wait_timeout_sec: int = 25,
) -> Dict[str, Any]:
    """새 버전 다운로드 → SHA-256 검증 → 압축 해제 → 교체 스크립트 실행까지 일괄 수행한다.

    실패 시 install_dir를 전혀 건드리지 않고 staging 디렉터리를 정리한 뒤
    errorCode·errorMessage·recoveryGuide를 반환한다.
    """
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    pid = os.getpid() if current_pid is None else int(current_pid)
    target_version = str(update_info.get("latestVersion") or "").strip()
    download_url = str(update_info.get("downloadUrl") or "").strip()
    asset_name = str(update_info.get("assetName") or f"laptop-task-manager-v{target_version}.zip").strip()
    asset_size = int(update_info.get("assetSize") or 0)

    def _emit(
        stage: str,
        percent: int,
        message: str,
        *,
        downloaded_bytes: int = 0,
        total_bytes: int = 0,
        sha256: str = "",
        sha256_verified: bool = False,
        error_code: str = "",
        error_message: str = "",
        recovery_guide: str = "",
    ) -> Dict[str, Any]:
        payload = {
            "active": stage in {"preparing", "downloading", "verifying", "extracting", "applying", "restarting"},
            "stage": stage,
            "percent": max(0, min(100, int(percent))),
            "message": message,
            "fromVersion": current_version,
            "toVersion": target_version,
            "assetName": asset_name,
            "downloadedBytes": int(downloaded_bytes),
            "totalBytes": int(total_bytes),
            "sha256": sha256,
            "sha256Verified": bool(sha256_verified),
            "errorCode": error_code,
            "errorMessage": error_message,
            "recoveryGuide": recovery_guide,
        }
        if on_progress:
            on_progress(payload)
        return payload

    staging_dir: Optional[Path] = None
    try:
        if not frozen:
            raise UpdateError(
                "SOURCE_MODE_UNSUPPORTED",
                "현재 Python 소스 코드로 실행 중이므로 자동 파일 교체를 지원하지 않습니다.",
            )
        if not target_version or parse_semver(target_version) is None:
            raise UpdateError("INVALID_VERSION", "업데이트할 대상 버전 정보가 올바르지 않습니다.")
        if not download_url or not asset_name.lower().endswith(".zip"):
            raise UpdateError("NO_ZIP_ASSET", "릴리스에서 다운로드할 .zip 패키지를 찾지 못했습니다.")
        if not is_safe_update_url(download_url, allow_local_http=allow_local_http):
            raise UpdateError("INVALID_URL", f"허용되지 않은 다운로드 주소입니다: {download_url}")

        _emit("preparing", 2, f"v{target_version} 업데이트 준비 중...")

        base_tmp = Path(staging_root) if staging_root else Path(tempfile.gettempdir())
        base_tmp.mkdir(parents=True, exist_ok=True)
        staging_dir = Path(tempfile.mkdtemp(prefix=f"ltm_update_{target_version}_", dir=str(base_tmp)))
        zip_path = staging_dir / asset_name
        extract_dir = staging_dir / "extracted"

        # 1. 다운로드 (5% ~ 65%)
        def _dl_progress(done: int, total: int) -> None:
            if total > 0:
                pct = 5 + int(min(1.0, done / total) * 60)
                mb_done = done / (1024 * 1024)
                mb_tot = total / (1024 * 1024)
                msg = f"새 버전 다운로드 중... ({mb_done:.1f} / {mb_tot:.1f} MB)"
            else:
                pct = 35
                mb_done = done / (1024 * 1024)
                msg = f"새 버전 다운로드 중... ({mb_done:.1f} MB)"
            _emit("downloading", pct, msg, downloaded_bytes=done, total_bytes=total)

        _emit("downloading", 5, f"{asset_name} 다운로드를 시작합니다...", total_bytes=asset_size)
        dl_bytes, actual_sha = download_file_with_progress(
            download_url,
            zip_path,
            expected_size=asset_size,
            on_progress=_dl_progress,
            allow_local_http=allow_local_http,
            current_version=current_version,
        )

        # 2. SHA-256 무결성 검증 (70% ~ 78%)
        _emit(
            "verifying",
            72,
            "SHA-256 무결성을 검증하는 중...",
            downloaded_bytes=dl_bytes,
            total_bytes=dl_bytes,
            sha256=actual_sha,
        )
        expected_sha, sha_source = resolve_expected_sha256(
            update_info,
            allow_local_http=allow_local_http,
            current_version=current_version,
        )
        if not expected_sha:
            raise UpdateError(
                "SHA256_MISSING",
                "GitHub 릴리스에서 기대 SHA-256 체크섬을 확인할 수 없어 업데이트를 중단했습니다.",
            )
        if not hmac.compare_digest(actual_sha.lower(), expected_sha.lower()):
            raise UpdateError(
                "SHA256_MISMATCH",
                f"SHA-256 무결성 검증에 실패했습니다(기대: {expected_sha[:12]}..., 실제: {actual_sha[:12]}...).",
            )

        _emit(
            "extracting",
            80,
            "SHA-256 검증 통과 · 패키지 압축을 해제하는 중...",
            downloaded_bytes=dl_bytes,
            total_bytes=dl_bytes,
            sha256=actual_sha,
            sha256_verified=True,
        )

        # 3. 압축 해제 및 패키지 검증 (80% ~ 90%)
        payload_dir = extract_and_validate_zip(zip_path, extract_dir)
        # ZIP 파일은 이미 검증·압축 해제되었으므로 용량 절약을 위해 삭제
        try:
            zip_path.unlink()
        except Exception:
            pass

        # 4. 교체 스크립트 작성 및 실행 (92% ~ 100%)
        _emit(
            "applying",
            92,
            "config.json·data/ 보존 교체 스크립트를 준비하는 중...",
            downloaded_bytes=dl_bytes,
            total_bytes=dl_bytes,
            sha256=actual_sha,
            sha256_verified=True,
        )
        script_text = build_apply_script(
            old_pid=pid,
            install_dir=install_dir,
            payload_dir=payload_dir,
            staging_dir=staging_dir,
            from_version=current_version,
            to_version=target_version,
            sha256=actual_sha,
            restart_after=restart_after,
            restart_args=restart_args,
            wait_timeout_sec=wait_timeout_sec,
        )
        script_path = staging_dir / "apply_update.ps1"
        script_path.write_text(script_text, encoding="utf-8-sig")

        if launch_helper:
            launch_apply_script(script_path)

        final_state = _emit(
            "restarting",
            100,
            f"v{target_version} 교체 준비 완료 · 잠시 후 새 버전으로 자동 재시작합니다...",
            downloaded_bytes=dl_bytes,
            total_bytes=dl_bytes,
            sha256=actual_sha,
            sha256_verified=True,
        )
        return {
            "ok": True,
            **final_state,
            "sha256Source": sha_source,
            "scriptPath": str(script_path),
            "stagingDir": str(staging_dir),
            "payloadDir": str(payload_dir),
        }
    except UpdateError as exc:
        if staging_dir and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        err_state = _emit(
            "error",
            0,
            exc.message,
            error_code=exc.code,
            error_message=exc.message,
            recovery_guide=exc.recovery,
        )
        return {"ok": False, **err_state}
    except Exception as exc:
        if staging_dir and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        guide = default_recovery_guide("UNKNOWN_ERROR")
        err_state = _emit(
            "error",
            0,
            f"자동 업데이트 중 예기치 않은 오류: {exc}",
            error_code="UNKNOWN_ERROR",
            error_message=str(exc),
            recovery_guide=guide,
        )
        return {"ok": False, **err_state}
