# -*- coding: utf-8 -*-
"""GitHub Releases 공개 API 기반 앱 내 업데이트 확인 모듈.

설계 원칙:
- GitHub 인증 토큰 없이 공개 Releases API만 읽는다.
- 요청함·볼트 내용 등 로컬 데이터는 절대 외부로 전송하지 않는다.
- 상시 백그라운드 폴링이나 자동 파일 덮어쓰기(자동 설치)를 하지 않는다.
- 앱 시작 시 1회(같은 날 캐시 재사용, 설정으로 비활성화 가능)와
  사용자가 '업데이트 확인' 버튼을 눌렀을 때만 비동기로 조회한다.
"""

from __future__ import annotations

import json
import re
import socket
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Callable, Dict, Optional, Tuple

from .version import (
    APP_VERSION,
    GITHUB_LATEST_RELEASE_API,
    GITHUB_RELEASES_URL,
    GITHUB_REPO_URL,
)

SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)$")
DEFAULT_TIMEOUT_SEC = 5.0
ALLOWED_OPEN_PREFIXES = (
    "https://github.com/",
    "https://objects.githubusercontent.com/",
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


def _pick_download_asset(release: Dict[str, Any]) -> Tuple[str, str]:
    """릴리스 자산 중 .zip 패키지 다운로드 주소와 파일명을 우선 선택한다."""
    assets = release.get("assets")
    if isinstance(assets, list):
        zip_assets = [
            a
            for a in assets
            if isinstance(a, dict)
            and str(a.get("name", "")).lower().endswith(".zip")
            and str(a.get("browser_download_url", "")).startswith("https://")
        ]
        if zip_assets:
            first = zip_assets[0]
            return (
                str(first.get("browser_download_url", "")),
                str(first.get("name", "")),
            )
    html_url = str(release.get("html_url", "")).strip()
    if html_url.startswith("https://"):
        return (html_url, "")
    return (GITHUB_RELEASES_URL, "")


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
    download_url, asset_name = _pick_download_asset(release)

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


def is_safe_update_url(url: str) -> bool:
    """브라우저로 열 업데이트 링크가 허용된 GitHub HTTPS 주소인지 검증한다."""
    cleaned = str(url or "").strip()
    return any(cleaned.startswith(prefix) for prefix in ALLOWED_OPEN_PREFIXES)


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
