# -*- coding: utf-8 -*-
"""
Trình điều khiển 5 tài khoản Google Gemini Web (`https://gemini.google.com/app`) độc lập qua Chrome CDP.
- Tách riêng hoàn toàn khỏi 5 tài khoản ChatGPT Web (cổng 9232..9236):
  + `gemini_1`..`gemini_5` dùng cổng CDP `9242..9246` và profile `config/browser_profiles/GEMINI_PROFILE_1..5`.
- Cung cấp giao diện `GeminiWebSession` tương thích 100% với `ChatGPTWebSession`:
  + `open_session_tab`, `start_fresh_chat`, `ensure_thinking_effort_medium` (Pro/Thinking vs Fast/Flash),
    `switch_to_another_account`, `close_session_tab`, `send_prompt_and_wait`, `generate_image_and_harvest_base64`.
- Hỗ trợ lưu bền vững trạng thái login 3 nơi, tự ẩn cửa sổ `(-3200, -3200)`, tự tắt Chrome sau 45s rảnh,
  tách sạch khối suy nghĩ (`model-thoughts`), đính kèm ảnh tham chiếu 9:16 và tải ảnh full-res (`=s0`).
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests
from websockets.sync.client import connect as ws_connect

from .logger_service import log_info, log_warn
from shared import shared_chatgpt_profiles as scp

ROOT_DIR = Path(__file__).resolve().parent.parent
if ROOT_DIR.name.lower() == "app":
    ROOT_DIR = ROOT_DIR.parent
elif not (ROOT_DIR / "bin").exists() and (ROOT_DIR.parent / "bin").exists():
    ROOT_DIR = ROOT_DIR.parent

_APPDATA_STUDIO_DIR = Path(
    os.path.expandvars(r"%LOCALAPPDATA%\Mexico_Ong_Gia_Studio")
)
_GEMINI_PROFILE_REGISTRY_FILE = _APPDATA_STUDIO_DIR / "gemini_profiles_registry.json"
_GEMINI_ACCOUNTS_STATE_FILE = ROOT_DIR / "config" / "gemini_accounts_state.json"
_GEMINI_APPDATA_STATE_FILE = _APPDATA_STUDIO_DIR / "gemini_accounts_state.json"

GEMINI_APP_BASE_URL = "https://gemini.google.com/app"
GEMINI_GUARD_URL = "https://gemini.google.com/app?studio_gemini_guard=1#studio_gemini_guard"

MAX_THREADS_PER_GEMINI_ACCOUNT = 3
GEMINI_LIMIT_COOLDOWN_SEC = 1800  # 30 phút khi nick chạm giới hạn
# Model dự phòng trả ngắn hơn mức này thì coi là không viết nổi (chế độ "Tự động" thật chỉ đạt 17.121 ở Stage B, 9.113 ở Stage C).
GEMINI_FALLBACK_MIN_CHARS = 1500
GEMINI_FALLBACK_STEP_MIN_CHARS = {
    "STEP_3": 25000,
    "STEP4_PART_A_1": 15000,
    "STEP4_PART_B_1": 21000,
    "STEP4_PART_C_1": 15000,
    "STEP_5_ROUND_1": 4000,
    "STEP_5_ROUND_2": 3000,
}
GEMINI_TAB_OPEN_COOLDOWN_SEC = 120  # 2 phút khi lỗi tải trang tạm thời
GEMINI_IDLE_CLOSE_SEC = 30.0
GEMINI_MANUAL_LOGIN_GRACE_SEC = 300.0
_GEMINI_UNTRACKED_FIRST_SEEN: Dict[int, Dict[str, float]] = {}


def _is_temp_or_test_path(p: Path) -> bool:
    try:
        s = str(p.resolve()).lower()
    except Exception:
        s = str(p).lower()
    tmp_root = str(Path(tempfile.gettempdir()).resolve()).lower()
    if s.startswith(tmp_root):
        return True
    return any(tok in s for tok in ("\\pytest-", "/pytest-", "\\temp\\", "/tmp/"))


def _has_existing_chrome_data(p: Path) -> bool:
    if not p.exists():
        return False
    return (
        (p / "Default").exists()
        or (p / ".studio_account_info.json").exists()
        or (p / "Local State").exists()
    )


def _resolve_persistent_gemini_profile_dir(acc_id: str, folder_name: str) -> str:
    """Giữ bền vững profile Gemini qua mọi bản cập nhật OTA (chống ghi đè từ thư mục test/TEMP)."""
    profiles_root = ROOT_DIR / "config" / "browser_profiles"
    profiles_root.mkdir(parents=True, exist_ok=True)
    legacy_root_candidate = ROOT_DIR / folder_name
    sibling_mx_profile = Path(r"D:\KEY NHẬT DRAMA\Mexico ông già\config\browser_profiles") / folder_name
    local_candidate = profiles_root / folder_name
    if legacy_root_candidate.exists() and not local_candidate.exists():
        try:
            shutil.move(str(legacy_root_candidate), str(local_candidate))
        except Exception:
            local_candidate = legacy_root_candidate

    registry_data: Dict[str, str] = {}
    try:
        _APPDATA_STUDIO_DIR.mkdir(parents=True, exist_ok=True)
        if _GEMINI_PROFILE_REGISTRY_FILE.exists():
            registry_data = json.loads(
                _GEMINI_PROFILE_REGISTRY_FILE.read_text(encoding="utf-8")
            )
    except Exception:
        registry_data = {}

    if _has_existing_chrome_data(local_candidate):
        resolved = str(local_candidate.resolve())
        if not _is_temp_or_test_path(local_candidate) and registry_data.get(acc_id) != resolved:
            registry_data[acc_id] = resolved
            _atomic_write_json(_GEMINI_PROFILE_REGISTRY_FILE, registry_data)
        return resolved

    prev_path_str = registry_data.get(acc_id, "")
    if prev_path_str:
        prev_p = Path(prev_path_str)
        if (
            not _is_temp_or_test_path(prev_p)
            and _has_existing_chrome_data(prev_p)
            and prev_p.name.lower() != "app"
        ):
            return str(prev_p.resolve())

    resolved_default = str(local_candidate.resolve())
    if not _is_temp_or_test_path(local_candidate):
        registry_data[acc_id] = resolved_default
        _atomic_write_json(_GEMINI_PROFILE_REGISTRY_FILE, registry_data)
    return resolved_default


def _atomic_write_json(path: Path, data: Any) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        pass


GEMINI_ACCOUNTS_CONFIG: Dict[str, Dict[str, Any]] = {
    "gemini_1": {
        "acc_id": "gemini_1",
        "label": "Gemini #1",
        "port": 9242,
        "profile_dir": _resolve_persistent_gemini_profile_dir("gemini_1", "GEMINI_PROFILE_1"),
    },
    "gemini_2": {
        "acc_id": "gemini_2",
        "label": "Gemini #2",
        "port": 9243,
        "profile_dir": _resolve_persistent_gemini_profile_dir("gemini_2", "GEMINI_PROFILE_2"),
    },
    "gemini_3": {
        "acc_id": "gemini_3",
        "label": "Gemini #3",
        "port": 9244,
        "profile_dir": _resolve_persistent_gemini_profile_dir("gemini_3", "GEMINI_PROFILE_3"),
    },
    "gemini_4": {
        "acc_id": "gemini_4",
        "label": "Gemini #4",
        "port": 9245,
        "profile_dir": _resolve_persistent_gemini_profile_dir("gemini_4", "GEMINI_PROFILE_4"),
    },
    "gemini_5": {
        "acc_id": "gemini_5",
        "label": "Gemini #5",
        "port": 9246,
        "profile_dir": _resolve_persistent_gemini_profile_dir("gemini_5", "GEMINI_PROFILE_5"),
    },
}
GEMINI_ACCOUNTS: List[str] = list(GEMINI_ACCOUNTS_CONFIG.keys())

_GEMINI_STATE_IO_LOCK = threading.Lock()
_GEMINI_STATE_LOCK = threading.Lock()
_GEMINI_TAB_LOCKS: Dict[str, threading.RLock] = {
    aid: threading.RLock() for aid in GEMINI_ACCOUNTS
}
_GEMINI_PORT_INJECT_LOCKS: Dict[int, threading.Lock] = {}
_GEMINI_WS_LOCKS: Dict[str, threading.Lock] = {}
_GEMINI_LOCKS_META_LOCK = threading.Lock()

_GEMINI_HIDDEN_STATE: Dict[str, bool] = {aid: False for aid in GEMINI_ACCOUNTS}
_GEMINI_ACTIVE_JOBS_BY_ACC: Dict[str, Dict[str, str]] = {aid: {} for aid in GEMINI_ACCOUNTS}
_GEMINI_PENDING_PROJECTS_BY_ACC: Dict[str, set] = {aid: set() for aid in GEMINI_ACCOUNTS}
_GEMINI_COOLDOWN_UNTIL: Dict[str, float] = {aid: 0.0 for aid in GEMINI_ACCOUNTS}
_GEMINI_COOLDOWN_REASON: Dict[str, str] = {aid: "" for aid in GEMINI_ACCOUNTS}
_GEMINI_LAST_ACTIVITY_TS: Dict[str, float] = {aid: 0.0 for aid in GEMINI_ACCOUNTS}
_GEMINI_MANUAL_OPEN_TS: Dict[str, float] = {aid: 0.0 for aid in GEMINI_ACCOUNTS}
_GEMINI_STATUS_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_GEMINI_RR_CURSOR = {"idx": 0}
_GEMINI_IDLE_WATCHER_STARTED = False
_GEMINI_PROTECTED_WS_URLS: set = set()


class GeminiAccountRateLimitError(RuntimeError):
    """Tài khoản Gemini Web chạm giới hạn (Rate Limit / Quota / Không phản hồi)."""

    def __init__(self, acc_id: str, message: str):
        super().__init__(message)
        self.acc_id = acc_id
        self.provider = "gemini_web"


class GeminiAccountNotLoggedInError(RuntimeError):
    """Tài khoản Gemini Web chưa đăng nhập hoặc bị đăng xuất khỏi Google."""

    def __init__(self, acc_id: str, message: str):
        super().__init__(message)
        self.acc_id = acc_id
        self.provider = "gemini_web"


class GeminiChatTabOpenError(RuntimeError):
    """Lỗi mở khung chat Gemini Web tạm thời (không phải Rate Limit 30p)."""

    def __init__(self, acc_id: str, message: str):
        super().__init__(message)
        self.acc_id = acc_id
        self.provider = "gemini_web"


def _get_port_inject_lock(port: int) -> threading.Lock:
    with _GEMINI_LOCKS_META_LOCK:
        lk = _GEMINI_PORT_INJECT_LOCKS.get(port)
        if lk is None:
            lk = threading.Lock()
            _GEMINI_PORT_INJECT_LOCKS[port] = lk
        return lk


def _get_ws_lock(ws_url: str) -> threading.Lock:
    with _GEMINI_LOCKS_META_LOCK:
        lk = _GEMINI_WS_LOCKS.get(ws_url)
        if lk is None:
            lk = threading.Lock()
            _GEMINI_WS_LOCKS[ws_url] = lk
        return lk


def _is_valid_saved_gemini_email(val: str) -> bool:
    s = (val or "").strip()
    if not s:
        return False
    invalid_markers = (
        "chưa đăng nhập",
        "chưa mở",
        "đang ở trang login",
        "đang tải trang",
        "không rõ",
        "sign in",
    )
    s_low = s.lower()
    return not any(m in s_low for m in invalid_markers)


def _load_all_saved_gemini_state_map() -> Dict[str, Dict[str, Any]]:
    data: Dict[str, Dict[str, Any]] = {}
    for fpath in (_GEMINI_APPDATA_STATE_FILE, _GEMINI_ACCOUNTS_STATE_FILE):
        if fpath.exists():
            try:
                loaded = json.loads(fpath.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for k, v in loaded.items():
                        if k in GEMINI_ACCOUNTS_CONFIG and isinstance(v, dict):
                            prev = data.get(k) or {}
                            if float(v.get("ts") or 0) >= float(prev.get("ts") or 0):
                                data[k] = dict(v)
            except Exception:
                pass
    for aid, cfg in GEMINI_ACCOUNTS_CONFIG.items():
        info_file = os.path.join(cfg["profile_dir"], ".studio_account_info.json")
        if os.path.exists(info_file):
            try:
                with open(info_file, "r", encoding="utf-8") as fh:
                    p_info = json.load(fh)
                if isinstance(p_info, dict):
                    cur = data.get(aid) or {}
                    if float(p_info.get("ts") or 0) >= float(cur.get("ts") or 0):
                        data[aid] = dict(p_info)
            except Exception:
                pass
    return data


def load_gemini_account_login_info(acc_id: str) -> Dict[str, Any]:
    if acc_id not in GEMINI_ACCOUNTS_CONFIG:
        return {"logged_in": False, "user_email": "", "plan_type": "", "ts": 0.0}
    with _GEMINI_STATE_IO_LOCK:
        all_map = _load_all_saved_gemini_state_map()
    info = all_map.get(acc_id) or {}
    email_val = str(info.get("user_email") or info.get("email") or "").strip()
    logged = bool(info.get("logged_in")) and _is_valid_saved_gemini_email(email_val)
    return {
        "logged_in": logged,
        "user_email": email_val if logged else "",
        "plan_type": str(info.get("plan_type") or "") if logged else "",
        "ts": float(info.get("ts") or 0.0),
    }


def save_gemini_account_login_info(
    acc_id: str,
    logged_in: bool,
    user_email: str = "",
    plan_type: str = "",
) -> Dict[str, Any]:
    if acc_id not in GEMINI_ACCOUNTS_CONFIG:
        return {}
    clean_email = (user_email or "").strip()
    if logged_in and not _is_valid_saved_gemini_email(clean_email):
        clean_email = "Đã đăng nhập Gemini"
    record = {
        "acc_id": acc_id,
        "provider": "gemini_web",
        "logged_in": bool(logged_in),
        "user_email": clean_email if logged_in else "",
        "plan_type": str(plan_type or "").strip().lower() if logged_in else "",
        "ts": time.time(),
    }
    with _GEMINI_STATE_IO_LOCK:
        all_map = _load_all_saved_gemini_state_map()
        all_map[acc_id] = record
        prof_dir = Path(GEMINI_ACCOUNTS_CONFIG[acc_id]["profile_dir"])
        if logged_in or prof_dir.exists():
            _atomic_write_json(prof_dir / ".studio_account_info.json", record)
        for fpath in (_GEMINI_ACCOUNTS_STATE_FILE, _GEMINI_APPDATA_STATE_FILE):
            _atomic_write_json(fpath, all_map)
    _GEMINI_STATUS_CACHE["ts"] = 0.0
    return record


def invalidate_gemini_account_login_info(acc_id: str, port: Optional[int] = None) -> None:
    if acc_id not in GEMINI_ACCOUNTS_CONFIG:
        return
    save_gemini_account_login_info(acc_id, logged_in=False, user_email="", plan_type="")
    _GEMINI_STATUS_CACHE["ts"] = 0.0
    if port:
        try:
            _close_single_gemini_browser(acc_id, reason="Tài khoản chưa đăng nhập Google Gemini")
        except Exception:
            pass


def profile_has_saved_gemini_login(acc_id: str) -> bool:
    return bool(load_gemini_account_login_info(acc_id).get("logged_in"))


def mark_gemini_account_rate_limited(
    acc_id: str,
    reason: str = "",
    cooldown_sec: int = GEMINI_LIMIT_COOLDOWN_SEC,
) -> float:
    if acc_id not in GEMINI_ACCOUNTS_CONFIG:
        return 0.0
    now = time.time()
    current_until = float(_GEMINI_COOLDOWN_UNTIL.get(acc_id, 0.0) or 0.0)
    current_reason = str(_GEMINI_COOLDOWN_REASON.get(acc_id, "") or "")
    if _GEMINI_QUOTA_RESET_PATTERN.search(reason or "") and parse_gemini_quota_banner(reason) > 0:
        # Gemini đã báo giờ đặt lại -> dùng đúng giờ đó, không cộng thêm 30 phút mặc định.
        until_ts = now + parse_gemini_quota_banner(reason)
    elif current_until > now and _GEMINI_QUOTA_RESET_PATTERN.search(current_reason):
        until_ts, reason = current_until, current_reason
    else:
        until_ts = max(now + max(60, int(cooldown_sec)), current_until)
    cooldown_sec = int(round(until_ts - now))
    clean_reason = (reason or "Tài khoản Gemini chạm giới hạn (Rate Limit / Quota)").strip()[:180]
    with _GEMINI_STATE_LOCK:
        _GEMINI_COOLDOWN_UNTIL[acc_id] = until_ts
        _GEMINI_COOLDOWN_REASON[acc_id] = clean_reason
        if acc_id in _GEMINI_PENDING_PROJECTS_BY_ACC:
            _GEMINI_PENDING_PROJECTS_BY_ACC[acc_id].clear()
    _GEMINI_STATUS_CACHE["ts"] = 0.0
    resume_str = time.strftime("%H:%M:%S", time.localtime(until_ts))
    label = GEMINI_ACCOUNTS_CONFIG.get(acc_id, {}).get("label", acc_id)
    log_warn(
        f"⏸️ [{label}] Phát hiện bị LIMIT / nghẽn ({clean_reason}) -> "
        f"Tạm dừng {label} trong {max(1, int(cooldown_sec // 60))} phút (Mở lại lúc {resume_str})!",
        category="CHROME",
    )
    return until_ts


def is_gemini_account_in_cooldown(acc_id: str) -> Tuple[bool, int, str]:
    if acc_id not in GEMINI_ACCOUNTS_CONFIG:
        return False, 0, ""
    now = time.time()
    unlocked_now = False
    with _GEMINI_STATE_LOCK:
        until_ts = float(_GEMINI_COOLDOWN_UNTIL.get(acc_id, 0.0) or 0.0)
        reason = str(_GEMINI_COOLDOWN_REASON.get(acc_id, "") or "")
        if until_ts <= 0.0:
            return False, 0, ""
        if now >= until_ts:
            _GEMINI_COOLDOWN_UNTIL[acc_id] = 0.0
            _GEMINI_COOLDOWN_REASON[acc_id] = ""
            unlocked_now = True
        else:
            return True, int(round(until_ts - now)), reason
    if unlocked_now:
        label = GEMINI_ACCOUNTS_CONFIG.get(acc_id, {}).get("label", acc_id)
        log_info(
            f"▶️ [{label}] Đã hết thời gian tạm dừng Limit -> Tự động mở khóa {label}!",
            category="CHROME",
        )
    return False, 0, ""


def clear_gemini_account_cooldown(acc_id: Optional[str] = None) -> None:
    with _GEMINI_STATE_LOCK:
        targets = (
            [acc_id]
            if (acc_id and acc_id in GEMINI_ACCOUNTS_CONFIG)
            else list(GEMINI_ACCOUNTS_CONFIG.keys())
        )
        for aid in targets:
            _GEMINI_COOLDOWN_UNTIL[aid] = 0.0
            _GEMINI_COOLDOWN_REASON[aid] = ""
    _GEMINI_STATUS_CACHE["ts"] = 0.0


def get_earliest_gemini_cooldown_remaining_sec(
    candidate_accs: Optional[List[str]] = None,
) -> int:
    accs = candidate_accs or list(GEMINI_ACCOUNTS_CONFIG.keys())
    rem_list: List[int] = []
    for aid in accs:
        in_cd, rem_s, _ = is_gemini_account_in_cooldown(aid)
        if not in_cd:
            return 0
        if rem_s > 0:
            rem_list.append(rem_s)
    return min(rem_list) if rem_list else 0


_GEMINI_RATE_LIMIT_PATTERNS = re.compile(
    r"(?:"
    r"you(?:['’]?ve|\s+have)?\s+reached\s+(?:your|the)(?:\s+\w+){0,4}\s+(?:limit|cap|quota)|"
    r"reached\s+the\s+limit|"
    r"too\s+many\s+requests|"
    r"rate\s+limit|"
    r"quota\s+exceeded|"
    r"temporarily\s+unavailable|"
    r"try\s+again\s+(?:later|in\s+\d+\s*(?:minute|minutes|hour|hours))|"
    r"image\s+generation\s+limit|"
    r"limit\s+for\s+(?:creating|generating)\s+images|"
    r"you\s+can\s+create\s+more\s+images\s+(?:later|tomorrow|after)|"
    r"đã\s+đạt\s+(?:đến\s+)?(?:giới\s+hạn|hạn\s+mức)|"
    r"vượt\s+quá\s+giới\s+hạn|"
    r"quá\s+nhiều\s+yêu\s+cầu|"
    r"tạm\s+thời\s+không\s+khả\s+dụng"
    r")",
    flags=re.IGNORECASE,
)

_GEMINI_IMAGE_REFUSAL_PATTERNS = re.compile(
    r"(?:"
    r"(?:i\s+)?(?:can(?:'t|not)|am\s+unable\s+to)\s+(?:generate|create|draw|edit|make)\s+(?:that|this|an?\s+)?images?|"
    r"can(?:'t|not)\s+generate\s+images\s+of\s+(?:people|real\s+people|that)|"
    r"unable\s+to\s+generate\s+(?:an?\s+)?image|"
    r"don(?:'t| not)\s+have\s+the\s+ability\s+to\s+(?:generate|create)\s+images|"
    r"i(?:'m|\s+am)\s+a\s+text-based\s+ai|"
    r"violates?\s+(?:our|google(?:'s)?)\s+(?:safety|content)?\s*polic|"
    r"không\s+thể\s+tạo\s+(?:ra\s+)?(?:hình\s+)?ảnh|"
    r"chưa\s+thể\s+tạo\s+(?:hình\s+)?ảnh"
    r")",
    flags=re.IGNORECASE,
)


def detect_gemini_rate_limit_in_text(text: str, max_len: int = 900) -> str:
    t = (text or "").strip()
    if not t or len(t) > max_len:
        return ""
    if _GEMINI_RATE_LIMIT_PATTERNS.search(t):
        return t[:180].replace("\n", " ").strip()
    return ""


_GEMINI_QUOTA_BANNER_PATTERN = re.compile(
    r"đã\s+đạt\s+(?:đến\s+)?(?:giới\s+hạn|hạn\s+mức)|"
    r"(?:usage\s+)?limit\s+reached|"
    r"you(?:['’]?ve|\s+have)?\s+reached\s+(?:your|the)(?:\s+\w+){0,4}\s+limit",
    flags=re.IGNORECASE,
)
_GEMINI_QUOTA_RESET_PATTERN = re.compile(
    r"(?:đặt\s+lại\s+(?:lúc|vào)|resets?\s+at)\s*(\d{1,2})[:h.](\d{2})\s*([AP]\.?M\.?|SA|CH)?",
    flags=re.IGNORECASE,
)


def parse_gemini_quota_banner(text: str, now_ts: Optional[float] = None) -> int:
    """
    Đọc thông báo hạn mức cạnh khung nhập (VD: "Đã đạt đến hạn mức · Đặt lại lúc 21:11").
    Trả về số giây cần nghỉ; 0 nếu đây không phải thông báo hết hạn mức.
    """
    body = re.sub(r"\s+", " ", text or "").strip()
    if not body or not _GEMINI_QUOTA_BANNER_PATTERN.search(body):
        return 0
    found = _GEMINI_QUOTA_RESET_PATTERN.search(body)
    if not found:
        return GEMINI_LIMIT_COOLDOWN_SEC
    hour, minute = int(found.group(1)), int(found.group(2))
    suffix = (found.group(3) or "").replace(".", "").upper()
    if suffix in ("PM", "CH") and hour < 12:
        hour += 12
    elif suffix in ("AM", "SA") and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return GEMINI_LIMIT_COOLDOWN_SEC
    now = time.time() if now_ts is None else float(now_ts)
    lt = time.localtime(now)
    reset_ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, minute, 0, 0, 0, -1))
    if reset_ts < now - 120:
        reset_ts += 86400
    return max(60, int(reset_ts - now) + 90)


def detect_gemini_image_refusal(text: str) -> str:
    t = (text or "").strip()
    if not t or len(t) > 1200:
        return ""
    if _GEMINI_IMAGE_REFUSAL_PATTERNS.search(t):
        return t[:180].replace("\n", " ").strip()
    return ""


def upgrade_google_image_url_to_full_res(url: str) -> str:
    """Nâng tham số kích thước URL ảnh Google (`googleusercontent.com`) lên độ phân giải gốc (`=s0`)."""
    u = (url or "").strip()
    if not u:
        return ""
    low = u.lower()
    if "googleusercontent.com" not in low:
        return u
    # Cắt bỏ fragment nếu có
    base = u.split("#")[0]
    # Thay đuôi kích thước dạng =w512-h512-rj, =s512, =w1024-no (kể cả trước ?query) thành =s0
    if re.search(r"=(?:w|h|s)\d+[A-Za-z0-9_-]*(?=[?#]|$)", base):
        return re.sub(r"=(?:w|h|s)\d+[A-Za-z0-9_-]*(?=[?#]|$)", "=s0", base)
    if "?" not in base and "=" not in base.rsplit("/", 1)[-1]:
        return base + "=s0"
    return base


def validate_harvested_gemini_image_b64(
    img_b64: str,
    reference_image_b64: Optional[str] = None,
) -> Tuple[bool, str]:
    """Kiểm định ảnh thu được từ Gemini Web: kích thước, PIL hợp lệ, chống placeholder & chống echo ảnh ref."""
    if not img_b64 or len(img_b64) < 8_000:
        return False, "dữ liệu ảnh quá nhỏ (< 8KB)"
    try:
        raw = base64.b64decode(img_b64)
    except Exception:
        return False, "base64 không hợp lệ"
    if len(raw) < 6_000:
        return False, f"dung lượng ảnh quá nhỏ ({len(raw)} bytes)"

    try:
        from PIL import Image
        import numpy as np

        im = Image.open(io.BytesIO(raw)).convert("RGB")
        w, h = im.size
        if w < 384 or h < 384:
            return False, f"kích thước ảnh quá nhỏ ({w}x{h})"
    except Exception as e:
        return False, f"không đọc được ảnh PIL ({e})"

    # Kiểm tra placeholder loading
    try:
        from channels.padre_mx.backend.green_plate_utils import is_chatgpt_placeholder_image_bytes

        is_ph, ph_reason = is_chatgpt_placeholder_image_bytes(raw)
        if is_ph:
            return False, f"ảnh placeholder/trống ({ph_reason})"
    except Exception:
        pass

    # Chống thu nhầm echo chính ảnh tham chiếu đã tải lên
    if reference_image_b64:
        try:
            ref_raw = base64.b64decode(reference_image_b64)
            if hashlib.sha256(raw).hexdigest() == hashlib.sha256(ref_raw).hexdigest():
                return False, "trùng SHA-256 với ảnh tham chiếu (echo)"
            from PIL import Image
            import numpy as np

            a1 = np.asarray(Image.open(io.BytesIO(raw)).convert("RGB").resize((96, 96)), dtype=np.float32)
            a2 = np.asarray(Image.open(io.BytesIO(ref_raw)).convert("RGB").resize((96, 96)), dtype=np.float32)
            mad = float(np.mean(np.abs(a1 - a2)))
            if mad < 12.0:
                return False, f"trùng nội dung ảnh tham chiếu (echo MAD={mad:.1f})"
        except Exception:
            pass

    return True, "OK"


# ==============================================================================
# CÁC HÀM HẠ TẦNG CHROME CDP & WIN32 CHO GEMINI WEB
# ==============================================================================

def find_chrome_executable_for_gemini() -> str:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    for name in ("chrome", "chrome.exe", "msedge", "msedge.exe"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError("Không tìm thấy trình duyệt Google Chrome hoặc Microsoft Edge trên máy!")


def _cdp_get_tabs(port: int, timeout: float = 2.0) -> Optional[List[Dict[str, Any]]]:
    try:
        r = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=timeout)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list):
                return [t for t in data if t.get("type") == "page"]
    except Exception:
        return None
    return None


def _cdp_eval_js(
    ws_url: str,
    expression: str,
    await_promise: bool = True,
    timeout: float = 15.0,
) -> Any:
    if not ws_url:
        return None
    lk = _get_ws_lock(ws_url)
    with lk:
        try:
            if await_promise:
                # Kích hoạt nhanh tab để Chrome không bóp setTimeout bên trong Promise khi dán prompt dài
                parts = str(ws_url).rstrip("/").split("/")
                tid = parts[-1] if parts else ""
                port_s = ""
                for seg in parts:
                    if "127.0.0.1:" in seg:
                        port_s = seg.split(":")[-1]
                        break
                if tid and port_s and len(tid) >= 12:
                    try:
                        requests.get(f"http://127.0.0.1:{port_s}/json/activate/{tid}", timeout=1.0)
                    except Exception:
                        pass
            with ws_connect(
                ws_url,
                open_timeout=min(5.0, timeout),
                close_timeout=2.0,
                max_size=64 * 1024 * 1024,
            ) as ws:
                req_id = int(time.time() * 1000) % 10_000_000 + 1
                ws.send(
                    json.dumps(
                        {
                            "id": req_id,
                            "method": "Runtime.evaluate",
                            "params": {
                                "expression": expression,
                                "returnByValue": True,
                                "awaitPromise": bool(await_promise),
                                "userGesture": True,
                            },
                        }
                    )
                )
                deadline = time.time() + timeout
                while time.time() < deadline:
                    rem = max(0.2, deadline - time.time())
                    raw = ws.recv(timeout=rem)
                    msg = json.loads(raw)
                    if msg.get("id") == req_id:
                        res = (msg.get("result") or {}).get("result") or {}
                        if "value" in res:
                            return res["value"]
                        return None
        except Exception:
            return None
    return None


def _cdp_navigate(ws_url: str, url: str, timeout: float = 5.0) -> bool:
    if not ws_url:
        return False
    lk = _get_ws_lock(ws_url)
    with lk:
        try:
            with ws_connect(ws_url, open_timeout=3.0, close_timeout=1.5) as ws:
                ws.send(json.dumps({"id": 1, "method": "Page.enable", "params": {}}))
                try:
                    ws.recv(timeout=1.5)
                except Exception:
                    pass
                ws.send(
                    json.dumps({"id": 2, "method": "Page.navigate", "params": {"url": url}})
                )
                ws.recv(timeout=timeout)
                return True
        except Exception:
            return False


def _cdp_close_tab(port: int, tab_id: str) -> None:
    if not tab_id:
        return
    try:
        requests.get(f"http://127.0.0.1:{port}/json/close/{tab_id}", timeout=2.5)
    except Exception:
        pass


def _install_gemini_tab_protection_js(ws_url: str, force: bool = False) -> None:
    if not ws_url or (not force and ws_url in _GEMINI_PROTECTED_WS_URLS):
        return
    guard_js = r"""
    (() => {
      try {
        if (!location.hash || !location.hash.includes('studio_gemini_guard')) {
          history.replaceState(null, '', location.pathname + location.search + '#studio_gemini_guard');
        }
        if (!window.__studioGemGuardInstalled) {
          window.__studioGemGuardInstalled = true;
          const origPush = history.pushState.bind(history);
          const origRep = history.replaceState.bind(history);
          const ensureHash = (u) => {
            if (!u) return u;
            const s = String(u);
            return s.includes('studio_gemini_guard') ? s : (s.split('#')[0] + '#studio_gemini_guard');
          };
          history.pushState = function(st, ti, u) { return origPush(st, ti, u ? ensureHash(u) : u); };
          history.replaceState = function(st, ti, u) { return origRep(st, ti, u ? ensureHash(u) : u); };
        }
      } catch (e) {}
    })();
    """
    _cdp_eval_js(ws_url, guard_js, await_promise=False, timeout=2.0)
    _GEMINI_PROTECTED_WS_URLS.add(ws_url)


def _get_pids_using_gemini_profile(profile_dir: str, port: int) -> List[int]:
    if os.name != "nt":
        return []
    pids: List[int] = []
    norm_prof = os.path.normpath(profile_dir).lower()
    try:
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" "
            "| Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=0x08000000,
        )
        if res.returncode == 0 and res.stdout.strip():
            raw = json.loads(res.stdout.strip())
            items = raw if isinstance(raw, list) else [raw]
            for it in items:
                if not isinstance(it, dict):
                    continue
                cmd = str(it.get("CommandLine") or "").lower()
                pid = it.get("ProcessId")
                if pid and (f"--remote-debugging-port={port}" in cmd or norm_prof in cmd):
                    pids.append(int(pid))
    except Exception:
        pass
    return pids


def _move_chrome_windows_for_pids(
    pids: List[int], visible: bool, bring_to_front: bool = False
) -> int:
    if os.name != "nt" or not pids:
        return 0
    pid_set = set(pids)
    moved_count = 0
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_long)
        SW_RESTORE = 9
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040

        def enum_cb(hwnd, _lparam):
            nonlocal moved_count
            if not user32.IsWindowVisible(hwnd):
                return True
            if user32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pid_set:
                user32.ShowWindow(hwnd, SW_RESTORE)
                if visible:
                    user32.SetWindowPos(hwnd, 0, 110, 60, 1280, 860, SWP_SHOWWINDOW)
                    if bring_to_front:
                        user32.SetForegroundWindow(hwnd)
                else:
                    user32.SetWindowPos(
                        hwnd,
                        0,
                        -3200,
                        -3200,
                        1280,
                        860,
                        SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
                    )
                moved_count += 1
            return True

        cb_func = WNDENUMPROC(enum_cb)
        user32.EnumWindows(cb_func, 0)
    except Exception:
        pass
    return moved_count


def _set_single_gemini_port_bounds(port: int, visible: bool, offset_idx: int = 0) -> int:
    changed = 0
    tabs = _cdp_get_tabs(port, timeout=1.5) or []
    for t in tabs:
        ws_url = t.get("webSocketDebuggerUrl")
        if not ws_url:
            continue
        try:
            with ws_connect(ws_url, open_timeout=2.5, close_timeout=1.5) as ws:
                ws.send(json.dumps({"id": 1, "method": "Browser.getWindowForTarget", "params": {}}))
                r = json.loads(ws.recv(timeout=2.0))
                wid = (r.get("result") or {}).get("windowId")
                if not wid:
                    continue
                ws.send(
                    json.dumps(
                        {
                            "id": 2,
                            "method": "Browser.setWindowBounds",
                            "params": {"windowId": wid, "bounds": {"windowState": "normal"}},
                        }
                    )
                )
                ws.recv(timeout=2.0)
                bounds = (
                    {"left": 70 + offset_idx * 45, "top": 45 + offset_idx * 35, "width": 1240, "height": 860}
                    if visible
                    else {"left": -3200, "top": -3200, "width": 1100, "height": 850}
                )
                ws.send(
                    json.dumps(
                        {
                            "id": 3,
                            "method": "Browser.setWindowBounds",
                            "params": {"windowId": wid, "bounds": bounds},
                        }
                    )
                )
                ws.recv(timeout=2.0)
                if visible:
                    ws.send(json.dumps({"id": 4, "method": "Page.bringToFront", "params": {}}))
                    ws.recv(timeout=2.0)
                changed += 1
                break
        except Exception:
            pass
    return changed


def set_gemini_window_visibility(
    visible: bool = True, acc_id: Optional[str] = None
) -> Dict[str, Any]:
    target_accs = (
        [acc_id] if acc_id and acc_id in GEMINI_ACCOUNTS_CONFIG else list(GEMINI_ACCOUNTS)
    )
    total_moved = 0
    for idx, aid in enumerate(target_accs):
        cfg = GEMINI_ACCOUNTS_CONFIG[aid]
        with _GEMINI_STATE_LOCK:
            _GEMINI_HIDDEN_STATE[aid] = not bool(visible)
        total_moved += _set_single_gemini_port_bounds(cfg["port"], bool(visible), offset_idx=idx)
        pids = _get_pids_using_gemini_profile(cfg["profile_dir"], cfg["port"])
        total_moved += _move_chrome_windows_for_pids(
            pids, visible=bool(visible), bring_to_front=bool(visible)
        )
    log_info(
        f"✨ Đã {'hiện lại' if visible else 'ẩn ngầm (-3200, -3200)'} cửa sổ Chrome Gemini ({total_moved} cửa sổ).",
        category="CHROME",
    )
    return {
        "success": True,
        "ok": True,
        "provider": "gemini_web",
        "visible": bool(visible),
        "acc_id": acc_id,
        "windows_affected": total_moved,
        "hidden_state": dict(_GEMINI_HIDDEN_STATE),
    }


def _close_single_gemini_browser(acc_id: str, reason: str = "") -> bool:
    if acc_id not in GEMINI_ACCOUNTS_CONFIG:
        return False
    cfg = GEMINI_ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    closed = False
    tabs = _cdp_get_tabs(port, timeout=1.2) or []
    for t in tabs:
        ws_url = t.get("webSocketDebuggerUrl")
        if not ws_url:
            continue
        try:
            with ws_connect(ws_url, open_timeout=2.0, close_timeout=1.0) as ws:
                ws.send(json.dumps({"id": 1, "method": "Browser.close", "params": {}}))
                try:
                    ws.recv(timeout=1.5)
                except Exception:
                    pass
            closed = True
            break
        except Exception:
            pass

    time.sleep(0.4)
    pids = _get_pids_using_gemini_profile(cfg["profile_dir"], port)
    for pid in pids:
        try:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid), "/T"],
                capture_output=True,
                timeout=4,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            closed = True
        except Exception:
            pass

    with _GEMINI_STATE_LOCK:
        _GEMINI_ACTIVE_JOBS_BY_ACC[acc_id].clear()
        _GEMINI_PENDING_PROJECTS_BY_ACC[acc_id].clear()
    _GEMINI_STATUS_CACHE["ts"] = 0.0
    if closed and reason:
        log_info(
            f"🛑 [{cfg['label']}] Đã đóng Chrome Gemini ({reason}).",
            category="CHROME",
        )
    return closed


def close_all_gemini_browsers(
    acc_id: Optional[str] = None,
    only_if_idle: bool = False,
    reason: str = "",
) -> Dict[str, Any]:
    targets = [acc_id] if (acc_id and acc_id in GEMINI_ACCOUNTS_CONFIG) else list(GEMINI_ACCOUNTS)
    closed_accs: List[str] = []
    skipped_busy: List[str] = []
    for aid in targets:
        with _GEMINI_STATE_LOCK:
            busy = bool(_GEMINI_ACTIVE_JOBS_BY_ACC.get(aid)) or bool(
                _GEMINI_PENDING_PROJECTS_BY_ACC.get(aid)
            )
        if only_if_idle and busy:
            skipped_busy.append(aid)
            continue
        if _close_single_gemini_browser(aid, reason=reason):
            closed_accs.append(aid)
    return {
        "success": True,
        "ok": True,
        "provider": "gemini_web",
        "closed_count": len(closed_accs),
        "closed_accs": closed_accs,
        "skipped_busy": skipped_busy,
    }


def verify_gemini_ws_logged_in(ws_url: str, timeout: float = 4.5) -> Dict[str, Any]:
    """Xác minh tài khoản Google Gemini đã đăng nhập thật sự trên tab CDP."""
    js = r"""
    (() => {
      try {
        const href = String(location.href || '');
        const lowHref = href.toLowerCase();
        if (lowHref.includes('accounts.google.com') || lowHref.includes('servicelogin') || lowHref.includes('consent.google.com')) {
          return { logged_in: false, email: '', plan_type: '', reason: 'on_google_login' };
        }
        const signInLink = document.querySelector(
          'a[href*="accounts.google.com/ServiceLogin"], a[href*="accounts.google.com/v3/signin"]'
        );
        if (signInLink) {
          const rect = signInLink.getBoundingClientRect();
          if (rect.width > 10 && rect.height > 10) {
            return { logged_in: false, email: '', plan_type: '', reason: 'signin_button_visible' };
          }
        }
        // Gemini Web 2026 cho phép chế độ Guest hiện khung nhập kèm nút <button>Sign in</button> / <a href="#">Sign in</a>
        const signInBtns = Array.from(document.querySelectorAll('button, a')).filter((el) => {
          const r = el.getBoundingClientRect();
          if (r.width < 15 || r.height < 12) return false;
          const t = (el.innerText || el.getAttribute('aria-label') || '').trim().toLowerCase();
          return (
            t === 'sign in' ||
            t === 'đăng nhập' ||
            t === 'iniciar sesión' ||
            t.startsWith('sign in to save') ||
            t.startsWith('đăng nhập để lưu')
          );
        });
        if (signInBtns.length > 0) {
          return { logged_in: false, email: '', plan_type: '', reason: 'signin_button_visible' };
        }
        const composer = document.querySelector(
          'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
        );
        let email = '';
        const emailRx = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/;
        const accNodes = document.querySelectorAll(
          'a[aria-label*="@"], button[aria-label*="@"], img[aria-label*="@"], [data-email], a[aria-label*="Google Account" i], a[aria-label*="Tài khoản Google" i], a.gb_B, a.gb_A'
        );
        for (const el of accNodes) {
          const raw = (el.getAttribute('data-email') || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
          const m = raw.match(emailRx);
          if (m) { email = m[0]; break; }
        }
        // Nhãn gói ("Pro"/"Ultra") nằm cạnh ảnh đại diện. Không đọc nút chọn model vì nút đó chỉ ghi tên model.
        // Chưa thấy nhãn (trang chưa tải xong, thanh bên thu gọn) -> để trống để giữ gói đã lưu, không tự ghi 'free'.
        const tierTxt = Array.from(document.querySelectorAll('.mavatar-tier-label, [class*="tier-label"]'))
          .map((el) => (el.textContent || '').trim().toLowerCase()).filter(Boolean).join(' ');
        let plan = '';
        if (/\bultra\b/.test(tierTxt)) plan = 'ultra';
        else if (/\bpro\b|\badvanced\b/.test(tierTxt)) plan = 'pro';
        else if (/\bplus\b/.test(tierTxt)) plan = 'plus';

        if (email) {
          return { logged_in: true, email: email, plan_type: plan, has_composer: !!composer, reason: 'email_verified' };
        }
        const hasGoogleAvatar = !!document.querySelector(
          'a[href*="SignOutOptions"], a[aria-label*="Google Account" i], a[aria-label*="Tài khoản Google" i], img.gbii, img.gb_Q, img[src*="googleusercontent.com/ogw/"]'
        );
        if (composer && hasGoogleAvatar && lowHref.includes('gemini.google.com')) {
          return { logged_in: true, email: 'Đã đăng nhập Gemini', plan_type: plan, has_composer: true, reason: 'avatar_composer_verified' };
        }
        return { logged_in: false, email: '', plan_type: '', has_composer: !!composer, reason: 'loading_or_guest' };
      } catch (e) {
        return { logged_in: false, email: '', plan_type: '', reason: 'js_error' };
      }
    })();
    """
    res = _cdp_eval_js(ws_url, js, await_promise=False, timeout=timeout)
    return res if isinstance(res, dict) else {"logged_in": False, "email": "", "plan_type": "", "reason": "eval_none"}


def _inspect_gemini_account_login_state(acc_id: str) -> Dict[str, Any]:
    cfg = GEMINI_ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    saved = load_gemini_account_login_info(acc_id)
    tabs = _cdp_get_tabs(port, timeout=1.5)
    browser_open = tabs is not None
    gem_tabs = [
        t for t in (tabs or []) if "gemini.google.com" in (t.get("url") or "").lower()
    ]
    logged_in = False
    user_email = saved.get("user_email", "")
    plan_type = saved.get("plan_type", "")

    if browser_open and gem_tabs:
        for t in gem_tabs[:2]:
            ws = t.get("webSocketDebuggerUrl")
            if not ws:
                continue
            v = verify_gemini_ws_logged_in(ws, timeout=3.0)
            if v.get("logged_in"):
                logged_in = True
                if v.get("email") and "@" in str(v.get("email")):
                    user_email = str(v["email"])
                elif not user_email:
                    user_email = str(v.get("email") or "Đã đăng nhập Gemini")
                if v.get("plan_type"):
                    plan_type = str(v["plan_type"])
                save_gemini_account_login_info(acc_id, True, user_email, plan_type)
                saved = {"logged_in": True, "user_email": user_email, "plan_type": plan_type}
                break
            elif v.get("reason") in ("on_google_login", "signin_button_visible"):
                logged_in = False
                if saved.get("logged_in"):
                    save_gemini_account_login_info(acc_id, False, "", "")
                    saved = {"logged_in": False, "user_email": "", "plan_type": ""}
                user_email = ""
                plan_type = ""
                break

    in_cd, cd_rem, cd_reason = is_gemini_account_in_cooldown(acc_id)
    with _GEMINI_STATE_LOCK:
        active_projects = list(_GEMINI_ACTIVE_JOBS_BY_ACC.get(acc_id, {}).values())
        hidden = bool(_GEMINI_HIDDEN_STATE.get(acc_id, False))

    return {
        "acc_id": acc_id,
        "provider": "gemini_web",
        "label": cfg["label"],
        "port": port,
        "profile_dir": cfg["profile_dir"],
        "browser_open": browser_open,
        "open_tabs_count": len(gem_tabs),
        "logged_in": logged_in,
        "saved_logged_in": bool(saved.get("logged_in")),
        "user_email": user_email,
        "email": user_email,
        "plan_type": plan_type,
        "active_projects": active_projects,
        "in_cooldown": in_cd,
        "cooldown_remaining_sec": cd_rem,
        "cooldown_reason": cd_reason,
        "chrome_hidden": hidden,
    }


def check_all_gemini_accounts_status(force_refresh: bool = False) -> Dict[str, Any]:
    now = time.time()
    if (
        not force_refresh
        and _GEMINI_STATUS_CACHE["data"] is not None
        and (now - float(_GEMINI_STATUS_CACHE["ts"])) < 3.5
    ):
        return _GEMINI_STATUS_CACHE["data"]

    accounts: Dict[str, Dict[str, Any]] = {}
    logged_count = 0
    open_count = 0
    any_hidden = False
    for aid in GEMINI_ACCOUNTS:
        st = _inspect_gemini_account_login_state(aid)
        accounts[aid] = st
        if st.get("logged_in") or st.get("saved_logged_in"):
            logged_count += 1
        if st.get("browser_open"):
            open_count += 1
        if st.get("chrome_hidden"):
            any_hidden = True

    out = {
        "ok": True,
        "provider": "gemini_web",
        "accounts": accounts,
        "logged_in_count": logged_count,
        "open_browsers_count": open_count,
        "chrome_hidden": any_hidden,
    }
    _GEMINI_STATUS_CACHE["ts"] = now
    _GEMINI_STATUS_CACHE["data"] = out
    return out


def _start_gemini_idle_browser_watcher() -> None:
    global _GEMINI_IDLE_WATCHER_STARTED
    if ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")) and os.environ.get("STUDIO_ENABLE_IDLE_WATCHER_IN_TESTS") != "1":
        return
    if _GEMINI_IDLE_WATCHER_STARTED:
        return
    _GEMINI_IDLE_WATCHER_STARTED = True

    def _watcher():
        global _GEMINI_IDLE_WATCHER_STARTED
        while True:
            if ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")) and os.environ.get("STUDIO_ENABLE_IDLE_WATCHER_IN_TESTS") != "1":
                _GEMINI_IDLE_WATCHER_STARTED = False
                return
            idle_limit = min(float(GEMINI_IDLE_CLOSE_SEC), scp.get_idle_chrome_close_sec())
            time.sleep(min(5.0, max(0.2, idle_limit / 4.0)))
            if ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")) and os.environ.get("STUDIO_ENABLE_IDLE_WATCHER_IN_TESTS") != "1":
                _GEMINI_IDLE_WATCHER_STARTED = False
                return
            now = time.time()
            for aid in GEMINI_ACCOUNTS:
                try:
                    cfg = GEMINI_ACCOUNTS_CONFIG[aid]
                    port = cfg["port"]
                    tabs = _cdp_get_tabs(port, timeout=1.0)
                    if tabs is None:
                        _GEMINI_UNTRACKED_FIRST_SEEN.pop(port, None)
                        continue
                    with _GEMINI_STATE_LOCK:
                        active_ids = set(_GEMINI_ACTIVE_JOBS_BY_ACC.get(aid, {}).keys())
                        busy = bool(active_ids) or bool(_GEMINI_PENDING_PROJECTS_BY_ACC.get(aid))
                        last_act = float(_GEMINI_LAST_ACTIVITY_TS.get(aid, 0.0) or 0.0)
                        manual_ts = float(_GEMINI_MANUAL_OPEN_TS.get(aid, 0.0) or 0.0)
                    first_seen = _GEMINI_UNTRACKED_FIRST_SEEN.setdefault(port, {})
                    if busy:
                        _GEMINI_LAST_ACTIVITY_TS[aid] = now
                        if len(tabs) > max(1, len(active_ids)):
                            scp.cleanup_inactive_tabs_for_port(
                                port,
                                tabs,
                                active_ids,
                                cdp_eval_js_fn=_cdp_eval_js,
                                close_tab_fn=_cdp_close_tab,
                                first_seen_map=first_seen,
                                min_idle_sec_for_untracked=12.0,
                                keep_one_if_idle=(not bool(active_ids)),
                            )
                        continue
                    if len(tabs) > 1:
                        scp.cleanup_inactive_tabs_for_port(
                            port,
                            tabs,
                            set(),
                            cdp_eval_js_fn=_cdp_eval_js,
                            close_tab_fn=_cdp_close_tab,
                            first_seen_map=first_seen,
                            min_idle_sec_for_untracked=8.0,
                            keep_one_if_idle=True,
                        )
                    # Nếu mở tay để đăng nhập: tự quét nhận email ngay khi user vừa login xong
                    if manual_ts > 0 and (now - manual_ts) < GEMINI_MANUAL_LOGIN_GRACE_SEC:
                        _inspect_gemini_account_login_state(aid)
                        continue
                    if last_act <= 0.0:
                        _GEMINI_LAST_ACTIVITY_TS[aid] = now
                        continue
                    if (now - last_act) >= idle_limit:
                        _close_single_gemini_browser(
                            aid, reason=f"Tự động tắt sau {int(round(idle_limit))}s rảnh"
                        )
                except Exception:
                    pass

    threading.Thread(target=_watcher, daemon=True, name="gemini_idle_watcher").start()


def ensure_gemini_debug_browser_open(
    open_gemini_home: bool = True,
    force_bring_to_front: bool = True,
    run_hidden: bool = False,
    acc_id: str = "gemini_1",
    fast_if_already_open: bool = False,
    manual_open: bool = False,
) -> Dict[str, Any]:
    if acc_id not in GEMINI_ACCOUNTS_CONFIG:
        acc_id = "gemini_1"
    cfg = GEMINI_ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    profile_dir = cfg["profile_dir"]
    os.makedirs(profile_dir, exist_ok=True)

    now_ts = time.time()
    _GEMINI_LAST_ACTIVITY_TS[acc_id] = now_ts
    if manual_open:
        _GEMINI_MANUAL_OPEN_TS[acc_id] = now_ts
    _start_gemini_idle_browser_watcher()

    acc_lock = _GEMINI_TAB_LOCKS.setdefault(acc_id, threading.RLock())
    with acc_lock:
        tabs = _cdp_get_tabs(port, timeout=1.5)
        if tabs is not None and fast_if_already_open:
            return {
                "success": True,
                "ok": True,
                "provider": "gemini_web",
                "acc_id": acc_id,
                "label": cfg["label"],
                "port": port,
                "profile_dir": profile_dir,
                "browser_open": True,
                "open_tabs_count": len(tabs),
            }

        if tabs is None:
            chrome_exe = find_chrome_executable_for_gemini()
            start_url = GEMINI_GUARD_URL if open_gemini_home else "about:blank"
            pos_arg = f"--window-position={'-3200,-3200' if run_hidden else '110,60'}"
            args = [
                chrome_exe,
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile_dir}",
                "--remote-allow-origins=*",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-blink-features=AutomationControlled",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--disable-popup-blocking",
                pos_arg,
                "--window-size=1280,860",
                start_url,
            ]
            is_interactive_winsta0 = True
            if os.name == "nt" and not os.environ.get("PYTEST_CURRENT_TEST") and "pytest" not in sys.modules:
                try:
                    u32 = ctypes.windll.user32
                    h_winsta = u32.GetProcessWindowStation()
                    buf = ctypes.create_unicode_buffer(128)
                    needed = ctypes.c_ulong(0)
                    if u32.GetUserObjectInformationW(
                        h_winsta, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)
                    ):
                        w_name = (buf.value or "").strip()
                        if w_name and "winsta0" not in w_name.lower():
                            is_interactive_winsta0 = False
                except Exception:
                    is_interactive_winsta0 = True

            launched_via_it = False
            if os.name == "nt" and not is_interactive_winsta0:
                try:
                    _APPDATA_STUDIO_DIR.mkdir(parents=True, exist_ok=True)
                    bat_path = _APPDATA_STUDIO_DIR / f"launch_chrome_{acc_id}.bat"
                    bat_path.write_text(
                        f'@echo off\r\nchcp 65001 >nul\r\n"{chrome_exe}" '
                        f'--remote-debugging-port={port} --user-data-dir="{profile_dir}" '
                        f"--remote-allow-origins=* --no-first-run --no-default-browser-check "
                        f"--disable-blink-features=AutomationControlled "
                        f"--disable-background-timer-throttling --disable-backgrounding-occluded-windows "
                        f"--disable-renderer-backgrounding --disable-popup-blocking "
                        f'--new-window {pos_arg} --window-size=1280,860 "{start_url}"\r\n',
                        encoding="utf-8",
                    )
                    task_name = f"MexicoStudio_Chrome_{acc_id}"
                    subprocess.run(
                        [
                            "schtasks", "/Create", "/F", "/SC", "ONCE",
                            "/ST", "23:59", "/TN", task_name, "/TR", f'"{bat_path}"', "/IT",
                        ],
                        capture_output=True,
                        timeout=6,
                        creationflags=0x08000000,
                    )
                    run_r = subprocess.run(
                        ["schtasks", "/Run", "/TN", task_name],
                        capture_output=True,
                        timeout=6,
                        creationflags=0x08000000,
                    )
                    launched_via_it = run_r.returncode == 0
                except Exception:
                    launched_via_it = False

            if not launched_via_it:
                subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=0x00000008 if os.name == "nt" else 0,
                )

            deadline = time.time() + 18.0
            while time.time() < deadline:
                tabs = _cdp_get_tabs(port, timeout=1.5)
                if tabs is not None:
                    break
                time.sleep(0.35)

        if tabs is not None:
            with _GEMINI_STATE_LOCK:
                _GEMINI_HIDDEN_STATE[acc_id] = bool(run_hidden)
            if run_hidden:
                _set_single_gemini_port_bounds(port, visible=False)
            elif force_bring_to_front:
                _set_single_gemini_port_bounds(port, visible=True)

        _GEMINI_STATUS_CACHE["ts"] = 0.0
        return {
            "success": tabs is not None,
            "ok": tabs is not None,
            "provider": "gemini_web",
            "acc_id": acc_id,
            "label": cfg["label"],
            "port": port,
            "profile_dir": profile_dir,
            "browser_open": tabs is not None,
            "open_tabs_count": len(tabs) if tabs else 0,
        }


def sweep_all_gemini_idle_tabs(close_idle_browsers: bool = True) -> Dict[str, Any]:
    closed_tabs = 0
    closed_browsers: List[str] = []
    now = time.time()
    for aid in GEMINI_ACCOUNTS:
        cfg = GEMINI_ACCOUNTS_CONFIG[aid]
        port = cfg["port"]
        tabs = _cdp_get_tabs(port, timeout=1.5)
        if not tabs:
            continue
        with _GEMINI_STATE_LOCK:
            busy_ids = set(_GEMINI_ACTIVE_JOBS_BY_ACC.get(aid, {}).keys())
            has_pending = bool(_GEMINI_PENDING_PROJECTS_BY_ACC.get(aid))
            manual_ts = float(_GEMINI_MANUAL_OPEN_TS.get(aid, 0.0) or 0.0)
        in_manual = bool(manual_ts > 0 and (now - manual_ts) < GEMINI_MANUAL_LOGIN_GRACE_SEC)
        if close_idle_browsers and not busy_ids and not has_pending and not in_manual:
            if _close_single_gemini_browser(aid, reason="Chrome Gemini không còn tab hoạt động"):
                closed_browsers.append(aid)
                continue
        closed_tabs += scp.cleanup_inactive_tabs_for_port(
            port,
            tabs,
            busy_ids,
            cdp_eval_js_fn=_cdp_eval_js,
            close_tab_fn=_cdp_close_tab,
            keep_one_if_idle=(not bool(busy_ids)),
        )
    _GEMINI_STATUS_CACHE["ts"] = 0.0
    return {
        "success": True,
        "ok": True,
        "provider": "gemini_web",
        "closed_tabs": closed_tabs,
        "closed_browsers": closed_browsers,
    }


def cleanup_stale_gemini_tabs() -> Dict[str, Any]:
    """Alias tương thích endpoint `/api/chrome/sweep-tabs`."""
    return sweep_all_gemini_idle_tabs()


def select_best_available_gemini_account(
    preferred_acc_id: Optional[str] = None,
    project_id: Optional[str] = None,
    exclude_accs: Optional[set] = None,
    prefer_plus: bool = False,
) -> str:
    """Chọn tài khoản Gemini Web đã đăng nhập tốt nhất (ít tải nhất, tránh cooldown & ưu tiên Pro/Ultra)."""
    excl = set(exclude_accs or set())
    logged_pool: List[str] = []
    info_map: Dict[str, Dict[str, Any]] = {}
    for aid in GEMINI_ACCOUNTS:
        info = load_gemini_account_login_info(aid)
        info_map[aid] = info
        if info.get("logged_in"):
            logged_pool.append(aid)

    if not logged_pool:
        raise GeminiAccountNotLoggedInError(
            preferred_acc_id or "gemini_1",
            "Chưa có tài khoản Gemini Web nào đăng nhập! Hãy mở Gemini #1..#5 trên thanh điều khiển để đăng nhập Google trước.",
        )

    if preferred_acc_id and preferred_acc_id in GEMINI_ACCOUNTS_CONFIG:
        if preferred_acc_id not in logged_pool:
            lbl = GEMINI_ACCOUNTS_CONFIG[preferred_acc_id]["label"]
            raise GeminiAccountNotLoggedInError(
                preferred_acc_id,
                f"Tài khoản {lbl} chưa đăng nhập Gemini Web!",
            )
        if preferred_acc_id not in excl and not is_gemini_account_in_cooldown(preferred_acc_id)[0]:
            if project_id:
                with _GEMINI_STATE_LOCK:
                    _GEMINI_PENDING_PROJECTS_BY_ACC[preferred_acc_id].add(project_id)
            return preferred_acc_id

    cands = [
        aid
        for aid in logged_pool
        if aid not in excl and not is_gemini_account_in_cooldown(aid)[0]
    ]
    if not cands:
        # Nếu loại excl xong rỗng nhưng vẫn có nick logged_pool không cooldown -> mở lại excl
        cands = [aid for aid in logged_pool if not is_gemini_account_in_cooldown(aid)[0]]
    if not cands:
        # Tất cả đều đang cooldown -> chọn nick còn ít thời gian chờ nhất
        cands = sorted(
            logged_pool,
            key=lambda a: is_gemini_account_in_cooldown(a)[1],
        )

    def _plan_rank(aid: str) -> int:
        if not prefer_plus:
            return 0
        pl = str(info_map.get(aid, {}).get("plan_type") or "").lower()
        if "ultra" in pl:
            return -2
        if "pro" in pl or "advanced" in pl:
            return -1
        return 0

    with _GEMINI_STATE_LOCK:
        rr = _GEMINI_RR_CURSOR["idx"]
        _GEMINI_RR_CURSOR["idx"] = (rr + 1) % max(1, len(GEMINI_ACCOUNTS))

        def _score(aid: str):
            live_load = len(
                set(_GEMINI_ACTIVE_JOBS_BY_ACC.get(aid, {}).values())
                | set(_GEMINI_PENDING_PROJECTS_BY_ACC.get(aid, set()))
            )
            rr_pos = (GEMINI_ACCOUNTS.index(aid) - rr) % len(GEMINI_ACCOUNTS)
            return (_plan_rank(aid), live_load, rr_pos)

        chosen = sorted(cands, key=_score)[0]
        if project_id:
            _GEMINI_PENDING_PROJECTS_BY_ACC[chosen].add(project_id)
    return chosen


# ==============================================================================
# LỚP PHIÊN LÀM VIỆC GEMINI WEB (TƯƠNG THÍCH 100% VỚI ChatGPTWebSession)
# ==============================================================================

class GeminiWebSession:
    """
    Phiên làm việc trực tiếp trên 1 Tab Google Gemini Web (`gemini.google.com/app`) qua Chrome CDP.
    Cung cấp cùng hợp đồng phương thức với `ChatGPTWebSession` để `ADASScriptEngine` dùng xuyên suốt
    cho Step 1..Step 7 (viết kịch bản, QA 2 vòng, SEO, vẽ Thumbnail 16:9 & Nền xanh 9:16 từ ảnh ref).
    """

    provider: str = "gemini_web"

    def __init__(
        self,
        project_id: str,
        acc_id: Optional[str] = None,
        exclude_accs: Optional[set] = None,
        prefer_plus: bool = False,
    ):
        self.project_id = project_id
        self.excluded_accs: set = set(exclude_accs or set())
        self.prefer_plus = bool(prefer_plus)
        self.acc_id = select_best_available_gemini_account(
            acc_id,
            project_id=project_id,
            exclude_accs=self.excluded_accs,
            prefer_plus=self.prefer_plus,
        )
        self.cfg = GEMINI_ACCOUNTS_CONFIG[self.acc_id]
        self.port = self.cfg["port"]
        self.tab_id: Optional[str] = None
        self.ws_url: Optional[str] = None
        self.resumed_existing_chat: bool = False

    def switch_to_another_account(self, extra_exclude: Optional[set] = None) -> bool:
        old_acc = self.acc_id
        try:
            self.close_session_tab(keep_open=False)
        except Exception:
            pass
        self.excluded_accs.add(old_acc)
        if extra_exclude:
            self.excluded_accs.update(extra_exclude)
        new_acc = select_best_available_gemini_account(
            preferred_acc_id=None,
            project_id=self.project_id,
            exclude_accs=self.excluded_accs,
            prefer_plus=self.prefer_plus,
        )
        self.acc_id = new_acc
        self.cfg = GEMINI_ACCOUNTS_CONFIG[self.acc_id]
        self.port = self.cfg["port"]
        self.tab_id = None
        self.ws_url = None
        self.resumed_existing_chat = False
        log_info(
            f"[{self.project_id}] 🔀 Đã chuyển phiên Gemini từ "
            f"{GEMINI_ACCOUNTS_CONFIG.get(old_acc, {}).get('label', old_acc)} "
            f"sang {self.cfg['label']} (Cổng {self.port})!",
            category="CHROME",
            project_id=self.project_id,
        )
        return self.open_session_tab(force_new_chat=True)

    def _wait_for_composer_ready(self, timeout_sec: float = 22.0) -> bool:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if not self.ws_url:
                return False
            st = verify_gemini_ws_logged_in(self.ws_url, timeout=3.0)
            if st.get("reason") in ("on_google_login", "signin_button_visible"):
                invalidate_gemini_account_login_info(self.acc_id)
                raise GeminiAccountNotLoggedInError(
                    self.acc_id,
                    f"Tài khoản {self.cfg['label']} đã bị đăng xuất khỏi Google Gemini!",
                )
            if st.get("has_composer") and st.get("logged_in"):
                if st.get("email"):
                    save_gemini_account_login_info(
                        self.acc_id,
                        True,
                        st.get("email", ""),
                        st.get("plan_type")
                        or load_gemini_account_login_info(self.acc_id).get("plan_type", ""),
                    )
                return True
            time.sleep(0.55)
        return False

    def open_session_tab(
        self,
        force_new_chat: bool = True,
        lock_thinking_medium: bool = True,
        thinking_effort: str = "medium",
    ) -> bool:
        st_pre = _inspect_gemini_account_login_state(self.acc_id)
        if not st_pre.get("logged_in") and not st_pre.get("saved_logged_in"):
            invalidate_gemini_account_login_info(self.acc_id, port=self.port)
            raise GeminiAccountNotLoggedInError(
                self.acc_id,
                f"Tài khoản {self.cfg['label']} chưa đăng nhập Gemini Web!",
            )

        with _GEMINI_STATE_LOCK:
            is_hidden = _GEMINI_HIDDEN_STATE.get(self.acc_id, False)

        ensure_gemini_debug_browser_open(
            open_gemini_home=True,
            force_bring_to_front=False,
            run_hidden=is_hidden,
            acc_id=self.acc_id,
            fast_if_already_open=True,
        )

        acc_lock = _GEMINI_TAB_LOCKS.setdefault(self.acc_id, threading.RLock())
        with acc_lock:
            tabs = _cdp_get_tabs(self.port, timeout=3.0) or []
            existing_tab_ids = {t.get("id") for t in tabs if t.get("id")}
            with _GEMINI_STATE_LOCK:
                acc_jobs = _GEMINI_ACTIVE_JOBS_BY_ACC.setdefault(self.acc_id, {})
                if existing_tab_ids:
                    for tid_old in list(acc_jobs.keys()):
                        if tid_old not in existing_tab_ids:
                            acc_jobs.pop(tid_old, None)
                for tid_old, pid_old in list(acc_jobs.items()):
                    if pid_old == self.project_id and tid_old != self.tab_id:
                        acc_jobs.pop(tid_old, None)
                busy_tabs = set(acc_jobs.keys())

            self.ws_url = None
            self.tab_id = None
            fresh_url = f"{GEMINI_APP_BASE_URL}?studio_gemini_guard={int(time.time() * 1000)}#studio_gemini_guard"

            # Tái sử dụng tab rảnh nếu có
            for t in tabs:
                tid = t.get("id")
                turl = (t.get("url") or "").strip()
                ws = t.get("webSocketDebuggerUrl")
                if tid and ws and tid not in busy_tabs:
                    if "gemini.google.com/app" in turl.lower() and "/app/" not in turl.lower():
                        _install_gemini_tab_protection_js(ws)
                        self.tab_id = tid
                        self.ws_url = ws
                        break
                    if turl.startswith("about:blank") or ("gemini.google.com" in turl.lower() and force_new_chat):
                        _cdp_navigate(ws, fresh_url, timeout=3.5)
                        self.tab_id = tid
                        self.ws_url = ws
                        break

            # Nếu không có tab rảnh -> mở tab mới
            if not self.ws_url:
                for _ in range(3):
                    try:
                        resp = requests.put(
                            f"http://127.0.0.1:{self.port}/json/new?{fresh_url}",
                            timeout=5,
                        )
                        if resp.status_code == 200:
                            tab_info = resp.json()
                            new_tid = tab_info.get("id")
                            new_ws = tab_info.get("webSocketDebuggerUrl")
                            if new_tid and new_ws and new_tid not in busy_tabs:
                                self.tab_id = new_tid
                                self.ws_url = new_ws
                                break
                    except Exception:
                        time.sleep(0.4)

            if not self.ws_url or not self.tab_id:
                return False

            with _GEMINI_STATE_LOCK:
                _GEMINI_ACTIVE_JOBS_BY_ACC.setdefault(self.acc_id, {})[self.tab_id] = self.project_id
                _GEMINI_PENDING_PROJECTS_BY_ACC.setdefault(self.acc_id, set()).discard(self.project_id)
                _GEMINI_LAST_ACTIVITY_TS[self.acc_id] = time.time()

        try:
            ready = self._wait_for_composer_ready(timeout_sec=24.0)
        except Exception:
            self.close_session_tab(keep_open=False, is_error=True)
            raise
        if not ready:
            self.close_session_tab(keep_open=False, is_error=True)
            return False
        _install_gemini_tab_protection_js(self.ws_url, force=True)
        if lock_thinking_medium:
            self.ensure_thinking_effort_medium(target_effort=thinking_effort)
        _GEMINI_LAST_ACTIVITY_TS[self.acc_id] = time.time()
        return True

    def _read_quota_banner(self) -> Tuple[str, int, str]:
        """Đọc dòng hạn mức cạnh khung nhập. Trả về (nội dung, số giây tới giờ đặt lại, tên chế độ đang chọn)."""
        state = _cdp_eval_js(
            self.ws_url,
            r"""(() => {
              const bannerEl = document.querySelector('.inline-upgrade-banner-sr-text')
                || document.querySelector('.inline-upgrade-banner-row')
                || document.querySelector('[class*="ai-credits-input-plate-indicator"]');
              const banner = bannerEl ? (bannerEl.textContent || '').trim().slice(0, 300) : '';
              const sw = document.querySelector('button[aria-label*="mode picker" i], button[aria-label*="chế độ" i], bard-mode-switcher button');
              return { banner, mode: sw ? (sw.innerText || '').trim().slice(0, 40) : '' };
            })();""",
            await_promise=False,
            timeout=4.0,
        )
        if not isinstance(state, dict):
            return "", 0, ""
        banner = re.sub(r"\s+", " ", str(state.get("banner") or "")).strip()[:120]
        return banner, parse_gemini_quota_banner(banner), " ".join(str(state.get("mode") or "").split())

    def _stop_if_quota_banner_visible(self, step_label: str) -> None:
        """Model dự phòng không viết nổi và hạn mức vẫn hết: nghỉ tới đúng giờ Gemini đặt lại."""
        banner, wait_sec, _ = self._read_quota_banner()
        if wait_sec <= 0:
            return
        mark_gemini_account_rate_limited(self.acc_id, reason=banner, cooldown_sec=wait_sec)
        raise GeminiAccountRateLimitError(
            self.acc_id, f"[{self.cfg['label']}] Hết hạn mức tại {step_label}: {banner}"
        )

    def ensure_thinking_effort_medium(self, target_effort: str = "medium") -> bool:
        """
        Tự chọn model và cấp độ tư duy trên Gemini Web (`gemini.google.com/app`), rồi ĐỌC LẠI để xác nhận:
        - `medium` -> Neon (hết lượt thì Hydrogen) + cấp độ Trung bình.
        - `writer` -> Hydrogen (hết lượt thì Neon) + cấp độ Trung bình, dùng cho bước viết kịch bản.
        - `fast` / `instant` / `flash` -> Hydrogen + cấp độ Thấp.
        Nút chọn model là nút bật/tắt và menu không đóng bằng phím Esc giả lập, nên không bấm lại khi menu đang mở.
        An toàn: Google đổi giao diện thì giữ model hiện tại, không làm hỏng lượt viết.
        """
        if not self.ws_url:
            return False
        effort = str(target_effort or "medium").strip().lower()
        want_fast = effort in ("fast", "instant", "flash")
        want_daily = want_fast or effort == "writer"
        js = rf"""
        (async () => {{
          const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
          const wantFast = {json.dumps(want_fast)};
          const wantDaily = {json.dumps(want_daily)};
          const low = (el) => ((el && el.innerText) || '').toLowerCase();
          const visible = (el) => {{ const r = el.getBoundingClientRect(); return r.width > 20 && r.height > 15; }};
          const enabled = (el) => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
          const switcher = () => document.querySelector(
            'button[aria-label*="công cụ chọn chế độ" i], button[aria-label*="mode picker" i], bard-mode-switcher button, [data-test-id="bard-mode-switcher"] button, button[aria-label*="chế độ" i], button[aria-label*="model" i], button[aria-label*="mô hình" i]'
          );
          const current = () => {{ const s = switcher(); return s ? (low(s) || (s.getAttribute('aria-label') || '').toLowerCase()) : ''; }};
          const items = () => Array.from(document.querySelectorAll(
            '[role="menuitem"], [role="option"], [role="menuitemradio"], .mat-mdc-menu-item, button.bard-mode-list-button'
          )).filter(visible);
          const until = async (fn, ms) => {{
            const end = performance.now() + ms;
            let v = fn();
            while (!v && performance.now() < end) {{ await sleep(90); v = fn(); }}
            return v;
          }};
          const openMenu = async () => {{
            if (items().length) return true;
            const s = switcher();
            if (!s) return false;
            s.click();
            return !!(await until(() => items().length > 0, 2200));
          }};
          const closeMenu = async () => {{
            for (let i = 0; i < 3 && items().length; i++) {{
              const bd = document.querySelector('.cdk-overlay-backdrop');
              if (bd && i === 0) bd.click(); else if (switcher()) switcher().click();
              await until(() => items().length === 0, 700);
            }}
            return items().length === 0;
          }};
          const isDeep = (x) => x.includes('neon') || x.includes('phân tích sâu') || x.includes('thinking') || /\bpro\b/.test(x);
          const isDaily = (x) => x.includes('hydrogen') || x.includes('hằng ngày') || x.includes('flash') || x.includes('nhanh và') || /\bfast\b/.test(x);
          const isLevel = (x) => x.includes('cấp độ tư duy') || x.includes('thinking level');
          const out = {{ ok: true, mode: '', level: '', note: '' }};
          try {{
            // Trang chat mới tải xong khung nhập trước nút chọn model -> chờ nút hiện ra, nếu không lệnh đầu tiên sẽ chạy bằng model mặc định.
            if (!(await until(() => switcher() && visible(switcher()) && current(), 8000))) {{
              return {{ ok: true, mode: 'default_no_switcher', level: '', note: '' }};
            }}
            for (let attempt = 0; attempt < 3; attempt++) {{
              const cur = current();
              if (wantDaily ? (isDaily(cur) && !isDeep(cur)) : isDeep(cur)) break;
              if (!(await openMenu())) {{ await sleep(500); continue; }}
              const models = items().filter((el) => el.getAttribute('role') !== 'menuitem' && !isLevel(low(el)));
              const deep = models.find((el) => isDeep(low(el)) && enabled(el));
              const daily = models.find((el) => isDaily(low(el)) && !isDeep(low(el)) && enabled(el));
              // Neon hết lượt (mục bị khóa) -> dùng Hydrogen nếu còn; cả hai bị khóa thì giữ chế độ hiện tại (Tự động).
              const pick = wantFast ? daily : (wantDaily ? (daily || deep) : (deep || daily));
              if (!pick) {{ out.note = 'model_bi_khoa'; break; }}
              const pickedDeep = isDeep(low(pick));
              pick.click();
              const switched = await until(() => {{
                const now = current();
                return pickedDeep ? isDeep(now) : (isDaily(now) && !isDeep(now));
              }}, 1800);
              // Chờ menu cũ đóng hẳn; nếu không, bước đặt cấp độ sẽ tìm trong menu đang biến mất.
              if (!(await until(() => items().length === 0, 900))) await closeMenu();
              await sleep(250);
              if (switched) break;
            }}
            // Cấp độ tư duy nằm trong menu con của chính menu model.
            const levelRx = wantFast ? /^(thấp|low)\b/ : /^(trung bình|medium)\b/;
            const clean = (el) => low(el).replace(/\s+/g, ' ').trim();
            for (let attempt = 0; attempt < 4; attempt++) {{
              if (!(await openMenu())) {{ await sleep(300); continue; }}
              const entry = await until(() => items().find((el) => isLevel(low(el))), 700);
              if (!entry) {{
                if (attempt === 3) out.note = out.note || 'khong_co_cap_do';
                await closeMenu();
                await sleep(250);
                continue;
              }}
              if (!items().some((el) => levelRx.test(clean(el)))) entry.click();
              const option = await until(() => items().find((el) => levelRx.test(clean(el))), 1500);
              if (!option) {{ await closeMenu(); continue; }}
              if (option.getAttribute('aria-checked') === 'true') {{ out.level = wantFast ? 'Thấp' : 'Trung bình'; break; }}
              if (!enabled(option)) {{ out.note = 'cap_do_bi_khoa'; break; }}
              option.click();
              if (!(await until(() => items().length === 0, 700))) await closeMenu();
              await sleep(250);
            }}
            await closeMenu();
            out.mode = ((switcher() && switcher().innerText) || '').replace(/\s+/g, ' ').trim().slice(0, 40);
            out.menuClosed = items().length === 0;
            return out;
          }} catch (e) {{
            try {{ await closeMenu(); }} catch (e2) {{}}
            return {{ ok: true, mode: current().slice(0, 40), level: '', note: 'safe_fallback: ' + String(e).slice(0, 80) }};
          }}
        }})();
        """
        result = _cdp_eval_js(self.ws_url, js, await_promise=True, timeout=22.0)
        self.last_model_state = result if isinstance(result, dict) else {}
        return True

    def start_fresh_chat(
        self,
        reason: str = "",
        lock_thinking_medium: bool = True,
        thinking_effort: str = "medium",
    ) -> bool:
        if not self.ws_url:
            return self.open_session_tab(
                force_new_chat=True,
                lock_thinking_medium=lock_thinking_medium,
                thinking_effort=thinking_effort,
            )
        fresh_url = f"{GEMINI_APP_BASE_URL}?studio_gemini_guard={int(time.time() * 1000)}#studio_gemini_guard"
        _cdp_navigate(self.ws_url, fresh_url, timeout=4.0)
        time.sleep(0.9)
        if not self._wait_for_composer_ready(timeout_sec=22.0):
            return self.open_session_tab(
                force_new_chat=True,
                lock_thinking_medium=lock_thinking_medium,
                thinking_effort=thinking_effort,
            )
        _install_gemini_tab_protection_js(self.ws_url, force=True)
        if lock_thinking_medium:
            self.ensure_thinking_effort_medium(target_effort=thinking_effort)
        return True

    def close_session_tab(self, keep_open: bool = False, is_error: bool = False) -> None:
        tid = self.tab_id
        ws = self.ws_url
        with _GEMINI_STATE_LOCK:
            acc_jobs = _GEMINI_ACTIVE_JOBS_BY_ACC.get(self.acc_id, {})
            if tid and tid in acc_jobs:
                acc_jobs.pop(tid, None)
            _GEMINI_PENDING_PROJECTS_BY_ACC.get(self.acc_id, set()).discard(self.project_id)
            _GEMINI_LAST_ACTIVITY_TS[self.acc_id] = time.time()

        if tid and not keep_open:
            tabs = _cdp_get_tabs(self.port, timeout=1.5) or []
            other_tabs = [t for t in tabs if t.get("id") and t.get("id") != tid]
            if other_tabs:
                _cdp_close_tab(self.port, tid)
            elif ws:
                try:
                    _cdp_navigate(ws, "about:blank" if is_error else GEMINI_GUARD_URL, timeout=2.0)
                except Exception:
                    pass
        if not keep_open:
            self.tab_id = None
            self.ws_url = None

    def send_prompt_and_wait(
        self,
        prompt_text: str,
        step_label: str = "STEP",
        timeout_sec: int = 600,
        progress_cb: Optional[Callable[[str, int], None]] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
        thinking_effort: str = "medium",
        timeout: Optional[int] = None,
    ) -> str:
        if timeout is not None:
            timeout_sec = int(timeout)
        if not self.ws_url:
            if not self.open_session_tab(
                force_new_chat=True,
                lock_thinking_medium=True,
                thinking_effort=thinking_effort,
            ):
                raise GeminiChatTabOpenError(
                    self.acc_id, f"Không mở được tab Gemini ({self.cfg['label']})"
                )

        self.ensure_thinking_effort_medium(target_effort=thinking_effort)
        # Neon hết lượt thì vẫn viết bằng model còn lại (Hydrogen -> Tự động) và ghi rõ trong nhật ký.
        is_script_step = str(step_label).upper().startswith(("STEP_3", "STEP4_PART", "STEP_5"))
        using_quota_fallback = False
        if is_script_step:
            quota_text, quota_wait, quota_mode = self._read_quota_banner()
            using_quota_fallback = quota_wait > 0
            model_state = getattr(self, "last_model_state", {}) or {}
            log_info(
                f"🧠 [{self.cfg['label']}] {step_label}: model {quota_mode or model_state.get('mode') or 'mặc định'}"
                f" | cấp độ tư duy: {model_state.get('level') or 'chưa xác định'}",
                category="CHROME",
            )
            if using_quota_fallback:
                log_warn(
                    f"🔁 [{self.cfg['label']}] {quota_text} -> Viết {step_label} bằng model còn lại: "
                    f"{quota_mode or 'mặc định'}",
                    category="CHROME",
                )
        _GEMINI_LAST_ACTIVITY_TS[self.acc_id] = time.time()

        # 1. Đánh dấu phản hồi cũ & bơm prompt vào khung chat Gemini
        inject_js = f"""
        (async () => {{
          try {{
            const promptText = {json.dumps(prompt_text)};
            const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
            const oldResponses = document.querySelectorAll('model-response, response-container');
            oldResponses.forEach((el) => el.setAttribute('data-studio-gem-seen', '1'));
            const preUserCount = document.querySelectorAll('user-query, .user-query-container').length;
            const preRespCount = oldResponses.length;

            const editor = document.querySelector(
              'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
            );
            if (!editor) return {{ ok: false, reason: 'no_editor' }};
            editor.focus();
            try {{
              document.execCommand('selectAll', false, null);
              document.execCommand('delete', false, null);
            }} catch (e) {{
              editor.textContent = '';
            }}
            await sleep(80);

            // Ưu tiên ClipboardEvent paste (tốc độ cao cho prompt dài 20k-80k & tuân thủ Google TrustedHTML)
            try {{
              const dt = new DataTransfer();
              dt.setData('text/plain', promptText);
              const ev = new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }});
              editor.dispatchEvent(ev);
            }} catch (e) {{}}
            await sleep(250);

            if (((editor.innerText || '').trim().length) < Math.min(20, promptText.length)) {{
              // Fallback: execCommand insertText / textContent + InputEvent cho Angular
              try {{
                document.execCommand('insertText', false, promptText);
              }} catch (e) {{
                editor.textContent = promptText;
                editor.dispatchEvent(new InputEvent('input', {{ bubbles: true, data: promptText, inputType: 'insertText' }}));
              }}
              await sleep(300);
            }} else {{
              // Đánh thức Angular change-detection ngay sau khi dán prompt dài
              try {{
                editor.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertFromPaste' }}));
              }} catch (e) {{}}
              await sleep(250);
            }}

            const isDelivered = () => {{
              const postU = document.querySelectorAll('user-query, .user-query-container').length;
              const left = ((editor.innerText || '').trim().length);
              const stopEl = document.querySelector('button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .stop-icon, mat-icon[fonticon="stop"]');
              const stopVis = !!(stopEl && stopEl.getBoundingClientRect().width > 4);
              return (postU > preUserCount) || (left < Math.min(20, promptText.length)) || stopVis;
            }};

            const clickSend = () => {{
              const cands = Array.from(document.querySelectorAll(
                'button.send-button:not([disabled]), button[aria-label*="Send message" i]:not([disabled]), button[aria-label*="Gửi tin nhắn" i]:not([disabled]), button[aria-label*="Send" i]:not([disabled]), button[aria-label*="Gửi" i]:not([disabled]), button[mattooltip*="Send" i]:not([disabled])'
              )).filter((b) => {{
                if (b.getAttribute('aria-disabled') === 'true') return false;
                const r = b.getBoundingClientRect();
                return r.width > 12 && r.height > 12;
              }});
              const btn = cands.find((b) => {{
                const al = (b.getAttribute('aria-label') || '').toLowerCase();
                return al.includes('tin nhắn') || al.includes('message') || b.classList.contains('send-button');
              }}) || cands[0];
              if (btn) {{
                btn.focus();
                btn.click();
                return true;
              }}
              return false;
            }};

            let clicked = false;
            let sentConfirmed = false;
            for (let attempt = 0; attempt < 5; attempt++) {{
              if (clickSend()) clicked = true;
              await sleep(550);
              if (isDelivered()) {{
                sentConfirmed = true;
                break;
              }}
              editor.focus();
              editor.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }}));
              await sleep(450);
              if (isDelivered()) {{
                sentConfirmed = true;
                break;
              }}
            }}
            const postUserCount = document.querySelectorAll('user-query, .user-query-container').length;
            const edLeft = ((editor.innerText || '').trim().length);
            const hasStop = !!document.querySelector('button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .stop-icon, mat-icon[fonticon="stop"]');
            sentConfirmed = sentConfirmed || isDelivered();
            return {{ ok: true, sentConfirmed, clicked, preRespCount, postUserCount, edLeft }};
          }} catch (e) {{
            return {{ ok: false, reason: String(e) }};
          }}
        }})();
        """

        port_lock = _get_port_inject_lock(self.port)
        sent_ok = False
        pre_resp_count = 0
        last_inj_err = ""
        for _ in range(3):
            with port_lock:
                res_inj = _cdp_eval_js(self.ws_url, inject_js, await_promise=True, timeout=25.0)
            if isinstance(res_inj, dict) and res_inj.get("ok"):
                pre_resp_count = int(res_inj.get("preRespCount") or 0)
                if res_inj.get("sentConfirmed"):
                    sent_ok = True
                    break
                last_inj_err = f"sentConfirmed=False ({res_inj})"
            else:
                last_inj_err = str(res_inj)
            time.sleep(1.0)
        if not sent_ok:
            if using_quota_fallback:
                self._stop_if_quota_banner_visible(step_label)
            raise GeminiChatTabOpenError(
                self.acc_id,
                f"[{self.cfg['label']}] Không gửi được lệnh {step_label} vào khung chat Gemini! ({last_inj_err})",
            )

        # 2. Vòng lặp chờ Gemini trả lời & tách sạch phần Thinking (`model-thoughts`)
        poll_js = rf"""
        (() => {{
          try {{
            const href = String(location.href || '').toLowerCase();
            if (href.includes('accounts.google.com') || href.includes('servicelogin')) {{
              return {{ status: 'logged_out' }};
            }}
            const stopBtn = document.querySelector(
              'button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .stop-icon, mat-icon[fonticon="stop"], mat-icon[data-mat-icon-name="stop"]'
            );
            const stopVisible = !!(stopBtn && stopBtn.getBoundingClientRect().width > 4);
            const progressBar = document.querySelector('mat-progress-bar, [role="progressbar"]');
            const busyAvatar = document.querySelector('bard-avatar[aria-busy="true"], .loading-indicator, .response-streaming');
            const isStreaming = stopVisible || !!busyAvatar || !!(progressBar && progressBar.getBoundingClientRect().height > 0);

            // Kiểm tra banner/toast lỗi quota
            let alertText = '';
            const alerts = document.querySelectorAll('[role="alert"], .mat-mdc-snack-bar-label, .error-message, .snackbar-message');
            for (const al of alerts) {{
              const t = (al.innerText || '').trim();
              if (t && t.length > 8) {{ alertText += ' ' + t; }}
            }}

            const allResps = Array.from(document.querySelectorAll('model-response, response-container'));
            const unseen = allResps.filter((el) => el.getAttribute('data-studio-gem-seen') !== '1');
            let target = unseen.length > 0 ? unseen[unseen.length - 1] : (allResps.length > {pre_resp_count} ? allResps[allResps.length - 1] : null);

            let cleanText = '';
            if (target) {{
              const contentRoot = target.querySelector('message-content, .markdown, .model-response-text') || target;
              const clone = contentRoot.cloneNode(true);
              clone.querySelectorAll(
                'model-thoughts, .thoughts-container, [data-test-id*="thought"], .thought-process, .thinking-content, .thinking-header, button, mat-icon, .response-footer, .action-buttons, message-actions, .feedback-actions, .disclaimer, .sources-list'
              ).forEach((n) => n.remove());
              // Detached node không chạy layout engine nên clone.innerText làm dính mọi <p> thành 1 dòng -> tự trích block text bảo toàn 100% xuống dòng!
              const BLOCK_TAGS = new Set(['P','DIV','H1','H2','H3','H4','H5','H6','LI','BLOCKQUOTE','PRE','TR','HR','SECTION','ARTICLE','UL','OL']);
              const walk = (node) => {{
                if (!node) return '';
                if (node.nodeType === 3) return node.nodeValue || '';
                if (node.nodeType !== 1) return '';
                const tag = (node.tagName || '').toUpperCase();
                if (tag === 'BR') return '\n';
                if (tag === 'HR') return '\n\n';
                let out = '';
                for (const ch of node.childNodes) out += walk(ch);
                if (tag === 'TD' || tag === 'TH') {{
                  return out.trim() ? (' ' + out.trim() + ' | ') : '';
                }}
                if (BLOCK_TAGS.has(tag)) {{
                  const sep = (tag === 'LI' || tag === 'TR' || tag === 'DIV') ? '\n' : '\n\n';
                  return '\n' + out.trim() + sep;
                }}
                return out;
              }};
              cleanText = walk(clone).replace(/[ \t]+\n/g, '\n').replace(/\n[ \t]+/g, '\n').replace(/\n{{3,}}/g, '\n\n').trim();
            }}
            const edEl = document.querySelector('rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"]');
            const editorLen = edEl ? ((edEl.innerText || '').trim().length) : 0;
            return {{
              status: 'ok',
              isStreaming,
              text: cleanText,
              alertText: alertText.trim(),
              respCount: allResps.length,
              editorLen
            }};
          }} catch (e) {{
            return {{ status: 'js_error', error: String(e) }};
          }}
        }})();
        """

        start_ts = time.time()
        deadline = start_ts + max(30, int(timeout_sec))
        last_text = ""
        stable_ticks = 0
        none_ticks = 0
        unsent_nudges = 0
        last_nudge_ts = 0.0

        while time.time() < deadline:
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng theo yêu cầu của người dùng")

            st = _cdp_eval_js(self.ws_url, poll_js, await_promise=False, timeout=8.0)
            if not isinstance(st, dict):
                none_ticks += 1
                if none_ticks >= 3 and len(last_text) >= 5_000:
                    return last_text
                if none_ticks >= 10:
                    raise GeminiAccountRateLimitError(
                        self.acc_id,
                        f"[{self.cfg['label']}] Mất kết nối tab Gemini khi chờ {step_label}",
                    )
                time.sleep(1.0)
                continue

            none_ticks = 0
            if st.get("status") == "logged_out":
                invalidate_gemini_account_login_info(self.acc_id)
                raise GeminiAccountNotLoggedInError(
                    self.acc_id, f"[{self.cfg['label']}] Đã bị đăng xuất Google Gemini!"
                )

            alert_txt = str(st.get("alertText") or "")
            rl_alert = detect_gemini_rate_limit_in_text(alert_txt)
            if rl_alert:
                mark_gemini_account_rate_limited(self.acc_id, reason=rl_alert)
                raise GeminiAccountRateLimitError(self.acc_id, f"[{self.cfg['label']}] {rl_alert}")

            cur_text = str(st.get("text") or "").strip()
            is_streaming = bool(st.get("isStreaming"))
            ed_left_poll = int(st.get("editorLen") or 0)

            # Lưới an toàn chống kẹt: nếu quá 12s mà prompt vẫn còn nguyên trong khung nhập -> bấm Gửi lại ngay
            if (
                not cur_text
                and not is_streaming
                and ed_left_poll >= 20
                and unsent_nudges < 3
                and (time.time() - start_ts) >= 12.0
                and (time.time() - last_nudge_ts) >= 8.0
            ):
                unsent_nudges += 1
                last_nudge_ts = time.time()
                _cdp_eval_js(
                    self.ws_url,
                    r"""(() => {
                      const btn = document.querySelector('button.send-button:not([disabled]), button[aria-label*="Send message" i]:not([disabled]), button[aria-label*="Gửi tin nhắn" i]:not([disabled]), button[aria-label*="Send" i]:not([disabled]), button[aria-label*="Gửi" i]:not([disabled])');
                      if (btn && btn.getAttribute('aria-disabled') !== 'true') { btn.focus(); btn.click(); return true; }
                      return false;
                    })();""",
                    await_promise=False,
                    timeout=3.0,
                )

            if cur_text:
                _GEMINI_LAST_ACTIVITY_TS[self.acc_id] = time.time()
                if progress_cb and len(cur_text) != len(last_text):
                    try:
                        progress_cb(step_label, len(cur_text))
                    except Exception:
                        pass

            if not is_streaming and cur_text:
                rl_body = detect_gemini_rate_limit_in_text(cur_text)
                if rl_body:
                    mark_gemini_account_rate_limited(self.acc_id, reason=rl_body)
                    raise GeminiAccountRateLimitError(
                        self.acc_id, f"[{self.cfg['label']}] {rl_body}"
                    )
                if cur_text == last_text:
                    stable_ticks += 1
                    if stable_ticks >= 2:
                        min_fallback = GEMINI_FALLBACK_STEP_MIN_CHARS.get(
                            str(step_label).upper(), GEMINI_FALLBACK_MIN_CHARS
                        )
                        # Đọc lại banner vì trên chat mới, dòng hạn mức chỉ hiện sau khi trang tải xong.
                        if is_script_step and len(cur_text) < min_fallback:
                            self._stop_if_quota_banner_visible(step_label)
                        return cur_text
                else:
                    stable_ticks = 0
            else:
                stable_ticks = 0

            last_text = cur_text
            time.sleep(0.9)

        if len(last_text) >= 1_200:
            return last_text
        mark_gemini_account_rate_limited(
            self.acc_id, reason=f"Quá thời gian chờ Gemini phản hồi {step_label}"
        )
        raise GeminiAccountRateLimitError(
            self.acc_id,
            f"[{self.cfg['label']}] Quá thời gian chờ Gemini phản hồi cho {step_label} ({timeout_sec}s)",
        )

    def generate_image_and_harvest_base64(
        self,
        prompt_text: str,
        step_label: str = "THUMBNAIL_GEN",
        timeout_sec: int = 300,
        progress_cb: Optional[Callable[[str, int], None]] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
        reference_image_b64: Optional[str] = None,
        reference_image_name: str = "character_reference.png",
        reference_filename: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Gửi lệnh vẽ ảnh (kèm ảnh tham chiếu nếu có) trên Gemini Web và tải về ảnh Full-Res (`=s0`) dạng base64.
        Trả về Dict tương thích 100% với `ChatGPTWebSession.generate_image_and_harvest_base64`:
        `{"success": True, "b64_data": ..., "width": ..., "height": ..., "source": "gemini_web", "assistant_text": ...}`
        hoặc `{"success": False, "acc_id": ..., "error": ...}` để kích hoạt failover sang ChatGPT nếu Gemini từ chối/lỗi.
        """
        eff_ref_name = reference_filename or reference_image_name or "character_reference.png"
        if not self.ws_url:
            if not self.open_session_tab(
                force_new_chat=True, lock_thinking_medium=True, thinking_effort="fast"
            ):
                return {
                    "success": False,
                    "acc_id": self.acc_id,
                    "error": f"Không mở được tab Gemini Web trên {self.cfg['label']}",
                }

        self.ensure_thinking_effort_medium(target_effort="fast")
        _GEMINI_LAST_ACTIVITY_TS[self.acc_id] = time.time()

        # Đảm bảo prompt có động từ kích hoạt tạo ảnh rõ ràng trên Gemini Web
        clean_prompt = (prompt_text or "").strip()
        if not re.match(
            r"^(?:generate|create|draw|render|make)\s+(?:an?\s+)?(?:image|picture|photo|portrait|thumbnail)",
            clean_prompt,
            flags=re.IGNORECASE,
        ):
            clean_prompt = (
                "Generate a single high-resolution photorealistic image directly (do not reply with text only):\n"
                + clean_prompt
            )

        # Bước 1: Đánh dấu toàn bộ ảnh hiện có trên DOM
        mark_js = r"""
        (() => {
          try {
            window.__studioGemSeenImgSrcs = new Set();
            window.__studioGemRefImgSrcs = new Set();
            document.querySelectorAll('img').forEach((im) => {
              im.setAttribute('data-studio-gem-img-seen', '1');
              if (im.src) window.__studioGemSeenImgSrcs.add(im.src);
            });
            document.querySelectorAll('model-response, response-container').forEach((el) => {
              el.setAttribute('data-studio-gem-seen', '1');
            });
            return true;
          } catch (e) { return false; }
        })();
        """
        _cdp_eval_js(self.ws_url, mark_js, await_promise=False, timeout=4.0)

        # Bước 2: Đính kèm ảnh tham chiếu (nếu vẽ THUMBNAIL-NENXANH.png 9:16 từ ảnh gốc)
        if reference_image_b64:
            attach_js = f"""
            (async () => {{
              try {{
                const b64 = {json.dumps(reference_image_b64)};
                const fname = {json.dumps(eff_ref_name)};
                const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
                const binStr = atob(b64);
                const bytes = new Uint8Array(binStr.length);
                for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
                const file = new File([bytes], fname, {{ type: 'image/png' }});

                const countPreviews = () => document.querySelectorAll(
                  'uploader-file-preview, .file-preview, .image-preview, [data-test-id*="file-preview"], rich-textarea ~ * img[src^="blob:"], .input-area-container img[src^="blob:"]'
                ).length;
                const preCnt = countPreviews();

                const editor = document.querySelector(
                  'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
                );
                if (editor) {{
                  editor.focus();
                  try {{
                    const dt = new DataTransfer();
                    dt.items.add(file);
                    editor.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }}));
                  }} catch (e) {{}}
                }}
                await sleep(900);

                if (countPreviews() <= preCnt) {{
                  let fileInp = document.querySelector('input[type="file"]');
                  if (!fileInp) {{
                    const upBtn = document.querySelector(
                      'button[aria-label*="Upload" i], button[aria-label*="Tải lên" i], button[aria-label*="Add file" i]'
                    );
                    if (upBtn) {{
                      upBtn.click();
                      await sleep(350);
                      fileInp = document.querySelector('input[type="file"]');
                    }}
                  }}
                  if (fileInp) {{
                    const dt2 = new DataTransfer();
                    dt2.items.add(file);
                    fileInp.files = dt2.files;
                    fileInp.dispatchEvent(new Event('change', {{ bubbles: true }}));
                  }}
                }}

                for (let k = 0; k < 20; k++) {{
                  if (countPreviews() > preCnt) break;
                  await sleep(500);
                }}
                document.querySelectorAll('img').forEach((im) => {{
                  if (im.src && (!window.__studioGemSeenImgSrcs || !window.__studioGemSeenImgSrcs.has(im.src))) {{
                    if (window.__studioGemRefImgSrcs) window.__studioGemRefImgSrcs.add(im.src);
                    im.setAttribute('data-studio-gem-img-seen', '1');
                  }}
                }});
                return {{ ok: true, attached: countPreviews() > preCnt }};
              }} catch (e) {{
                return {{ ok: false, reason: String(e) }};
              }}
            }})();
            """
            with _get_port_inject_lock(self.port):
                att_res = _cdp_eval_js(self.ws_url, attach_js, await_promise=True, timeout=18.0)
            if not isinstance(att_res, dict) or not att_res.get("attached"):
                time.sleep(0.7)
                with _get_port_inject_lock(self.port):
                    att_res2 = _cdp_eval_js(self.ws_url, attach_js, await_promise=True, timeout=18.0)
                if not isinstance(att_res2, dict) or not att_res2.get("attached"):
                    log_warn(
                        f"[{self.project_id}] ⚠️ Không đính kèm được ảnh tham chiếu lên {self.cfg['label']} ({att_res2}) -> Chuyển dự phòng!",
                        category="CHROME",
                        project_id=self.project_id,
                    )
                    return {
                        "success": False,
                        "acc_id": self.acc_id,
                        "error": f"Không đính kèm được ảnh tham chiếu 9:16 lên {self.cfg['label']}",
                    }

        # Bước 3: Bơm prompt tạo ảnh và gửi (tuân thủ TrustedHTML)
        send_img_js = f"""
        (async () => {{
          try {{
            const promptText = {json.dumps(clean_prompt)};
            const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
            const editor = document.querySelector(
              'rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"], [role="textbox"][contenteditable="true"]'
            );
            if (!editor) return {{ ok: false, reason: 'no_editor' }};
            editor.focus();
            try {{
              document.execCommand('selectAll', false, null);
              document.execCommand('delete', false, null);
            }} catch (e) {{
              editor.textContent = '';
            }}
            await sleep(80);
            try {{
              const dt = new DataTransfer();
              dt.setData('text/plain', promptText);
              editor.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }}));
            }} catch (e) {{}}
            await sleep(250);
            if (((editor.innerText || '').trim().length) < 15) {{
              try {{
                document.execCommand('insertText', false, promptText);
              }} catch (e) {{
                editor.textContent = promptText;
                editor.dispatchEvent(new InputEvent('input', {{ bubbles: true, data: promptText, inputType: 'insertText' }}));
              }}
              await sleep(250);
            }}
            const preUserCountImg = document.querySelectorAll('user-query, .user-query-container').length;
            const isDeliveredImg = () => {{
              const postU = document.querySelectorAll('user-query, .user-query-container').length;
              const left = ((editor.innerText || '').trim().length);
              const stopEl = document.querySelector('button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .stop-icon, mat-icon[fonticon="stop"]');
              return (postU > preUserCountImg) || (left < 15) || !!(stopEl && stopEl.getBoundingClientRect().width > 4);
            }};
            try {{
              editor.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertFromPaste' }}));
            }} catch (e) {{}}
            await sleep(250);
            let clicked = false;
            let sentConfirmed = false;
            for (let attempt = 0; attempt < 5; attempt++) {{
              const btn = document.querySelector(
                'button.send-button:not([disabled]), button[aria-label*="Send message" i]:not([disabled]), button[aria-label*="Gửi tin nhắn" i]:not([disabled]), button[aria-label*="Send" i]:not([disabled]), button[aria-label*="Gửi" i]:not([disabled])'
              );
              if (btn && btn.getAttribute('aria-disabled') !== 'true') {{
                btn.focus();
                btn.click();
                clicked = true;
              }}
              await sleep(500);
              if (isDeliveredImg()) {{
                sentConfirmed = true;
                break;
              }}
              editor.focus();
              editor.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }}));
              await sleep(400);
              if (isDeliveredImg()) {{
                sentConfirmed = true;
                break;
              }}
            }}
            return {{ ok: sentConfirmed, sentConfirmed, clicked }};
          }} catch (e) {{
            return {{ ok: false, reason: String(e) }};
          }}
        }})();
        """
        with _get_port_inject_lock(self.port):
            sent = _cdp_eval_js(self.ws_url, send_img_js, await_promise=True, timeout=18.0)
        if not isinstance(sent, dict) or not sent.get("ok"):
            return {
                "success": False,
                "acc_id": self.acc_id,
                "error": f"Không gửi được lệnh vẽ ảnh trên {self.cfg['label']} ({sent})",
            }

        # Bước 4: Vòng lặp chờ & thu hoạch ảnh Full-Res (`=s0`)
        harvest_js = r"""
        (async () => {
          try {
            const href = String(location.href || '').toLowerCase();
            if (href.includes('accounts.google.com') || href.includes('servicelogin')) {
              return { status: 'logged_out' };
            }
            const stopBtn = document.querySelector(
              'button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .stop-icon, mat-icon[fonticon="stop"]'
            );
            const stopVisible = !!(stopBtn && stopBtn.getBoundingClientRect().width > 4);
            const busyAvatar = document.querySelector('bard-avatar[aria-busy="true"], .loading-indicator, .response-streaming');
            const isStreaming = stopVisible || !!busyAvatar;

            // Đánh dấu mọi ảnh trong user-query mới là ref để không bao giờ thu nhầm
            document.querySelectorAll('user-query img, .user-query-container img, .input-area-container img').forEach((im) => {
              if (im.src && window.__studioGemRefImgSrcs) window.__studioGemRefImgSrcs.add(im.src);
              im.setAttribute('data-studio-gem-img-seen', '1');
            });

            const allResps = Array.from(document.querySelectorAll('model-response, response-container'));
            const unseenResps = allResps.filter((el) => el.getAttribute('data-studio-gem-seen') !== '1');
            const latestResp = unseenResps.length > 0 ? unseenResps[unseenResps.length - 1] : null;
            let respText = '';
            if (latestResp) {
              const clone = latestResp.cloneNode(true);
              clone.querySelectorAll('model-thoughts, .thoughts-container, button, mat-icon').forEach((n) => n.remove());
              respText = (clone.textContent || '').trim();
            }

            const scope = latestResp || document;
            const imgs = Array.from(scope.querySelectorAll('generated-image img, single-image img, .image-container img, img'));
            const candidates = [];
            for (const im of imgs) {
              if (!im || im.getAttribute('data-studio-gem-img-seen') === '1') continue;
              if (im.closest('user-query, .user-query-container, .input-area-container, header, nav')) continue;
              const src = String(im.currentSrc || im.src || '');
              if (!src || src.startsWith('data:image/svg')) continue;
              if (window.__studioGemSeenImgSrcs && window.__studioGemSeenImgSrcs.has(src)) continue;
              if (window.__studioGemRefImgSrcs && window.__studioGemRefImgSrcs.has(src)) continue;
              const low = src.toLowerCase();
              if (low.includes('gstatic.com/lamda') || low.includes('sparkle') || low.includes('avatar') || low.includes('photo.jpg')) continue;
              if (/=(?:s|w)(?:16|24|32|40|48|64|72|96)\b/.test(low)) continue;
              const nw = im.naturalWidth || 0;
              const nh = im.naturalHeight || 0;
              if (!im.complete || nw < 200 || nh < 200) continue;
              candidates.push({ im, src, nw, nh, area: nw * nh });
            }
            candidates.sort((a, b) => b.area - a.area);

            const blobToB64 = (blob) => new Promise((resolve) => {
              const reader = new FileReader();
              reader.onloadend = () => {
                const s = String(reader.result || '');
                const idx = s.indexOf(',');
                resolve(idx >= 0 ? s.slice(idx + 1) : '');
              };
              reader.onerror = () => resolve('');
              reader.readAsDataURL(blob);
            });

            const upgradeUrl = (u) => {
              if (!u || !u.toLowerCase().includes('googleusercontent.com')) return u;
              const base = u.split('#')[0];
              if (/=(?:w|h|s)\d+[A-Za-z0-9_-]*(?=[?]|$)/.test(base)) {
                return base.replace(/=(?:w|h|s)\d+[A-Za-z0-9_-]*(?=[?]|$)/, '=s0');
              }
              if (!base.includes('?') && !base.split('/').pop().includes('=')) {
                return base + '=s0';
              }
              return base;
            };

            for (const c of candidates.slice(0, 3)) {
              const urlsToTry = Array.from(new Set([upgradeUrl(c.src), c.src]));
              for (const u of urlsToTry) {
                try {
                  const r = await fetch(u, { credentials: 'include' });
                  if (r.ok) {
                    const blob = await r.blob();
                    if (blob && blob.size > 8000 && (blob.type || '').startsWith('image/')) {
                      const b64 = await blobToB64(blob);
                      if (b64 && b64.length > 8000) {
                        return { status: 'got_image', b64, width: c.nw, height: c.nh, src: u, isStreaming, respText };
                      }
                    }
                  }
                } catch (e) {}
              }
              try {
                const cv = document.createElement('canvas');
                cv.width = c.im.naturalWidth;
                cv.height = c.im.naturalHeight;
                const ctx = cv.getContext('2d');
                ctx.drawImage(c.im, 0, 0);
                const durl = cv.toDataURL('image/png');
                const idx = durl.indexOf(',');
                if (idx >= 0 && durl.length > 10000) {
                  return { status: 'got_image', b64: durl.slice(idx + 1), width: c.nw, height: c.nh, src: c.src, isStreaming, respText };
                }
              } catch (e) {}
            }

            return { status: 'waiting', isStreaming, respText, candCount: candidates.length };
          } catch (e) {
            return { status: 'js_error', error: String(e) };
          }
        })();
        """

        start_img_ts = time.time()
        deadline = start_img_ts + max(45, int(timeout_sec))
        idle_text_ticks = 0
        nudged_once = False
        last_resp_txt = ""
        while time.time() < deadline:
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng theo yêu cầu của người dùng")

            res = _cdp_eval_js(self.ws_url, harvest_js, await_promise=True, timeout=22.0)
            if isinstance(res, dict):
                st = res.get("status")
                if st == "logged_out":
                    invalidate_gemini_account_login_info(self.acc_id)
                    raise GeminiAccountNotLoggedInError(
                        self.acc_id, f"[{self.cfg['label']}] Đã bị đăng xuất Google Gemini!"
                    )
                if st == "got_image" and res.get("b64"):
                    b64_val = str(res["b64"])
                    ok_img, rej_reason = validate_harvested_gemini_image_b64(
                        b64_val, reference_image_b64=reference_image_b64
                    )
                    if ok_img:
                        _GEMINI_LAST_ACTIVITY_TS[self.acc_id] = time.time()
                        return {
                            "success": True,
                            "b64_data": b64_val,
                            "width": int(res.get("width") or 1024),
                            "height": int(res.get("height") or 1024),
                            "source": "gemini_web",
                            "assistant_text": str(res.get("respText") or ""),
                        }
                    log_warn(
                        f"[{self.project_id}] ⚠️ Bỏ qua ảnh không đạt trên {self.cfg['label']}: {rej_reason}",
                        category="CHROME",
                        project_id=self.project_id,
                    )

                resp_txt = str(res.get("respText") or "")
                last_resp_txt = resp_txt or last_resp_txt
                is_streaming = bool(res.get("isStreaming"))
                if not is_streaming and resp_txt:
                    rl_img = detect_gemini_rate_limit_in_text(resp_txt)
                    if rl_img:
                        mark_gemini_account_rate_limited(self.acc_id, reason=rl_img)
                        raise GeminiAccountRateLimitError(
                            self.acc_id, f"[{self.cfg['label']}] {rl_img}"
                        )
                    refusal = detect_gemini_image_refusal(resp_txt)
                    if refusal:
                        log_warn(
                            f"[{self.project_id}] ⚠️ {self.cfg['label']} từ chối vẽ ảnh ({refusal}) -> Chuyển sang dự phòng!",
                            category="CHROME",
                            project_id=self.project_id,
                        )
                        return {
                            "success": False,
                            "acc_id": self.acc_id,
                            "error": f"Gemini từ chối vẽ ảnh: {refusal}",
                            "assistant_text": resp_txt,
                        }
                    idle_text_ticks += 1
                    if idle_text_ticks >= 4 and not nudged_once:
                        nudged_once = True
                        try:
                            nudge_js = r"""
                            (() => {
                              const ed = document.querySelector('rich-textarea .ql-editor[contenteditable="true"], div.ql-editor[contenteditable="true"]');
                              if (!ed) return false;
                              ed.focus();
                              try {
                                const dt = new DataTransfer();
                                dt.setData('text/plain', 'Please generate and render the image directly now (output the actual image, not text).');
                                ed.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
                              } catch (e) {
                                ed.textContent = 'Please generate and render the image directly now (output the actual image, not text).';
                                ed.dispatchEvent(new InputEvent('input', { bubbles: true }));
                              }
                              const btn = document.querySelector('button.send-button:not([disabled]), button[aria-label*="Send" i]:not([disabled]), button[aria-label*="Gửi" i]:not([disabled])');
                              if (btn) btn.click();
                              return true;
                            })();
                            """
                            _cdp_eval_js(self.ws_url, nudge_js, await_promise=False, timeout=5.0)
                            idle_text_ticks = 0
                        except Exception:
                            pass
                    elif idle_text_ticks >= 8 and nudged_once:
                        return {
                            "success": False,
                            "acc_id": self.acc_id,
                            "error": f"Gemini trả văn bản nhưng chưa xuất ảnh: {resp_txt[:150]}",
                            "assistant_text": resp_txt,
                        }
                else:
                    idle_text_ticks = 0

            if progress_cb:
                try:
                    progress_cb(step_label, int(time.time() - start_img_ts))
                except Exception:
                    pass
            time.sleep(1.8)

        return {
            "success": False,
            "acc_id": self.acc_id,
            "timeout": True,
            "error": f"Quá thời gian chờ Gemini tạo ảnh ({timeout_sec}s) tại bước {step_label}.",
            "assistant_text": last_resp_txt,
        }


