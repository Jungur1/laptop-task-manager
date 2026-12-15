# -*- coding: utf-8 -*-
"""LaptopTaskManager.exe 스모크 테스트, 패키징, 무결성·버전·SHA-256 검증 및 반응성 벤치마크."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.version import APP_VERSION, PACKAGE_ZIP_NAME  # noqa: E402

DIST_DIR = ROOT / "dist" / "LaptopTaskManager"
EXE_PATH = DIST_DIR / "LaptopTaskManager.exe"
DEFAULT_ZIP_PATH = ROOT / "dist" / PACKAGE_ZIP_NAME


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="LaptopTaskManager 패키징 및 무결성 검증")
    parser.add_argument(
        "--copy-to",
        default=os.environ.get("LTM_DEPLOY_DIR", ""),
        help="선택: 빌드된 ZIP과 README.md를 추가 복사할 배포 폴더 경로",
    )
    parser.add_argument(
        "--bench-inbox",
        default=os.environ.get("LTM_BENCH_INBOX", ""),
        help="선택: 반응성 벤치마크에 사용할 요청함 폴더 경로",
    )
    args = parser.parse_args()

    # 1. Smoke test built EXE
    t0 = time.perf_counter()
    proc = subprocess.run([str(EXE_PATH), "--smoke-test"], capture_output=True, text=True, timeout=30)
    smoke_ms = (time.perf_counter() - t0) * 1000
    print(f"EXE_SMOKE: rc={proc.returncode} ms={smoke_ms:.1f}")
    if proc.returncode != 0:
        print("STDERR:", proc.stderr)
        return 1

    # 2. Verify 0 lingering processes
    ps = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "(Get-Process LaptopTaskManager -ErrorAction SilentlyContinue | Measure-Object).Count",
        ],
        capture_output=True,
        text=True,
    )
    print("LINGERING_PROCS:", ps.stdout.strip() or "0")

    # 3. Verify Windows EXE version metadata matches core.version.APP_VERSION
    vi = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            f'(Get-Item "{EXE_PATH}").VersionInfo | Select-Object ProductName,FileDescription,FileVersion,ProductVersion | ConvertTo-Json -Compress',
        ],
        capture_output=True,
        text=True,
    )
    vi_raw = vi.stdout.strip()
    print("VERSION_INFO:", vi_raw)
    try:
        vi_obj = json.loads(vi_raw)
        if str(vi_obj.get("ProductVersion", "")).strip() != APP_VERSION:
            print(f"VERSION_MISMATCH: exe={vi_obj.get('ProductVersion')} expected={APP_VERSION}")
            return 4
    except Exception as exc:
        print("VERSION_PARSE_ERROR:", exc)
        return 4

    # 4. Copy helper files into dist
    for fname in ("config.example.json", "시작메뉴_바탕화면_바로가기_생성.ps1", "README.md"):
        shutil.copy2(ROOT / fname, DIST_DIR / fname)

    # 5. Package zip into dist/
    zip_path = DEFAULT_ZIP_PATH
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    forbidden = {"config.json", "webview_profile", "history.json"}
    file_cnt = 0
    uncompressed = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(DIST_DIR.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(DIST_DIR)
            if any(part in forbidden for part in rel.parts) or rel.parts[0] == "data":
                continue
            arcname = Path("LaptopTaskManager") / rel
            zf.write(p, arcname.as_posix())
            file_cnt += 1
            uncompressed += p.stat().st_size

    # 6. Verify zip integrity, no secrets, no pythonnet/.NET leftovers, and native DLLs present
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        names = zf.namelist()
        leaked = [
            n
            for n in names
            if any(f in n.lower() for f in ("config.json", "webview_profile", ".env", "token", "secret", "history.json"))
        ]
        dotnet_leftovers = [
            n
            for n in names
            if any(k in n.lower() for k in ("pythonnet", "python.runtime.dll", "clr_loader", "winforms"))
        ]
        has_native_wv = any(n.lower().endswith("/webview.dll") for n in names)
        has_loader = any(n.lower().endswith("/webview2loader.dll") for n in names)
        has_msvcp = any(n.lower().endswith("/msvcp140.dll") for n in names)

    zip_sha256 = sha256_file(zip_path)
    sha_file = zip_path.parent / "SHA256SUMS.txt"
    sha_file.write_text(f"{zip_sha256}  {zip_path.name}\n", encoding="utf-8")
    print(
        f"ZIP_OK: file={zip_path.name} testzip={bad} files={file_cnt} "
        f"zip_mb={zip_path.stat().st_size / 1024 / 1024:.2f} "
        f"raw_mb={uncompressed / 1024 / 1024:.2f} leaked={len(leaked)} "
        f"dotnet_leftovers={len(dotnet_leftovers)} "
        f"native_dlls=(webview={has_native_wv},loader={has_loader},msvcp140={has_msvcp}) "
        f"sha256={zip_sha256}"
    )
    if bad is not None or leaked or dotnet_leftovers or not (has_native_wv and has_loader):
        print("ZIP_VERIFY_FAILED:", bad, leaked, dotnet_leftovers)
        return 2

    # 6.2 Optional copy to secondary deployment folder (e.g. Google Drive)
    if args.copy_to:
        copy_dir = Path(args.copy_to)
        copy_dir.mkdir(parents=True, exist_ok=True)
        dst_zip = copy_dir / zip_path.name
        shutil.copy2(zip_path, dst_zip)
        shutil.copy2(sha_file, copy_dir / sha_file.name)
        shutil.copy2(ROOT / "README.md", copy_dir / "README.md")
        dst_sha = sha256_file(dst_zip)
        print(f"COPY_OK: dst={dst_zip} sha256={dst_sha} match={dst_sha == zip_sha256}")
        if dst_sha != zip_sha256:
            print("COPY_SHA_MISMATCH")
            return 5

    # 6.5. MOTW (Zone.Identifier) clean-laptop simulation test
    with tempfile.TemporaryDirectory(prefix="ltm_motw_verify_") as motw_tmp:
        motw_dir = Path(motw_tmp) / "LaptopTaskManager"
        shutil.copytree(DIST_DIR, motw_dir)
        stamped = 0
        for bin_file in motw_dir.rglob("*"):
            if bin_file.is_file() and bin_file.suffix.lower() in {".exe", ".dll", ".pyd"}:
                with open(f"{bin_file}:Zone.Identifier", "w", encoding="ascii") as zf_ads:
                    zf_ads.write("[ZoneTransfer]\r\nZoneId=3\r\n")
                stamped += 1
        t_motw = time.perf_counter()
        motw_proc = subprocess.run(
            [str(motw_dir / "LaptopTaskManager.exe"), "--smoke-test"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        motw_ms = (time.perf_counter() - t_motw) * 1000
        print(f"MOTW_SMOKE: rc={motw_proc.returncode} stamped_bins={stamped} ms={motw_ms:.1f}")
        if motw_proc.returncode != 0:
            print("MOTW_STDERR:", motw_proc.stderr)
            return 3

    # 7. Optional inbox responsiveness benchmark
    if args.bench_inbox and Path(args.bench_inbox).is_dir():
        from core.api import DashboardAPI
        from core.inbox import clear_inbox_cache

        api = DashboardAPI()
        api.cfg["inbox"] = args.bench_inbox
        api.cfg["vault"] = str(Path(args.bench_inbox).parent)
        clear_inbox_cache()
        t1 = time.perf_counter()
        s_cold = api.get_state("all_recent", include_body=False, force_reload=True)
        cold_ms = (time.perf_counter() - t1) * 1000

        t2 = time.perf_counter()
        s_warm = api.get_state("all_recent", include_body=False, force_reload=False)
        warm_ms = (time.perf_counter() - t2) * 1000

        t3 = time.perf_counter()
        api.start_refresh_async("laptop_pending", force_reload=False)
        async_ms = (time.perf_counter() - t3) * 1000
        time.sleep(0.25)

        ipc_kb = len(json.dumps(s_warm, ensure_ascii=False).encode("utf-8")) / 1024
        print(
            f"BENCH: ok={s_cold['ok']} reqs={len(s_cold['requests'])} "
            f"cold_ms={cold_ms:.1f} warm_ms={warm_ms:.1f} async_ms={async_ms:.2f} "
            f"ipc_kb={ipc_kb:.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
