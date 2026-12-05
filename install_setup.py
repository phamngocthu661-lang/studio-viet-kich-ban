# -*- coding: utf-8 -*-
"""
Trình cài đặt thư viện tự động cho STUDIO_VIET_KICH_BAN (Nhật Drama + Ông Già Mexico PADRE MX V5.2).
Hỗ trợ --dry-run để kiểm tra môi trường không thay đổi gói pip.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DIR = Path(__file__).resolve().parent
PYTHON_EXE = sys.executable


def _run_pip(args: list[str], desc: str = "") -> bool:
    if desc:
        print(f"\n>>> {desc}")
    cmd = [PYTHON_EXE, "-m", "pip", *args]
    print("    Lệnh:", " ".join(cmd))
    res = subprocess.run(cmd)
    return res.returncode == 0


def _check_module(mod_name: str) -> bool:
    res = subprocess.run(
        [PYTHON_EXE, "-c", f"import {mod_name}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return res.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Cài đặt môi trường Studio Viết Kịch Bản Tổng Hợp")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ kiểm tra cấu trúc và trạng thái thư viện")
    args = parser.parse_args()

    print("================================================================================")
    print("  [STUDIO VIẾT KỊCH BẢN TỔNG HỢP] CÀI ĐẶT TỰ ĐỘNG CHO MÁY MỚI")
    print(f"  Python : {PYTHON_EXE}")
    print(f"  Thư mục: {ROOT_DIR}")
    print("================================================================================")

    req_file = ROOT_DIR / "requirements.txt"
    if not req_file.is_file():
        print("❌ Thiếu file requirements.txt!")
        return 1

    critical_mods = ("fastapi", "uvicorn", "websockets", "pydantic", "requests", "cryptography", "PIL")
    missing = [m for m in critical_mods if not _check_module(m)]

    if args.dry_run:
        print(f"[DRY-RUN] Thiếu thư viện: {missing}")
        return 0

    try:
        (ROOT_DIR / "python_path.txt").write_text(PYTHON_EXE.strip(), encoding="utf-8")
        (ROOT_DIR / ".setup_done").write_text("ok", encoding="utf-8")
        local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        cfg_dir = local_app / "StudioTongHop"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "writer_python_path.txt").write_text(PYTHON_EXE.strip(), encoding="utf-8")
    except Exception:
        pass

    print("\n[BƯỚC 1/2] Nâng cấp pip & cài đặt thư viện Studio Viết Kịch Bản...")
    subprocess.run([PYTHON_EXE, "-m", "ensurepip", "--upgrade"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _run_pip(["install", "--upgrade", "pip", "setuptools", "wheel"], "Đang nâng cấp pip, setuptools, wheel...")

    ok_req = _run_pip(
        ["install", "--prefer-binary", "--upgrade-strategy", "only-if-needed", "-r", str(req_file)],
        "Đang cài đặt các gói từ requirements.txt...",
    )
    if not ok_req:
        for line in req_file.read_text(encoding="utf-8").splitlines():
            pkg = line.strip()
            if pkg and not pkg.startswith("#"):
                _run_pip(["install", "--prefer-binary", "--upgrade-strategy", "only-if-needed", pkg])

    print("\n[BƯỚC 2/2] Kiểm tra lại thư viện lõi...")
    pkg_map = {
        "PIL": "Pillow",
        "yt_dlp": "yt-dlp",
    }
    for mod in critical_mods:
        if not _check_module(mod):
            _run_pip(["install", "--prefer-binary", pkg_map.get(mod, mod)])

    still_missing = [m for m in critical_mods if not _check_module(m)]
    if still_missing:
        print(f"❌ Vẫn thiếu thư viện: {still_missing}. Vui lòng kiểm tra kết nối mạng!")
        return 1

    print("\n================================================================================")
    print("  ✅ [HOÀN TẤT 100%] STUDIO VIẾT KỊCH BẢN TỔNG HỢP ĐÃ SẴN SÀNG!")
    print("  👉 Mở bằng Studio_Viet_Kich_Ban.exe hoặc Chay_Viet_Kich_Ban_Tong_Hop.bat")
    print("================================================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
