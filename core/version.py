# -*- coding: utf-8 -*-
"""앱 버전 및 GitHub 배포 메타데이터의 단일 원본(Single Source of Truth)."""

from __future__ import annotations

APP_VERSION = "2.3.0"
APP_TAG = f"v{APP_VERSION}"
APP_RELEASE_TITLE = f"Laptop Task Manager {APP_TAG}"

GITHUB_OWNER = "Jungur1"
GITHUB_REPO = "laptop-task-manager"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
GITHUB_RELEASES_URL = f"{GITHUB_REPO_URL}/releases"
GITHUB_LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"

PACKAGE_ZIP_NAME = f"laptop-task-manager-{APP_TAG}.zip"
