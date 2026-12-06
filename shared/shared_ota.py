# -*- coding: utf-8 -*-
"""
Hệ thống OTA dùng chung & xác thực chữ ký Ed25519 cho cả 2 ứng dụng:
- D:\\STUDIO_VIET_KICH_BAN (cổng 8900, repo studio-viet-kich-ban)
- D:\\STUDIO_RENDER_TONG_HOP (cổng 8899, repo studio-render-tong-hop)

Đảm bảo:
1. Chỉ giải nén/cài đặt gói từ GitHub khi đã xác thực 100% chữ ký Ed25519 + SHA256.
2. Bảo vệ tuyệt đối mọi dữ liệu người dùng, cấu hình cục bộ, license, AI models & symlink/junction.
3. Có bản sao lưu tạm thời (atomic backup) và tự động khôi phục (rollback) nếu lỗi ghi file.
4. Hỗ trợ chạy trực tiếp dưới dạng CLI cho Cap_Nhat_Nhanh.bat & Cap_Nhat_Ca_2_App.bat:
   python -B -I shared/shared_ota.py verify --package <pkg> --root <root> [--repo <repo>]
   python -B -I shared/shared_ota.py install --package <pkg> --root <root> [--repo <repo>] [--skip-root]
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import importlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

OTA_PUBLIC_KEY_B64 = "0wbsjrjklWxjt2GTCZAcKT9W9jrNvoxuIWqG5dK7fe8="
MANIFEST_FILENAME = "update_manifest.json"
SIGNATURE_FILENAME = "update_manifest.sig"

APP_DEFAULT_META: Dict[str, Dict[str, Any]] = {
    "STUDIO_VIET_KICH_BAN": {
        "app": "STUDIO_VIET_KICH_BAN",
        "version": "V2.1.2-UNIFIED",
        "build_number": 212,
        "repo": "phamngocthu661-lang/studio-viet-kich-ban",
        "branch": "main",
        "port": 8900,
        "launcher": "Chay_Viet_Kich_Ban_Tong_Hop.bat",
        "ui_profile": "Studio_Viet_Kich_Ban_Tong_Hop_UI",
        "changelog": "Gộp 2 kênh Viết Kịch Bản Nhật & Mexico + Khóa bản quyền dùng chung + OTA ký Ed25519.",
    },
    "STUDIO_RENDER_TONG_HOP": {
        "app": "STUDIO_RENDER_TONG_HOP",
        "version": "V3.1.2-UNIFIED",
        "build_number": 312,
        "repo": "phamngocthu661-lang/studio-render-tong-hop",
        "branch": "main",
        "port": 8899,
        "launcher": "Chay_Render_Tong_Hop.bat",
        "ui_profile": "Studio_Render_Tong_Hop_UI",
        "changelog": "Gộp 2 pipeline Render GPU Nhật (VOICEVOX) & Mexico (OmniVoice) + OTA ký Ed25519.",
    },
}

MANAGED_DIRS: Tuple[str, ...] = ("backend", "frontend", "shared", "channels", "tests")

# Các phân đoạn thư mục / file tuyệt đối KHÔNG bao giờ ghi đè hoặc xóa khi cập nhật OTA
DEFAULT_PROTECTED_NAMES: Tuple[str, ...] = (
    "projects",
    "projects_kho",
    "stook",
    "video xong",
    "kho_green",
    "kho_voice",
    "kho_phan_loai",
    "lich_su_truyen",
    "pretrained_models",
    "voicevox_engine",
    "voicestudio",
    "bin",
    "assets",
    "cache",
    "logs",
    "admin_keygen",
    "config",
    "browser_profile",
    "browser_profile_1",
    "browser_profile_2",
    "browser_profile_3",
    "browser_profile_4",
    "browser_profile_5",
    "gemini_profile",
    "gemini_profile_1",
    "gemini_profile_2",
    "gemini_profile_3",
    "gemini_profile_4",
    "gemini_profile_5",
    "profiles",
    "chrome_profiles",
    ".git",
    ".ontology",
    ".pytest_cache",
    ".ruff_cache",
    ".tmp_update",
    "__pycache__",
    "saved_ideas.json",
    "deleted_ideas.json",
    "idea_id_counter.json",
    "_idea_id_counter.json",
    "machine_code.json",
    "license.json",
    "license_state.json",
    "settings.json",
    "voice_engine_config.json",
    "stook_config.json",
    "used_stocks_history.json",
    "used_stock_links.json",
    "youtube_cookies.txt",
    "python_path.txt",
    "config.json",
    "storage_paths.json",
    ".local_api_token",
    "danh_sach_key_da_cap.tsv",
    "adminkeygentonghop.cs",
    "ota_signing_private.pem",
    "update_rollback_state.json",
    "architecture_ontology.md",
    "baseline_ontology.json",
    "code_ontology.json",
    "code_progress.md",
    "cachedir.tag",
)

_PROTECTED_PREFIXES: Tuple[str, ...] = (
    "browser_profile",
    "gemini_profile",
    ".ui_profile",
    "_ota_backup_",
)

_PROTECTED_SUFFIXES: Tuple[str, ...] = (
    ".pem",
    ".key",
    ".exe",
    ".log",
    ".pyc",
    ".pyo",
    ".tsv",
    ".nut",
)

_update_check_cache: Dict[str, Dict[str, Any]] = {}
_update_lock = threading.Lock()


class UpdateVerificationError(RuntimeError):
    """Lỗi xác thực chữ ký hoặc tính toàn vẹn gói cập nhật OTA."""


class UpdateInstallError(RuntimeError):
    """Lỗi cài đặt gói cập nhật đã xác thực."""


def parse_version_tuple(ver_str: str) -> Tuple[int, int, int]:
    """Chuyển chuỗi phiên bản (VD: 'V3.1.2-UNIFIED') thành bộ số (3, 1, 2)."""
    nums = [int(x) for x in re.findall(r"\d+", str(ver_str or ""))]
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def _normalize_rel_posix(raw: str) -> str:
    cleaned = str(raw or "").replace("\\", "/").lstrip("/")
    if not cleaned:
        raise UpdateVerificationError("Đường dẫn file trong gói cập nhật không được để trống.")
    if ":" in cleaned.split("/")[0]:
        raise UpdateVerificationError(f"Đường dẫn không hợp lệ: {raw}")
    norm = posixpath.normpath(cleaned)
    if norm in ("", ".") or norm.startswith("../") or norm == "..":
        raise UpdateVerificationError(f"Phát hiện đường dẫn vượt cấp (path traversal): {raw}")
    parts = PurePosixPath(norm).parts
    if any(p in ("", ".", "..") for p in parts):
        raise UpdateVerificationError(f"Phát hiện thành phần đường dẫn không an toàn: {raw}")
    return "/".join(parts)


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    if os.name == "nt":
        try:
            attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
            if attrs != -1 and (attrs & 0x400):
                return True
        except Exception:
            pass
    return False


def _has_reparse_ancestor(root_dir: Path, target_path: Path) -> bool:
    cur = target_path
    root_resolved = Path(os.path.abspath(str(root_dir)))
    while True:
        if cur.exists() and _is_reparse_or_symlink(cur):
            return True
        if Path(os.path.abspath(str(cur))) == root_resolved:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def is_protected_relpath(
    rel_posix: str,
    protected_names: Optional[Iterable[str]] = None,
) -> bool:
    """Kiểm tra đường dẫn tương đối có nằm trong danh sách bảo vệ dữ liệu người dùng hay không."""
    norm = _normalize_rel_posix(rel_posix)
    parts = PurePosixPath(norm).parts
    protected_set = {str(x).lower() for x in (protected_names or DEFAULT_PROTECTED_NAMES)}
    for seg in parts:
        seg_low = seg.lower()
        if seg_low in protected_set:
            return True
        if seg_low.startswith(_PROTECTED_PREFIXES):
            return True
    if parts[-1].lower().endswith(_PROTECTED_SUFFIXES):
        return True
    return False


def detect_app_kind(root_dir: Optional[Path] = None) -> str:
    """Nhận diện thư mục gốc thuộc STUDIO_RENDER_TONG_HOP hay STUDIO_VIET_KICH_BAN."""
    root = resolve_root_dir(root_dir)
    vf = root / "version.json"
    if vf.exists():
        try:
            data = json.loads(vf.read_text(encoding="utf-8-sig"))
            app_name = str(data.get("app") or "").strip().upper()
            if app_name in APP_DEFAULT_META:
                return app_name
            repo_val = str(data.get("repo") or "").lower()
            if "render" in repo_val:
                return "STUDIO_RENDER_TONG_HOP"
            if "kich-ban" in repo_val or "writer" in repo_val:
                return "STUDIO_VIET_KICH_BAN"
        except Exception:
            pass
    if (root / "Chay_Render_Tong_Hop.bat").exists() or (root / "channels" / "padre_mx" / "backend" / "renderer.py").exists():
        return "STUDIO_RENDER_TONG_HOP"
    return "STUDIO_VIET_KICH_BAN"


def resolve_root_dir(root_dir: Optional[Path] = None) -> Path:
    """Luôn phân giải chính xác về thư mục gốc ứng dụng hợp nhất (D:\\STUDIO_*)."""
    if root_dir is not None:
        r = Path(os.path.abspath(str(root_dir)))
        if (r / "main.py").exists() and (r / "shared").is_dir():
            return r
        # Hỗ trợ gọi từ thư mục con channels/<channel_key>
        for parent in r.parents:
            if (parent / "main.py").exists() and (parent / "shared").is_dir():
                return parent
        return r
    return Path(__file__).resolve().parent.parent


def get_local_version_info(root_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Đọc thông tin phiên bản cục bộ từ <root>/version.json với fallback chuẩn từng app."""
    root = resolve_root_dir(root_dir)
    app_kind = detect_app_kind(root)
    defaults = APP_DEFAULT_META.get(app_kind, APP_DEFAULT_META["STUDIO_VIET_KICH_BAN"])

    vf = root / "version.json"
    if vf.exists():
        try:
            data = json.loads(vf.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and data.get("version"):
                return {
                    "app": str(data.get("app") or defaults["app"]).strip(),
                    "version": str(data.get("version") or defaults["version"]).strip(),
                    "build_number": int(data.get("build_number", defaults["build_number"])),
                    "released_at": str(data.get("released_at") or "").strip(),
                    "repo": str(data.get("repo") or defaults["repo"]).strip(),
                    "branch": str(data.get("branch") or defaults["branch"]).strip(),
                    "changelog": str(data.get("changelog") or "").strip(),
                    "root_dir": str(root),
                }
        except Exception:
            pass

    return {
        "app": defaults["app"],
        "version": defaults["version"],
        "build_number": int(defaults["build_number"]),
        "released_at": "",
        "repo": defaults["repo"],
        "branch": defaults["branch"],
        "changelog": defaults["changelog"],
        "root_dir": str(root),
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_ed25519_public_key(public_key_b64: Optional[str] = None):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as e:
        raise UpdateVerificationError(
            "Thiếu thư viện bảo mật 'cryptography' để xác thực chữ ký Ed25519 của bản cập nhật."
        ) from e

    key_txt = (public_key_b64 or OTA_PUBLIC_KEY_B64).strip()
    raw = base64.b64decode(key_txt)
    if len(raw) != 32:
        raise UpdateVerificationError("Khóa công khai Ed25519 không hợp lệ (sai độ dài).")
    return Ed25519PublicKey.from_public_bytes(raw)


def canonical_manifest_bytes(manifest: Dict[str, Any]) -> bytes:
    """Chuẩn hóa nội dung manifest để ký và kiểm tra chữ ký nhất quán tuyệt đối."""
    return json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _is_safe_relative_path(rel_path: str) -> bool:
    try:
        _normalize_rel_posix(rel_path)
        return True
    except UpdateVerificationError:
        return False


def verify_manifest_signature(
    manifest_bytes: bytes,
    signature_b64: bytes,
    public_key_b64: Optional[str] = None,
) -> Dict[str, Any]:
    """Xác thực chữ ký Ed25519 trên manifest bytes và trả về dict manifest."""
    try:
        sig_txt = signature_b64.decode("ascii").strip()
        sig_bytes = base64.b64decode(sig_txt, validate=True)
    except Exception as e:
        raise UpdateVerificationError(f"Chữ ký sai định dạng base64: {e}") from e
    pub = _load_ed25519_public_key(public_key_b64)
    try:
        pub.verify(sig_bytes, manifest_bytes)
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if not isinstance(manifest, dict):
            raise UpdateVerificationError("Manifest không phải JSON object.")
        return manifest
    except UpdateVerificationError:
        raise
    except Exception as e:
        raise UpdateVerificationError(f"Chữ ký manifest không hợp lệ: {e}") from e


def _safe_copy_file(src_file: Path, dst_file: Path) -> bool:
    """Sao chép file an toàn trên Windows, hỗ trợ mở khóa chmod & đổi tên file đang bị khóa sang .old_locked."""
    for attempt in range(2):
        try:
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            if dst_file.exists():
                try:
                    os.chmod(dst_file, 0o666)
                except OSError:
                    pass
            shutil.copy2(src_file, dst_file)
            return True
        except PermissionError:
            try:
                old_locked = dst_file.with_suffix(dst_file.suffix + ".old_locked")
                if old_locked.exists():
                    try:
                        os.chmod(old_locked, 0o666)
                        old_locked.unlink()
                    except OSError:
                        old_locked = dst_file.with_suffix(
                            f"{dst_file.suffix}.old_locked_{int(time.time() * 1000) % 100000}"
                        )
                dst_file.rename(old_locked)
                shutil.copy2(src_file, dst_file)
                return True
            except OSError:
                if attempt == 0:
                    time.sleep(0.15)
                    continue
                return False
        except OSError:
            if attempt == 0:
                time.sleep(0.1)
                continue
            return False
    return False


def _safe_remove_file(target_file: Path, trash_dir: Optional[Path] = None) -> bool:
    """Xóa file an toàn trên Windows (gỡ read-only, đổi tên sang thư mục rác nếu đang bị khóa nhẹ)."""
    if not target_file.exists() or not target_file.is_file():
        return True
    try:
        os.chmod(target_file, 0o666)
    except OSError:
        pass
    try:
        target_file.unlink()
        return True
    except PermissionError:
        try:
            if trash_dir is not None:
                trash_dir.mkdir(parents=True, exist_ok=True)
                target_file.rename(trash_dir / f"{target_file.name}.{int(time.time() * 1000) % 100000}.old_locked")
            else:
                target_file.rename(target_file.with_suffix(f"{target_file.suffix}.old_locked_{int(time.time() * 1000) % 100000}"))
            return True
        except OSError:
            return False
    except OSError:
        return False


def sign_release_manifest(manifest: Dict[str, Any], private_key_pem: bytes) -> bytes:
    """Dùng cho công cụ Admin nội bộ ký file update_manifest.json."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    priv = load_pem_private_key(private_key_pem, password=None)
    if not isinstance(priv, Ed25519PrivateKey):
        raise ValueError("Private key không phải chuẩn Ed25519.")
    return priv.sign(canonical_manifest_bytes(manifest))


def verify_update_package(
    src_root: Path,
    local_build: int = 0,
    public_key_b64: Optional[str] = None,
    *,
    expected_repo: Optional[str] = None,
) -> Dict[str, Any]:
    """Xác thực 100% chữ ký Ed25519 và SHA256 toàn bộ file trong gói OTA trước khi ghi đè."""
    src_root = Path(src_root)
    if not src_root.is_dir():
        raise UpdateVerificationError(f"Thư mục gói cập nhật không tồn tại: {src_root}")

    manifest_path = src_root / MANIFEST_FILENAME
    sig_path = src_root / SIGNATURE_FILENAME
    if not manifest_path.is_file() or not sig_path.is_file():
        raise UpdateVerificationError(
            f"Gói cập nhật thiếu chữ ký bảo mật ({MANIFEST_FILENAME} / {SIGNATURE_FILENAME}). Hệ thống từ chối cài đặt."
        )

    manifest_raw = manifest_path.read_bytes()
    try:
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except Exception as e:
        raise UpdateVerificationError(f"File {MANIFEST_FILENAME} không phải JSON hợp lệ: {e}") from e

    if not isinstance(manifest, dict):
        raise UpdateVerificationError(f"Cấu trúc {MANIFEST_FILENAME} không hợp lệ.")
    if manifest.get("manifest_version") != 1 and manifest.get("format") != 1:
        raise UpdateVerificationError("Phiên bản manifest OTA không được hỗ trợ.")
    alg = str(manifest.get("algorithm") or "Ed25519").strip()
    if alg != "Ed25519":
        raise UpdateVerificationError("Thuật toán chữ ký OTA không hợp lệ (bắt buộc Ed25519).")

    sig_txt = sig_path.read_text(encoding="ascii", errors="strict").strip()
    try:
        sig_bytes = base64.b64decode(sig_txt, validate=True)
    except Exception as e:
        raise UpdateVerificationError(f"Chữ ký {SIGNATURE_FILENAME} sai định dạng base64: {e}") from e

    pub = _load_ed25519_public_key(public_key_b64)
    verified = False
    for candidate_bytes in (canonical_manifest_bytes(manifest), manifest_raw):
        try:
            pub.verify(sig_bytes, candidate_bytes)
            verified = True
            break
        except Exception:
            continue
    if not verified:
        raise UpdateVerificationError(
            "CHỮ KÝ SỐ ED25519 KHÔNG HỢP LỆ! Gói cập nhật có dấu hiệu bị giả mạo hoặc chỉnh sửa trái phép."
        )

    manifest_build = int(manifest.get("build_number", 0) or 0)
    if int(local_build or 0) > 0 and manifest_build < int(local_build):
        raise UpdateVerificationError(
            f"Từ chối hạ cấp từ Build #{local_build} xuống Build #{manifest_build}."
        )

    repo = str(manifest.get("repo") or "").strip()
    if expected_repo and repo and repo.lower() != expected_repo.strip().lower():
        raise UpdateVerificationError(
            f"Gói cập nhật thuộc repo '{repo}', không khớp ứng dụng hiện tại '{expected_repo}'."
        )

    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise UpdateVerificationError(f"{MANIFEST_FILENAME} không chứa danh sách file hợp lệ.")

    verified_files: Dict[str, Dict[str, Any]] = {}
    for raw_rel, meta in files.items():
        rel_posix = _normalize_rel_posix(raw_rel)
        if rel_posix in (MANIFEST_FILENAME, SIGNATURE_FILENAME):
            raise UpdateVerificationError(f"Manifest không được tự băm file chữ ký '{rel_posix}'.")
        if isinstance(meta, str):
            expected_sha = meta.lower().strip()
            expected_size: Optional[int] = None
        elif isinstance(meta, dict):
            expected_sha = str(meta.get("sha256") or "").lower().strip()
            try:
                expected_size = int(meta.get("size")) if meta.get("size") is not None else None
            except Exception as e:
                raise UpdateVerificationError(f"Kích thước file không hợp lệ cho '{rel_posix}': {e}") from e
        else:
            raise UpdateVerificationError(f"Metadata file '{rel_posix}' trong manifest bị lỗi.")

        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
            raise UpdateVerificationError(f"SHA256 không hợp lệ cho file '{rel_posix}'.")

        target_path = (src_root / PurePosixPath(rel_posix)).resolve()
        src_resolved = src_root.resolve()
        if target_path != src_resolved and src_resolved not in target_path.parents:
            raise UpdateVerificationError(f"Đường dẫn '{rel_posix}' trỏ ra ngoài thư mục gói.")
        if target_path.is_symlink() or not target_path.is_file():
            raise UpdateVerificationError(f"Thiếu file hoặc phát hiện symlink không hợp lệ: '{rel_posix}'.")

        actual_size = target_path.stat().st_size
        if expected_size is not None and actual_size != expected_size:
            raise UpdateVerificationError(
                f"Kích thước '{rel_posix}' không khớp manifest ({actual_size} != {expected_size})."
            )
        actual_sha = _sha256_file(target_path)
        if actual_sha != expected_sha:
            raise UpdateVerificationError(
                f"SHA256 '{rel_posix}' không khớp manifest! Gói có thể đã bị sửa đổi."
            )

        verified_files[rel_posix] = {"size": actual_size, "sha256": actual_sha}

    # Chặn file lạ không có trong manifest đã ký
    actual_rel_set = {
        p.relative_to(src_root).as_posix()
        for p in src_root.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(src_root).parts
    } - {MANIFEST_FILENAME, SIGNATURE_FILENAME}
    extra_files = sorted(actual_rel_set - set(verified_files.keys()))
    if extra_files:
        raise UpdateVerificationError(
            f"Gói cập nhật chứa {len(extra_files)} file lạ chưa được ký (VD: {extra_files[0]})."
        )

    vf_path = src_root / "version.json"
    if not vf_path.is_file():
        raise UpdateVerificationError("Gói cập nhật thiếu version.json hợp lệ.")
    try:
        vf_data = json.loads(vf_path.read_text(encoding="utf-8-sig"))
    except Exception as e:
        raise UpdateVerificationError(f"version.json trong gói không hợp lệ: {e}") from e
    if int(vf_data.get("build_number", -1)) != manifest_build:
        raise UpdateVerificationError("version.json trong gói không khớp build_number của manifest đã ký.")

    cleaned_manifest = dict(manifest)
    cleaned_manifest["files"] = verified_files
    return cleaned_manifest


def safe_extract_zip(zip_path: Path, extract_dir: Path) -> Path:
    """Giải nén zip an toàn tuyệt đối (chặn Zip Slip và Symlink)."""
    zip_path = Path(zip_path)
    extract_dir = Path(extract_dir)
    if extract_dir.exists():
        shutil.rmtree(extract_dir, ignore_errors=True)
    extract_dir.mkdir(parents=True, exist_ok=True)
    extract_resolved = extract_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            norm = info.filename.replace("\\", "/").lstrip("/")
            if not norm or norm.endswith("/"):
                continue
            rel = _normalize_rel_posix(norm)
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UpdateVerificationError(f"Gói ZIP chứa symlink không an toàn: {rel}")

            dest = (extract_dir / PurePosixPath(rel)).resolve()
            if dest != extract_resolved and extract_resolved not in dest.parents:
                raise UpdateVerificationError(f"Phát hiện Zip Slip: {info.filename}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_f, dest.open("wb") as out_f:
                shutil.copyfileobj(src_f, out_f, length=1024 * 1024)

    top_dirs = [p for p in extract_dir.iterdir() if p.is_dir()]
    if len(top_dirs) == 1 and not (extract_dir / MANIFEST_FILENAME).exists():
        return top_dirs[0]
    return extract_dir


def _is_managed_cleanup_tree(rel_posix: str) -> bool:
    """Chỉ cho phép dọn file thừa trong cây mã nguồn thuần (không bao giờ đụng dữ liệu kênh/người dùng)."""
    low = rel_posix.lower()
    if low.startswith(("backend/", "frontend/", "shared/", "tests/")):
        return True
    parts = PurePosixPath(low).parts
    if len(parts) >= 3 and parts[0] == "channels" and parts[2] in ("backend", "adas_skills"):
        return True
    return False


def build_install_plan(
    src_root: Path,
    root_dir: Path,
    manifest: Dict[str, Any],
    *,
    protected_names: Optional[Iterable[str]] = None,
    skip_root_files: Any = False,
) -> Dict[str, Any]:
    """Lập kế hoạch ghi đè & dọn rác an toàn cho cả app hợp nhất và thư mục channels/."""
    src_root = Path(src_root)
    root_dir = Path(root_dir)
    protected_list = list(protected_names or DEFAULT_PROTECTED_NAMES)
    skip_all_root = isinstance(skip_root_files, bool) and bool(skip_root_files)
    skip_named_root = (
        {str(x).lower() for x in skip_root_files}
        if not isinstance(skip_root_files, bool) and skip_root_files
        else set()
    )

    copy_items: List[Tuple[Path, Path, str]] = []
    manifest_files = set(manifest.get("files", {}).keys())

    for rel_posix in sorted(manifest_files):
        if is_protected_relpath(rel_posix, protected_list):
            continue
        parts = PurePosixPath(rel_posix).parts
        is_root_file = len(parts) == 1
        if is_root_file:
            if skip_all_root or parts[0].lower() in skip_named_root:
                continue
            dst_path = root_dir / parts[0]
        else:
            if parts[0] not in MANAGED_DIRS:
                continue
            dst_path = root_dir.joinpath(*parts)

        if _has_reparse_ancestor(root_dir, dst_path):
            continue
        copy_items.append((src_root.joinpath(*parts), dst_path, rel_posix))

    delete_items: List[Path] = []
    for rel_top in MANAGED_DIRS:
        dst_dir = root_dir / rel_top
        if not dst_dir.is_dir() or _is_reparse_or_symlink(dst_dir):
            continue
        for cur_root, dir_names, file_names in os.walk(dst_dir, topdown=True, followlinks=False):
            cur_path = Path(cur_root)
            rel_base = cur_path.relative_to(root_dir).as_posix()

            # Không đi vào thư mục bảo vệ hoặc junction/symlink
            kept_dirs = []
            for d in dir_names:
                d_rel = f"{rel_base}/{d}"
                if not is_protected_relpath(d_rel, protected_list) and not _is_reparse_or_symlink(cur_path / d):
                    kept_dirs.append(d)
            dir_names[:] = kept_dirs

            for fn in file_names:
                f_rel = f"{rel_base}/{fn}"
                if is_protected_relpath(f_rel, protected_list):
                    continue
                if not _is_managed_cleanup_tree(f_rel):
                    continue
                if f_rel not in manifest_files:
                    f_path = cur_path / fn
                    if not _is_reparse_or_symlink(f_path):
                        delete_items.append(f_path)

    return {
        "copy_items": copy_items,
        "delete_items": delete_items,
        "manifest_version": manifest.get("version", ""),
        "manifest_build": int(manifest.get("build_number", 0) or 0),
    }


def _restore_backups(backup_root: Path, root_dir: Path, backed_up_relpaths: Sequence[str], newly_created: Sequence[Path]) -> None:
    for p in reversed(newly_created):
        _safe_remove_file(p)
    for rel in backed_up_relpaths:
        src = backup_root / rel
        dst = root_dir / rel
        if src.is_file():
            _safe_copy_file(src, dst)


def apply_install_plan(
    plan: Dict[str, Any],
    root_dir: Path,
    *,
    from_version: str = "",
    copy_func: Optional[Callable[[Path, Path], Any]] = None,
) -> Dict[str, Any]:
    """Áp dụng kế hoạch cài đặt có sao lưu từng file cũ & tự rollback nếu ghi lỗi."""
    _ = from_version
    root_dir = Path(root_dir)
    copy_items: List[Tuple[Path, Path, str]] = plan.get("copy_items", [])
    delete_items: List[Path] = plan.get("delete_items", [])
    do_copy = copy_func or _safe_copy_file

    backup_root = root_dir / f".tmp_update/_ota_backup_{int(time.time())}"
    backup_root.mkdir(parents=True, exist_ok=True)
    backed_up_relpaths: List[str] = []
    newly_created: List[Path] = []
    copied = 0
    deleted = 0

    try:
        for src_file, dst_file, rel_posix in copy_items:
            if dst_file.exists():
                bkp_file = backup_root / rel_posix
                bkp_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst_file, bkp_file)
                backed_up_relpaths.append(rel_posix)
            else:
                newly_created.append(dst_file)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            res_copy = do_copy(src_file, dst_file)
            if res_copy is False:
                raise OSError(f"Không thể ghi đè file: {dst_file}")
            copied += 1

        for del_file in delete_items:
            if del_file.exists() and del_file.is_file():
                rel = del_file.relative_to(root_dir).as_posix()
                bkp_file = backup_root / rel
                bkp_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(del_file, bkp_file)
                backed_up_relpaths.append(rel)
                if not _safe_remove_file(del_file, root_dir / ".tmp_update/_old_deleted"):
                    raise OSError(f"Không thể xóa file thừa đang bị khóa: {del_file}")
                deleted += 1
    except Exception as e:
        _restore_backups(backup_root, root_dir, backed_up_relpaths, newly_created)
        raise UpdateInstallError(f"Lỗi khi ghi file cập nhật, hệ thống đã tự khôi phục bản cũ: {e}") from e
    finally:
        shutil.rmtree(backup_root, ignore_errors=True)

    return {
        "copied": copied,
        "deleted": deleted,
        "changed_count": copied + deleted,
    }


def write_rollback_marker(
    root_dir: Path,
    old_version: str,
    old_build: int,
    new_version: str,
    new_build: int,
) -> Path:
    """Lưu lịch sử phiên bản trước khi cập nhật để hỗ trợ chẩn đoán."""
    root_dir = resolve_root_dir(root_dir)
    cfg_dir = root_dir / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    marker_path = cfg_dir / "update_rollback_state.json"
    payload = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "previous_version": old_version,
        "previous_build": int(old_build),
        "current_version": new_version,
        "current_build": int(new_build),
    }
    marker_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return marker_path


def _http_get_bytes(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 15.0) -> bytes:
    """Tải nội dung HTTPS luôn kiểm tra SSL (bỏ qua proxy hệ thống, dự phòng curl.exe Windows)."""
    req_headers = {"User-Agent": "StudioTongHop-OTA/2.0", **(headers or {})}
    req = urllib.request.Request(url, headers=req_headers)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            if resp.status == 200:
                return resp.read()
    except Exception:
        pass

    # Fallback sang curl.exe dùng kho chứng chỉ gốc Windows
    if os.name == "nt":
        cmd = ["curl.exe", "-fsSL", "--noproxy", "*", "--max-time", str(int(max(5, timeout)))]
        for k, v in req_headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
        cmd.append(url)
        r = subprocess.run(cmd, capture_output=True, timeout=int(timeout) + 5, creationflags=0x08000000)
        if r.returncode == 0 and r.stdout:
            return r.stdout
    raise RuntimeError(f"Không thể tải từ GitHub: {url}")


def _fetch_remote_version_json(repo: str, branch: str = "main", timeout: float = 8.0) -> Optional[Dict[str, Any]]:
    ts = int(time.time())
    urls = [
        (
            f"https://api.github.com/repos/{repo}/contents/version.json?ref={branch}&_t={ts}",
            {
                "Accept": "application/vnd.github.v3.raw",
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
            },
        ),
        (
            f"https://raw.githubusercontent.com/{repo}/{branch}/version.json?t={ts}",
            {"Cache-Control": "no-cache"},
        ),
    ]
    for url, hdrs in urls:
        try:
            raw = _http_get_bytes(url, headers=hdrs, timeout=timeout)
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict) and data.get("version"):
                return data
        except Exception:
            continue
    return None


def check_for_github_update(root_dir: Optional[Path] = None, force_refresh: bool = False) -> Dict[str, Any]:
    """Kiểm tra phiên bản mới nhất trên GitHub cho ứng dụng hiện tại."""
    root = resolve_root_dir(root_dir)
    local_info = get_local_version_info(root)
    repo = local_info["repo"]
    branch = local_info["branch"]
    cache_key = f"{root}::{repo}::{branch}"
    now = time.time()

    cached_entry = _update_check_cache.get(cache_key)
    if not force_refresh and cached_entry and (now - float(cached_entry.get("ts", 0))) < 15.0:
        cached = dict(cached_entry["data"])
        cached["current_version"] = local_info["version"]
        cached["current_build"] = local_info["build_number"]
        cached["update_available"] = (
            int(cached.get("latest_build", 0)) > int(local_info["build_number"])
            or parse_version_tuple(str(cached.get("latest_version", ""))) > parse_version_tuple(local_info["version"])
        )
        return cached

    remote_info = _fetch_remote_version_json(repo=repo, branch=branch)
    if not remote_info:
        return {
            "success": False,
            "app": local_info["app"],
            "current_version": local_info["version"],
            "current_build": local_info["build_number"],
            "latest_version": local_info["version"],
            "latest_build": local_info["build_number"],
            "update_available": False,
            "released_at": local_info.get("released_at", ""),
            "changelog": local_info.get("changelog", ""),
            "repo": repo,
            "branch": branch,
            "error": "Không thể kết nối tới GitHub (kiểm tra mạng Internet hoặc kho GitHub đã được tạo chưa).",
        }

    latest_ver = str(remote_info.get("version", local_info["version"])).strip()
    latest_build = int(remote_info.get("build_number", local_info["build_number"]))
    is_newer = (
        latest_build > int(local_info["build_number"])
        or parse_version_tuple(latest_ver) > parse_version_tuple(local_info["version"])
    )
    res = {
        "success": True,
        "app": local_info["app"],
        "current_version": local_info["version"],
        "current_build": local_info["build_number"],
        "latest_version": latest_ver,
        "latest_build": latest_build,
        "update_available": is_newer,
        "released_at": str(remote_info.get("released_at", "")).strip(),
        "changelog": str(remote_info.get("changelog", "")).strip(),
        "repo": repo,
        "branch": branch,
    }
    _update_check_cache[cache_key] = {"ts": now, "data": dict(res)}
    return res


def _stop_running_workers(root_dir: Path, app_kind: str, port: int, adas_engine: Any = None, pipeline: Any = None) -> None:
    for obj in (adas_engine, pipeline):
        if obj is not None and hasattr(obj, "request_stop"):
            try:
                obj.request_stop()
            except Exception:
                pass

    if app_kind == "STUDIO_RENDER_TONG_HOP":
        try:
            from channels.nhat_drama.backend.voicevox_service import VoicevoxStandaloneService

            VoicevoxStandaloneService.shutdown_all_workers()
        except Exception:
            pass
        if os.name == "nt":
            for img in ("run.exe", "ffmpeg.exe", "yt-dlp.exe"):
                try:
                    subprocess.run(["taskkill", "/F", "/IM", img, "/T"], capture_output=True, timeout=3, creationflags=0x08000000)
                except Exception:
                    pass


def _hot_reload_backend_modules() -> None:
    prefixes = ("shared.", "channels.", "backend.")
    to_reload = [
        name
        for name, mod in list(sys.modules.items())
        if mod is not None
        and name.startswith(prefixes)
        and not name.endswith(".__init__")
        and getattr(mod, "__file__", None)
    ]
    for name in sorted(to_reload):
        if "updater_service" in name or "shared_ota" in name:
            continue
        mod = sys.modules.get(name)
        if mod is not None and Path(str(getattr(mod, "__file__", ""))).is_file():
            try:
                importlib.reload(mod)
            except Exception:
                pass


def is_chromium_ui_window_alive(
    port: int = 8899,
    ui_profile_hint: str = "Studio_Render_Tong_Hop_UI",
) -> bool:
    """Kiểm tra cửa sổ Chrome/Edge ứng dụng desktop chính còn đang mở trên Windows hay không."""
    if os.name != "nt":
        return False
    try:
        ps_chk = (
            "$p = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
            "$_.Name -in @('chrome.exe','msedge.exe') -and "
            f"($_.CommandLine -like '*--app=http://127.0.0.1:{int(port)}*' -or $_.CommandLine -like '*{ui_profile_hint}*') "
            "}; if ($p) { Write-Output 'ALIVE' }"
        )
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_chk],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=0x08000000,
        )
        return "ALIVE" in (r.stdout or "")
    except Exception:
        return True


def _schedule_app_restart(root_dir: Path, port: int, ui_profile_name: str) -> None:
    if os.name != "nt":
        return
    tmp_dir = Path(tempfile.gettempdir()) / "studio_tong_hop_ota"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    helper_path = tmp_dir / f"restart_{port}.py"
    curr_pid = os.getpid()
    py_exe = sys.executable

    helper_code = f'''# -*- coding: utf-8 -*-
import os, socket, subprocess, sys, time
from pathlib import Path

ROOT_DIR = r"{str(root_dir)}"
PORT = {int(port)}
OLD_PID = {int(curr_pid)}
PY_EXE = r"{py_exe}"
UI_PROF = r"{ui_profile_name}"

for _ in range(30):
    try:
        r = subprocess.run(
            ["tasklist", "/FI", f"PID eq {{OLD_PID}}", "/NH"],
            capture_output=True, text=True, timeout=2, creationflags=0x08000000
        )
        if str(OLD_PID) not in (r.stdout or ""):
            break
    except Exception:
        break
    time.sleep(0.25)

try:
    subprocess.run(["taskkill", "/F", "/PID", str(OLD_PID)], capture_output=True, timeout=3, creationflags=0x08000000)
except Exception:
    pass

# Chờ cổng cũ giải phóng hoàn toàn trước khi mở main.py mới
for _ in range(20):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        if s.connect_ex(("127.0.0.1", PORT)) != 0:
            break
    time.sleep(0.25)

ps_kill_ui = (
    "Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {{ "
    "$_.Name -in @('chrome.exe','msedge.exe') -and "
    "($_.CommandLine -like '*--app=http://127.0.0.1:" + str(PORT) + "*' -or $_.CommandLine -like '*" + UI_PROF + "*') "
    "}} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"
)
try:
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_kill_ui], capture_output=True, timeout=4, creationflags=0x08000000)
except Exception:
    pass

time.sleep(0.5)
main_py = str(Path(ROOT_DIR) / "main.py")
subprocess.Popen(
    [PY_EXE, main_py, "--port", str(PORT)],
    cwd=ROOT_DIR,
    creationflags=0x08000000 | 0x00000200 | 0x00000008,
    close_fds=True,
)
'''
    helper_path.write_text(helper_code, encoding="utf-8")

    wmi_ok = False
    try:
        cmd_line = f'"{py_exe}" "{helper_path}"'
        ps_wmi = (
            f"$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
            f"-Arguments @{{ CommandLine = '{cmd_line.replace(chr(39), chr(39) * 2)}'; CurrentDirectory = '{str(root_dir).replace(chr(39), chr(39) * 2)}' }}; "
            f"Write-Output ('WMI_RET=' + [string]$r.ReturnValue)"
        )
        r_wmi = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_wmi],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=0x08000000,
        )
        wmi_ok = (r_wmi.returncode == 0) and ("WMI_RET=0" in (r_wmi.stdout or ""))
    except Exception:
        wmi_ok = False

    if not wmi_ok:
        try:
            subprocess.Popen(
                [py_exe, str(helper_path)],
                cwd=str(root_dir),
                creationflags=0x08000000 | 0x00000200 | 0x00000008,
                close_fds=True,
            )
        except Exception:
            pass

    def _exit_soon() -> None:
        time.sleep(1.5)
        os._exit(0)

    threading.Thread(target=_exit_soon, daemon=True).start()


def apply_github_update(
    root_dir: Optional[Path] = None,
    adas_engine: Any = None,
    pipeline: Any = None,
    restart_app: bool = True,
    on_stop_tasks: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """Tải, xác thực chữ ký Ed25519 và cập nhật toàn bộ ứng dụng từ GitHub."""
    root = resolve_root_dir(root_dir)
    if not _update_lock.acquire(blocking=False):
        return {"success": False, "error": "Đang có một tiến trình cập nhật khác đang chạy."}

    try:
        local_info = get_local_version_info(root)
        app_kind = local_info["app"]
        defaults = APP_DEFAULT_META.get(app_kind, APP_DEFAULT_META["STUDIO_VIET_KICH_BAN"])
        repo = local_info["repo"]
        branch = local_info["branch"]
        zip_url = f"https://codeload.github.com/{repo}/zip/refs/heads/{branch}"

        tmp_dir = root / ".tmp_update"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        zip_path = tmp_dir / "update_package.zip"
        extract_dir = tmp_dir / "extract"

        try:
            zip_bytes = _http_get_bytes(zip_url, timeout=120.0)
            if not zip_bytes or len(zip_bytes) < 512:
                return {"success": False, "error": "File ZIP tải từ GitHub bị rỗng hoặc lỗi."}
            zip_path.write_bytes(zip_bytes)

            src_root = safe_extract_zip(zip_path, extract_dir)
            manifest = verify_update_package(src_root, expected_repo=repo)
        except Exception as e:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return {"success": False, "error": str(e)}

        if on_stop_tasks is not None:
            try:
                on_stop_tasks()
            except Exception:
                pass
        _stop_running_workers(root, app_kind, int(defaults["port"]), adas_engine=adas_engine, pipeline=pipeline)

        try:
            plan = build_install_plan(src_root, root, manifest, skip_root_files=False)
            stats = apply_install_plan(plan, root)
        except Exception as e:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return {"success": False, "error": str(e)}

        new_info = get_local_version_info(root)
        try:
            write_rollback_marker(
                root,
                local_info["version"],
                local_info["build_number"],
                new_info["version"],
                new_info["build_number"],
            )
        except Exception:
            pass

        shutil.rmtree(tmp_dir, ignore_errors=True)
        _update_check_cache.clear()
        if not restart_app:
            _hot_reload_backend_modules()

        if restart_app:
            _schedule_app_restart(root, int(defaults["port"]), str(defaults["ui_profile"]))

        return {
            "success": True,
            "app": new_info["app"],
            "old_version": local_info["version"],
            "new_version": new_info["version"],
            "build_number": new_info["build_number"],
            "changelog": new_info["changelog"],
            "files_updated": stats["copied"],
            "files_deleted": stats["deleted"],
            "updated_files_count": stats["changed_count"],
            "restarting": bool(restart_app),
            "message": (
                f"🎉 Đã cập nhật lên {new_info['version']} (Build #{new_info['build_number']})! "
                "Đang đóng tác vụ và khởi động lại ứng dụng..."
                if restart_app
                else f"🎉 Đã cập nhật thành công lên {new_info['version']}!"
            ),
        }
    finally:
        _update_lock.release()


def _cli_main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Studio Tong Hop Signed OTA Tool")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ext = sub.add_parser("extract")
    p_ext.add_argument("--zip", required=True)
    p_ext.add_argument("--dest", required=True)

    for cmd_name in ("verify", "install"):
        p = sub.add_parser(cmd_name)
        p.add_argument("--package", required=True)
        p.add_argument("--root", default=".")
        p.add_argument("--repo", default="")
        if cmd_name == "install":
            p.add_argument("--skip-root", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "extract":
        try:
            src_root = safe_extract_zip(Path(args.zip), Path(args.dest))
            print(str(src_root))
            return 0
        except UpdateVerificationError as e:
            print(f"[OTA-ERROR] {e}", file=sys.stderr)
            return 1

    pkg = Path(args.package)
    root = resolve_root_dir(Path(args.root))
    expected_repo = args.repo.strip() or get_local_version_info(root)["repo"]

    try:
        manifest = verify_update_package(pkg, expected_repo=expected_repo)
        if args.cmd == "verify":
            print(
                f"[OTA-OK] Da xac thuc chu ky Ed25519 & SHA256 ({len(manifest['files'])} files, "
                f"repo={manifest.get('repo')}, ver={manifest.get('version')})."
            )
            return 0

        old_info = get_local_version_info(root)
        plan = build_install_plan(pkg, root, manifest, skip_root_files=bool(args.skip_root))
        stats = apply_install_plan(plan, root)
        new_info = get_local_version_info(root)
        write_rollback_marker(
            root,
            old_info["version"],
            old_info["build_number"],
            new_info["version"],
            new_info["build_number"],
        )
        print(
            f"[OTA-INSTALLED] {old_info['version']} -> {new_info['version']} "
            f"(+{stats['copied']} files, -{stats['deleted']} obsolete)."
        )
        return 0
    except (UpdateVerificationError, UpdateInstallError) as e:
        print(f"[OTA-ERROR] {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
