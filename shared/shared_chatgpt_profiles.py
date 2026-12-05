# -*- coding: utf-8 -*-
r"""
Quản lý bộ 5 tài khoản ChatGPT Web dùng chung 100% giữa:
- App 1 (D:\STUDIO_VIET_KICH_BAN): Nhật Drama + Ông Già Mexico (V5.2)
- App 2 (D:\STUDIO_RENDER_TONG_HOP): Render Video GPU (Nhật Drama + Ông Già Mexico)

Tách biệt hoàn toàn khỏi app cũ (không kế thừa cookie/profile cũ),
thống nhất 5 cổng CDP [9222, 9223, 9224, 9228, 9229] tại D:\STUDIO_CHATGPT_PROFILES
và đồng bộ danh sách tab đang bận giữa mọi tiến trình để không dọn nhầm tab của app kia.
"""

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Tuple

SHARED_CHATGPT_PORT_SLOTS: Tuple[Tuple[str, str, int, str], ...] = (
    ("acc_1", "Acc #1", 9222, "BROWSER_PROFILE"),
    ("acc_2", "Acc #2", 9223, "BROWSER_PROFILE_2"),
    ("acc_3", "Acc #3", 9224, "BROWSER_PROFILE_3"),
    ("acc_4", "Acc #4", 9228, "BROWSER_PROFILE_4"),
    ("acc_5", "Acc #5", 9229, "BROWSER_PROFILE_5"),
)

_LEASE_IO_LOCK = threading.Lock()
_DEFAULT_LEASE_TTL_SEC = 1800.0


def get_shared_chatgpt_root() -> Path:
    env_dir = (os.environ.get("STUDIO_SHARED_CHATGPT_DIR") or "").strip()
    if env_dir:
        root = Path(env_dir)
    elif Path("D:/").exists():
        root = Path(r"D:\STUDIO_CHATGPT_PROFILES")
    else:
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        root = Path(local_app) / "StudioTongHop" / "STUDIO_CHATGPT_PROFILES"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return root


def _get_shared_registry_file() -> Path:
    env_lic = (os.environ.get("STUDIO_LICENSE_DIR") or "").strip()
    base = Path(env_lic) if env_lic else Path(os.path.expandvars(r"%LOCALAPPDATA%\StudioTongHop"))
    try:
        base.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return base / "chatgpt_profiles_registry.json"


def _get_shared_leases_file() -> Path:
    return get_shared_chatgpt_root() / "shared_active_tabs.json"


def has_existing_chrome_data(p: Path) -> bool:
    """Kiểm tra thư mục Profile đã có phiên đăng nhập / dữ liệu Chrome hay chưa."""
    if not p.exists():
        return False
    return (
        (p / "Default").exists()
        or (p / ".studio_account_info.json").exists()
        or (p / "Local State").exists()
    )