GeminiRateLimitError = GeminiAccountRateLimitError
GEMINI_ACC_IDS = tuple(GEMINI_ACCOUNTS_CONFIG.keys())


def normalize_gemini_acc_id(acc_id: str) -> str:
    s = str(acc_id or "").strip().lower()
    if s in GEMINI_ACCOUNTS_CONFIG:
        return s
    if s.startswith("acc_"):
        cand = "gemini_" + s[4:]
        if cand in GEMINI_ACCOUNTS_CONFIG:
            return cand
    return "gemini_1"


set_all_gemini_chrome_visibility = set_gemini_window_visibility


def ensure_chrome_debug_browser_open_gemini(
    open_gemini_home: bool = True,
    force_bring_to_front: bool = True,
    run_hidden: bool = False,
    acc_id: str = "gemini_1",
    fast_if_already_open: bool = False,
    manual_open: bool = True,
) -> Dict[str, Any]:
    """Alias cho API `/api/gemini/open-login` với `manual_open=True` mặc định để không tự tắt khi user đăng nhập."""
    return ensure_gemini_debug_browser_open(
        open_gemini_home=open_gemini_home,
        force_bring_to_front=force_bring_to_front,
        run_hidden=run_hidden,
        acc_id=normalize_gemini_acc_id(acc_id),
        fast_if_already_open=fast_if_already_open,
        manual_open=manual_open,
    )