def resolve_shared_chatgpt_profile_dir(acc_id: str, folder_name: str) -> str:
    """Trỏ toàn bộ về thư mục Profile ChatGPT dùng chung mới tại D:\\STUDIO_CHATGPT_PROFILES."""
    target = (get_shared_chatgpt_root() / folder_name).resolve()
    try:
        target.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    if "PYTEST_CURRENT_TEST" not in os.environ:
        reg_file = _get_shared_registry_file()
        try:
            reg_data: Dict[str, str] = {}
            if reg_file.exists():
                parsed = json.loads(reg_file.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    reg_data = {str(k): str(v) for k, v in parsed.items()}
            target_str = str(target)
            if reg_data.get(acc_id) != target_str:
                reg_data[acc_id] = target_str
                tmp = reg_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(reg_data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, reg_file)
        except Exception:
            pass
    return str(target)


def build_shared_chatgpt_accounts_config() -> Dict[str, Dict[str, Any]]:
    """Tạo bảng ACCOUNTS_CONFIG dùng chung (5 slot, 5 port cố định 9222/9223/9224/9228/9229)."""
    cfg: Dict[str, Dict[str, Any]] = {}
    for acc_id, label, port, folder_name in SHARED_CHATGPT_PORT_SLOTS:
        cfg[acc_id] = {
            "acc_id": acc_id,
            "label": label,
            "port": port,
            "profile_dir": resolve_shared_chatgpt_profile_dir(acc_id, folder_name),
        }
    return cfg


def _read_leases_unlocked() -> Dict[str, Dict[str, Any]]:
    lf = _get_shared_leases_file()
    if not lf.exists():
        return {}
    try:
        raw = json.loads(lf.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_leases_unlocked(data: Dict[str, Dict[str, Any]]) -> None:
    lf = _get_shared_leases_file()
    try:
        lf.parent.mkdir(parents=True, exist_ok=True)
        tmp = lf.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, lf)
    except Exception:
        pass


def get_shared_active_tabs_for_port(port: int, ttl_sec: float = _DEFAULT_LEASE_TTL_SEC) -> Dict[str, str]:
    """Lấy toàn bộ tab ChatGPT đang bận trên port (gồm cả tab của App kia) trong thời hạn TTL."""
    now = time.time()
    pkey = str(int(port))
    out: Dict[str, str] = {}
    with _LEASE_IO_LOCK:
        all_leases = _read_leases_unlocked()
        bucket = all_leases.get(pkey) or {}
        if not isinstance(bucket, dict):
            return {}
        changed = False
        for tid in list(bucket.keys()):
            item = bucket[tid]
            if not isinstance(item, dict) or (now - float(item.get("ts") or 0.0)) > ttl_sec:
                bucket.pop(tid, None)
                changed = True
            else:
                out[tid] = str(item.get("project_id") or "")
        if changed:
            all_leases[pkey] = bucket
            _write_leases_unlocked(all_leases)
    return out


class SharedActiveTabMap(dict):
    """Dict tương thích _ACTIVE_JOBS_BY_ACC[acc_id], tự động đồng bộ tab bận giữa mọi App qua đĩa."""

    def __init__(self, port: int):
        super().__init__()
        self.port = int(port)

    def _sync_put(self, tab_id: Any, project_id: Any) -> None:
        if not tab_id:
            return
        with _LEASE_IO_LOCK:
            data = _read_leases_unlocked()
            pkey = str(self.port)
            bucket = data.setdefault(pkey, {})
            bucket[str(tab_id)] = {
                "project_id": str(project_id or ""),
                "pid": os.getpid(),
                "ts": time.time(),
            }
            _write_leases_unlocked(data)

    def _sync_del(self, tab_id: Any) -> None:
        if not tab_id:
            return
        with _LEASE_IO_LOCK:
            data = _read_leases_unlocked()
            pkey = str(self.port)
            bucket = data.get(pkey)
            if isinstance(bucket, dict) and str(tab_id) in bucket:
                bucket.pop(str(tab_id), None)
                _write_leases_unlocked(data)

    def __setitem__(self, key: Any, value: Any) -> None:
        super().__setitem__(key, value)
        self._sync_put(key, value)

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key not in self:
            self[key] = default
        return self[key]

    def pop(self, key: Any, *args: Any) -> Any:
        existed = key in self
        res = super().pop(key, *args)
        if existed:
            self._sync_del(key)
        return res

    def clear(self) -> None:
        keys = list(self.keys())
        super().clear()
        for k in keys:
            self._sync_del(k)


def create_shared_active_jobs_map(accounts_cfg: Dict[str, Dict[str, Any]]) -> Dict[str, SharedActiveTabMap]:
    return {aid: SharedActiveTabMap(cfg["port"]) for aid, cfg in accounts_cfg.items()}


def count_saved_chatgpt_profiles() -> int:
    """Đếm số hồ sơ trình duyệt ChatGPT Web đã có dữ liệu đăng nhập/Chrome trên máy."""
    cfg = build_shared_chatgpt_accounts_config()
    ready = 0
    for info in cfg.values():
        pdir = Path(str(info.get("profile_dir") or ""))
        if has_existing_chrome_data(pdir):
            ready += 1
    return ready

