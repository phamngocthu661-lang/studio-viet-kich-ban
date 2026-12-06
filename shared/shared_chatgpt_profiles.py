# -*- coding: utf-8 -*-
r"""
Quản lý bộ 5 tài khoản ChatGPT Web dùng chung 100% giữa:
- App 1 (D:\STUDIO_VIET_KICH_BAN): Nhật Drama + Ông Già Mexico (V5.2)
- App 2 (D:\STUDIO_RENDER_TONG_HOP): Render Video GPU (Nhật Drama + Ông Già Mexico)

Tách biệt hoàn toàn khỏi app cũ (không kế thừa cookie/profile cũ),
thống nhất 5 cổng CDP [9222, 9223, 9224, 9228, 9229] tại D:\STUDIO_CHATGPT_PROFILES
và đồng bộ danh sách tab đang bận giữa mọi tiến trình để không dọn nhầm tab của app kia.
"""

import inspect
import json
import math
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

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


def release_port_leases(port: int) -> None:
    """Xóa toàn bộ tab lease trên port khi đóng trình duyệt Chrome của tài khoản."""
    with _LEASE_IO_LOCK:
        data = _read_leases_unlocked()
        pkey = str(int(port))
        if pkey in data:
            data.pop(pkey, None)
            _write_leases_unlocked(data)


def _manual_grace_file() -> Path:
    return get_shared_chatgpt_root() / "manual_login_grace.json"


def mark_manual_login_opened(acc_id: str, ttl_sec: float = 600.0) -> None:
    """Đánh dấu user chủ động bấm mở Chrome đăng nhập thủ công -> không tự tắt Chrome trong thời gian chờ."""
    aid = str(acc_id or "").strip()
    if not aid:
        return
    with _LEASE_IO_LOCK:
        gf = _manual_grace_file()
        data: Dict[str, Any] = {}
        if gf.exists():
            try:
                loaded = json.loads(gf.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        data[aid] = time.time() + max(30.0, float(ttl_sec or 600.0))
        try:
            gf.parent.mkdir(parents=True, exist_ok=True)
            tmp = gf.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, gf)
        except Exception:
            pass


def clear_manual_login_grace(acc_id: str) -> None:
    aid = str(acc_id or "").strip()
    if not aid:
        return
    with _LEASE_IO_LOCK:
        gf = _manual_grace_file()
        if not gf.exists():
            return
        try:
            loaded = json.loads(gf.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and aid in loaded:
                loaded.pop(aid, None)
                tmp = gf.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps(loaded, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, gf)
        except Exception:
            pass


def is_manual_login_grace_active(acc_id: str) -> bool:
    aid = str(acc_id or "").strip()
    if not aid:
        return False
    now = time.time()
    with _LEASE_IO_LOCK:
        gf = _manual_grace_file()
        if not gf.exists():
            return False
        try:
            loaded = json.loads(gf.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                return False
            exp = float(loaded.get(aid) or 0.0)
            if exp > now:
                return True
            if aid in loaded:
                loaded.pop(aid, None)
                tmp = gf.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps(loaded, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, gf)
        except Exception:
            pass
    return False


_NON_EMAIL_MARKERS = (
    "chưa mở",
    "chưa đăng nhập",
    "đã đăng nhập",
    "đang ở trang",
    "đang tải",
    "đang mở gemini",
    "không rõ",
    "hết hạn",
    "cần đăng nhập",
)


def is_real_email(val: Any) -> bool:
    """True khi chuỗi là địa chỉ email thực (không phải text trạng thái tiếng Việt)."""
    s = str(val or "").strip().lower()
    if not s or "@" not in s or " " in s:
        return False
    if any(m in s for m in _NON_EMAIL_MARKERS):
        return False
    local, _, domain = s.partition("@")
    return bool(local and "." in domain and len(domain) >= 3)


def build_account_identity_key(user_email: Any = "", user_id: Any = "") -> str:
    """Chuẩn hóa khóa định danh nick ChatGPT thật (ưu tiên email viết thường, fallback uid)."""
    em = str(user_email or "").strip().lower()
    if is_real_email(em):
        return em
    uid = str(user_id or "").strip()
    if uid:
        return f"uid:{uid}"
    return ""


def extract_status_identity(acc_status: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Rút trích `{user_email, user_id, identity_key}` chuẩn từ dict trạng thái live/saved."""
    st = acc_status if isinstance(acc_status, dict) else {}
    raw_em = str(st.get("user_email") or st.get("owner_email") or "").strip()
    if not is_real_email(raw_em):
        cand = str(st.get("email") or "").strip()
        raw_em = cand if is_real_email(cand) else ""
    em = raw_em.lower() if is_real_email(raw_em) else ""
    uid = str(st.get("user_id") or st.get("owner_user_id") or "").strip()
    ident = str(st.get("identity_key") or st.get("owner_identity") or "").strip().lower()
    if not ident:
        ident = build_account_identity_key(em, uid)
    return {"user_email": em, "user_id": uid, "identity_key": ident}


def identities_match(
    stored_email: Any = "",
    stored_user_id: Any = "",
    stored_identity: Any = "",
    live_email: Any = "",
    live_user_id: Any = "",
    live_identity: Any = "",
) -> Tuple[bool, str]:
    """
    So sánh định danh nick ChatGPT sở hữu Project vs nick hiện tại trên cùng slot Chrome (`acc_id`).
    - Nếu Project/dữ liệu legacy chưa từng gắn bất kỳ định danh thật nào -> `(True, "legacy_untagged")`.
    - Nếu phiên hiện tại chưa lấy được định danh thật -> `(True, "live_unknown")`.
    - Nếu cả hai đều có định danh thật và KHÁC nhau -> `(False, "emailA -> emailB")`.
    """
    s_em = str(stored_email or "").strip().lower()
    if not is_real_email(s_em):
        s_em = ""
    s_uid = str(stored_user_id or "").strip()
    s_ident = str(stored_identity or "").strip().lower() or build_account_identity_key(s_em, s_uid)

    l_em = str(live_email or "").strip().lower()
    if not is_real_email(l_em):
        l_em = ""
    l_uid = str(live_user_id or "").strip()
    l_ident = str(live_identity or "").strip().lower() or build_account_identity_key(l_em, l_uid)

    if not (s_em or s_uid or s_ident):
        return True, "legacy_untagged"
    if not (l_em or l_uid or l_ident):
        return True, "live_unknown"

    if s_uid and l_uid and s_uid != l_uid:
        return False, f"{s_em or s_uid} -> {l_em or l_uid}"
    if s_em and l_em:
        if s_em != l_em:
            return False, f"{s_em} -> {l_em}"
        return True, ""
    if s_ident and l_ident and s_ident != l_ident:
        return False, f"{s_ident} -> {l_ident}"
    return True, ""


def read_profile_saved_login_state(profile_dir: str) -> Dict[str, Any]:
    if not profile_dir:
        return {}
    info_path = os.path.join(profile_dir, ".studio_account_info.json")
    if not os.path.exists(info_path):
        return {}
    try:
        with open(info_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_account_saved_identity(
    acc_id: str,
    accounts_cfg: Optional[Dict[str, Dict[str, Any]]] = None,
    live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, str]:
    """Lấy `{user_email, user_id, identity_key}` hiện hành của slot `acc_id` (ưu tiên live status -> disk)."""
    aid = str(acc_id or "").strip()
    if not aid:
        return {"user_email": "", "user_id": "", "identity_key": ""}
    if isinstance(live_accounts_status, dict) and aid in live_accounts_status:
        st_live = live_accounts_status.get(aid) or {}
        if st_live.get("logged_in") is True:
            ext = extract_status_identity(st_live)
            if ext["identity_key"] or ext["user_email"] or ext["user_id"]:
                return ext
    cfg = accounts_cfg or build_shared_chatgpt_accounts_config()
    pdir = str((cfg.get(aid) or {}).get("profile_dir") or "")
    saved = read_profile_saved_login_state(pdir)
    if saved.get("logged_in") is True:
        return extract_status_identity(saved)
    return {"user_email": "", "user_id": "", "identity_key": ""}


def write_profile_saved_login_state(
    profile_dir: str,
    *,
    logged_in: bool,
    user_email: str = "",
    plan_type: str = "",
    reason: str = "",
    user_id: str = "",
    account_id: str = "",
    identity_key: str = "",
) -> None:
    if not profile_dir:
        return
    info_path = os.path.join(profile_dir, ".studio_account_info.json")
    try:
        os.makedirs(profile_dir, exist_ok=True)
        prev = read_profile_saved_login_state(profile_dir)
        em_clean = str(user_email or "").strip()
        uid_clean = str(user_id or "").strip()
        acc_clean = str(account_id or "").strip()
        ident_clean = str(identity_key or "").strip().lower() or build_account_identity_key(
            em_clean if is_real_email(em_clean) else "",
            uid_clean,
        )
        if logged_in:
            payload = {
                "logged_in": True,
                "explicit_logged_out": False,
                "user_email": em_clean,
                "user_id": uid_clean,
                "account_id": acc_clean,
                "identity_key": ident_clean,
                "plan_type": str(plan_type or ""),
                "reason": "",
                "ts": time.time(),
            }
        else:
            prev_em = str(prev.get("user_email") or prev.get("last_user_email") or "").strip()
            prev_ident = str(prev.get("identity_key") or prev.get("last_identity_key") or "").strip()
            payload = {
                "logged_in": False,
                "explicit_logged_out": True,
                "user_email": "",
                "user_id": "",
                "account_id": "",
                "identity_key": "",
                "last_user_email": prev_em,
                "last_identity_key": prev_ident,
                "plan_type": "",
                "reason": str(reason or ""),
                "ts": time.time(),
            }
        tmp = f"{info_path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, info_path)
    except Exception:
        pass


def profile_has_saved_chatgpt_login(profile_dir: str) -> bool:
    """
    Kiểm tra trên đĩa xem Profile này còn phiên đăng nhập hợp lệ không:
    - Nếu `.studio_account_info.json` ghi `logged_in=True` -> True.
    - Nếu `.studio_account_info.json` ghi `logged_in=False` -> False, TRỪ KHI file Cookies Chrome
      mới được ghi đè MUỘN HƠN (> 5s) so với thời điểm lưu logged_out (người dùng vừa mở Chrome đăng nhập lại).
    - Nếu chưa có `.studio_account_info.json`: kiểm tra `Default/Network/Cookies` >= 12KB (profile mới chỉ ~20KB!).
    """
    cookie_path = os.path.join(profile_dir, "Default", "Network", "Cookies") if profile_dir else ""
    cookie_size = 0
    cookie_mtime = 0.0
    if cookie_path:
        try:
            if os.path.exists(cookie_path):
                st = os.stat(cookie_path)
                cookie_size = int(st.st_size)
                cookie_mtime = float(st.st_mtime)
        except Exception:
            cookie_size = 0
            cookie_mtime = 0.0

    data = read_profile_saved_login_state(profile_dir)
    if data:
        if data.get("logged_in") is True:
            return True
        if data.get("logged_in") is False:
            saved_ts = float(data.get("ts") or 0.0)
            if cookie_size >= 12288 and saved_ts > 0.0 and (cookie_mtime - saved_ts) > 5.0:
                return True
            return False

    if cookie_size >= 12288:
        return True
    try:
        ls_dir = os.path.join(profile_dir, "Default", "Local Storage", "leveldb")
        if os.path.isdir(ls_dir) and any(os.scandir(ls_dir)) and cookie_size > 0:
            return True
    except Exception:
        pass
    return False


def is_chatgpt_login_page_url(url: str) -> bool:
    """Nhận diện các URL trang đăng nhập / xác thực của ChatGPT (trước dấu ? và #)."""
    base = str(url or "").split("#")[0].split("?")[0].lower()
    return (
        "/auth/login" in base
        or "/u/login" in base
        or "auth.openai.com" in base
        or "auth0.openai.com" in base
        or "challenges.cloudflare.com" in base
    )


CHATGPT_LIVE_AUTH_JS = r"""
(async () => {
    try {
        const url = String(location.href || '');
        const lowUrl = url.toLowerCase().split('?')[0].split('#')[0];
        if (
            lowUrl.includes('/auth/login') ||
            lowUrl.includes('/u/login') ||
            lowUrl.includes('auth.openai.com') ||
            lowUrl.includes('auth0.openai.com')
        ) {
            return { logged_in: false, definitive: true, user: 'Đang ở trang Login ChatGPT' };
        }
        const loginBtn =
            document.querySelector('[data-testid="login-button"], [data-testid="mobile-login-button"], a[href*="/auth/login"]') ||
            Array.from(document.querySelectorAll('button, a')).find((el) =>
                /^(log in|sign in|sign up|sign up for free|đăng nhập)$/i.test((el.innerText || '').trim())
            );
        if (loginBtn) {
            return { logged_in: false, definitive: true, user: 'Chưa đăng nhập ChatGPT (Hiện nút Log in)' };
        }
        const bodyTxt = (document.body && document.body.innerText ? document.body.innerText : '').slice(0, 1200).toLowerCase();
        if (
            bodyTxt.includes('your session has expired') ||
            bodyTxt.includes('session expired') ||
            bodyTxt.includes('please log in again') ||
            bodyTxt.includes('welcome back') && (bodyTxt.includes('log in') || bodyTxt.includes('sign up'))
        ) {
            return { logged_in: false, definitive: true, user: 'Phiên ChatGPT đã hết hạn — cần đăng nhập lại' };
        }
        try {
            const r = await fetch('/api/auth/session', { credentials: 'include' });
            if (r.ok) {
                const d = await r.json();
                const tok = d && d.accessToken ? d.accessToken : '';
                if (tok) window.__studioAccessToken = tok;
                const u = d && d.user ? d.user : {};
                if (tok || u.email || u.id) {
                    const em = String(u.email || '').trim().toLowerCase();
                    return {
                        logged_in: true,
                        definitive: true,
                        user: em || u.name || 'Đã đăng nhập ChatGPT',
                        user_email: em,
                        user_id: String(u.id || '').trim(),
                        account_id: String((d.account && d.account.id) || '').trim(),
                        plan: (d.account && d.account.planType) || ''
                    };
                }
                return { logged_in: false, definitive: true, user: 'Chưa đăng nhập ChatGPT (Session trống)' };
            }
            if (r.status === 401 || r.status === 403) {
                return { logged_in: false, definitive: true, user: 'Phiên đăng nhập ChatGPT hết hạn (' + r.status + ')' };
            }
        } catch (e) {}
        const profileBtn = document.querySelector(
            '[data-testid="profile-button"], button[aria-label*="profile" i], button[aria-label*="Open profile" i], img[alt*="User" i]'
        );
        let email = '';
        try {
            for (const s of Array.from(document.querySelectorAll('script'))) {
                const m = (s.textContent || '').match(/"email"\s*:\s*"([^"@]+@[^"]+)"/);
                if (m && m[1]) { email = m[1]; break; }
            }
        } catch (e) {}
        if (profileBtn || email) {
            const em = String(email || '').trim().toLowerCase();
            return {
                logged_in: true,
                definitive: true,
                user: em || 'Đã đăng nhập ChatGPT',
                user_email: em,
                user_id: ''
            };
        }
        return { logged_in: false, definitive: false, user: 'Đang tải trang...' };
    } catch (err) {
        return { logged_in: false, definitive: false, user: 'Không rõ' };
    }
})()
"""


def close_chrome_browser_instance(
    port: int,
    profile_dir: str,
    *,
    cdp_get_tabs_fn: Optional[Callable[..., Any]] = None,
    ws_connect_fn: Optional[Callable[..., Any]] = None,
    get_pids_fn: Optional[Callable[[str, int], List[int]]] = None,
    requests_mod: Any = None,
) -> Dict[str, Any]:
    """
    Đóng gọn cửa sổ Chrome của đúng `port`/`profile_dir`:
    1) Gửi CDP `Browser.close` để Chrome tự đóng sạch không để lại cảnh báo Restore.
    2) Đợi tối đa 2.0s; nếu vẫn còn tiến trình bám `port`/`profile_dir` thì kết thúc đúng các PID đó.
    """
    closed_gracefully = False
    killed_pids: List[int] = []
    if requests_mod is None:
        try:
            import requests as requests_mod
        except Exception:
            requests_mod = None

    ws_targets: List[str] = []
    if requests_mod is not None:
        try:
            rv = requests_mod.get(f"http://127.0.0.1:{int(port)}/json/version", timeout=1.2)
            if rv.status_code == 200:
                bws = (rv.json() or {}).get("webSocketDebuggerUrl")
                if bws:
                    ws_targets.append(bws)
        except Exception:
            pass
    if not ws_targets and callable(cdp_get_tabs_fn):
        try:
            tabs = cdp_get_tabs_fn(port, timeout=1.2) or []
            for t in tabs:
                if t.get("webSocketDebuggerUrl"):
                    ws_targets.append(t["webSocketDebuggerUrl"])
                    break
        except Exception:
            pass

    if ws_targets and callable(ws_connect_fn):
        for wsu in ws_targets:
            try:
                with ws_connect_fn(wsu, open_timeout=1.5, close_timeout=1.0) as ws:
                    ws.send(json.dumps({"id": 9901, "method": "Browser.close", "params": {}}))
                    try:
                        ws.recv(timeout=1.0)
                    except Exception:
                        pass
                closed_gracefully = True
                break
            except Exception:
                pass

    if closed_gracefully and callable(cdp_get_tabs_fn):
        deadline = time.time() + 2.2
        while time.time() < deadline:
            try:
                if cdp_get_tabs_fn(port, timeout=0.6) is None:
                    break
            except Exception:
                break
            time.sleep(0.25)

    still_open = False
    if callable(cdp_get_tabs_fn):
        try:
            still_open = cdp_get_tabs_fn(port, timeout=0.7) is not None
        except Exception:
            still_open = False

    if (still_open or not closed_gracefully) and callable(get_pids_fn):
        try:
            pids = get_pids_fn(profile_dir, port) or []
        except Exception:
            pids = []
        for pid in pids:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                        capture_output=True,
                        timeout=4,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                else:
                    os.kill(int(pid), 9)
                killed_pids.append(int(pid))
            except Exception:
                pass

    release_port_leases(port)
    return {
        "ok": True,
        "port": int(port),
        "closed_gracefully": closed_gracefully,
        "killed_pids": killed_pids,
    }


def get_accounts_saved_health_map(
    accounts_cfg: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Kiểm tra nhanh (<1ms, không mở Chrome) sức khỏe 5 Profile ChatGPT dùng chung
    dựa trên `.studio_account_info.json` và dữ liệu Chrome trên ổ cứng.
    """
    cfg = accounts_cfg or build_shared_chatgpt_accounts_config()
    out: Dict[str, Dict[str, Any]] = {}
    for acc_id, info in cfg.items():
        pdir = Path(str(info.get("profile_dir") or ""))
        saved = read_profile_saved_login_state(pdir)
        if isinstance(saved, dict) and "logged_in" in saved:
            if saved.get("logged_in") is False and not profile_has_saved_chatgpt_login(str(pdir)):
                out[acc_id] = {
                    "acc_id": acc_id,
                    "alive": False,
                    "status": "DEAD_AUTH",
                    "reason": str(saved.get("reason") or "Nick đã bị đăng xuất khỏi ChatGPT"),
                    "user_email": str(saved.get("user_email") or ""),
                    "user_id": str(saved.get("user_id") or ""),
                    "identity_key": str(saved.get("identity_key") or ""),
                }
            elif saved.get("logged_in") is True:
                ext_s = extract_status_identity(saved)
                out[acc_id] = {
                    "acc_id": acc_id,
                    "alive": True,
                    "status": "ALIVE",
                    "reason": "Đang đăng nhập ChatGPT",
                    "user_email": ext_s["user_email"],
                    "user_id": ext_s["user_id"],
                    "identity_key": ext_s["identity_key"],
                }
            else:
                out[acc_id] = {
                    "acc_id": acc_id,
                    "alive": None,
                    "status": "UNKNOWN",
                    "reason": "Phát hiện Cookie Chrome vừa cập nhật mới (chưa kiểm tra live)",
                    "user_email": "",
                    "user_id": "",
                    "identity_key": "",
                }
        elif has_existing_chrome_data(pdir):
            out[acc_id] = {
                "acc_id": acc_id,
                "alive": None,
                "status": "UNKNOWN",
                "reason": "Có dữ liệu Chrome (chưa kiểm tra phiên gần đây)",
                "user_email": "",
                "user_id": "",
                "identity_key": "",
            }
        else:
            out[acc_id] = {
                "acc_id": acc_id,
                "alive": False,
                "status": "NO_PROFILE",
                "reason": "Profile chưa từng đăng nhập ChatGPT",
                "user_email": "",
                "user_id": "",
                "identity_key": "",
            }
    return out


def evaluate_project_health(
    acc_id: str,
    project_status: str = "",
    inaccessible_flag: bool = False,
    inaccessible_reason: str = "",
    live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
    accounts_cfg: Optional[Dict[str, Dict[str, Any]]] = None,
    treat_no_profile_as_dead: bool = True,
    owner_email: str = "",
    owner_user_id: str = "",
    owner_identity: str = "",
) -> Dict[str, Any]:
    """
    Đánh giá 1 Project hoặc 1 binding Dàn Ý còn dùng được hay đã hỏng (nick out / link 404 / đổi Email khác trên cùng slot).
    """
    acc = str(acc_id or "").strip()
    st_up = str(project_status or "").strip().upper()
    if inaccessible_flag or st_up in ("INACCESSIBLE", "NOT_FOUND", "DEAD", "EXPIRED"):
        return {
            "health": "INACCESSIBLE",
            "usable": False,
            "label": "⛔ Link Project lỗi/404",
            "reason": str(inaccessible_reason or "Link Project không truy cập được trên ChatGPT (đã xóa hoặc sai nick)."),
        }
    if st_up in ("IDENTITY_CHANGED", "OWNER_MISMATCH"):
        cur_ident_check = extract_status_identity((live_accounts_status or {}).get(acc)) if isinstance(live_accounts_status, dict) else {"user_email": "", "user_id": "", "identity_key": ""}
        if cur_ident_check["identity_key"] and (owner_email or owner_user_id or owner_identity):
            matched_back, _ = identities_match(
                owner_email, owner_user_id, owner_identity,
                cur_ident_check["user_email"], cur_ident_check["user_id"], cur_ident_check["identity_key"],
            )
            if not matched_back:
                return {
                    "health": "IDENTITY_CHANGED",
                    "usable": False,
                    "identity_mismatch": True,
                    "label": f"🟠 Đổi Email ({acc})",
                    "reason": str(inaccessible_reason or f"Nick {acc} đã đổi sang Email khác — tách riêng Project cũ."),
                }
        else:
            return {
                "health": "IDENTITY_CHANGED",
                "usable": False,
                "identity_mismatch": True,
                "label": f"🟠 Đổi Email ({acc})",
                "reason": str(inaccessible_reason or f"Project thuộc Email ChatGPT cũ trên {acc} — không dùng lại."),
            }
    if st_up in ("DEAD_ACCOUNT", "ARCHIVED_DEAD"):
        return {
            "health": "DEAD_ACCOUNT",
            "usable": False,
            "label": f"🔴 Nick {acc or '?'} đã Out",
            "reason": str(inaccessible_reason or f"Tài khoản {acc or '?'} gắn với Project này đã bị Out."),
        }
    if not acc:
        return {
            "health": "UNKNOWN",
            "usable": False,
            "label": "⚠️ Thiếu thông tin Nick",
            "reason": "Không xác định được Nick sở hữu Project.",
        }

    if isinstance(live_accounts_status, dict) and acc in live_accounts_status:
        live = live_accounts_status[acc] or {}
        if live.get("browser_open") and not live.get("logged_in"):
            return {
                "health": "DEAD_ACCOUNT",
                "usable": False,
                "label": f"🔴 Nick {acc} đã Out",
                "reason": str(live.get("status_note") or live.get("reason") or f"Nick {acc} đang mở nhưng đã bị đăng xuất khỏi ChatGPT."),
            }
        if live.get("logged_in") is True:
            live_ident = extract_status_identity(live)
            matched, diff_desc = identities_match(
                owner_email, owner_user_id, owner_identity,
                live_ident["user_email"], live_ident["user_id"], live_ident["identity_key"],
            )
            if not matched:
                return {
                    "health": "IDENTITY_CHANGED",
                    "usable": False,
                    "identity_mismatch": True,
                    "label": f"🟠 Đổi Email ({acc})",
                    "reason": (
                        f"Nick {acc} đang đăng nhập Email mới ({live_ident['user_email'] or live_ident['identity_key']}), "
                        f"khác với chủ Project cũ ({diff_desc}) — tuyệt đối không dùng Project cũ!"
                    ),
                }
            return {
                "health": "OK",
                "usable": True,
                "label": f"🟢 {acc} còn sống",
                "reason": "Nick sở hữu Project đang đăng nhập đúng Email ChatGPT.",
            }

    saved = get_accounts_saved_health_map(accounts_cfg).get(acc) or {}
    sv_st = saved.get("status")
    if sv_st == "DEAD_AUTH":
        return {
            "health": "DEAD_ACCOUNT",
            "usable": False,
            "label": f"🔴 Nick {acc} đã Out",
            "reason": str(saved.get("reason") or f"Nick {acc} đã bị đăng xuất khỏi ChatGPT."),
        }
    if sv_st == "NO_PROFILE":
        if not treat_no_profile_as_dead:
            return {
                "health": "OK",
                "usable": True,
                "unverified": True,
                "label": f"🟡 {acc} (Chưa mở/chưa check)",
                "reason": str(saved.get("reason") or f"Profile {acc} chưa có phiên đã lưu."),
            }
        return {
            "health": "DEAD_ACCOUNT",
            "usable": False,
            "label": f"🔴 {acc} chưa đăng nhập",
            "reason": str(saved.get("reason") or f"Profile {acc} chưa có phiên đăng nhập ChatGPT."),
        }
    if sv_st == "ALIVE":
        sv_ident = extract_status_identity(saved)
        matched_sv, diff_sv = identities_match(
            owner_email, owner_user_id, owner_identity,
            sv_ident["user_email"], sv_ident["user_id"], sv_ident["identity_key"],
        )
        if not matched_sv:
            return {
                "health": "IDENTITY_CHANGED",
                "usable": False,
                "identity_mismatch": True,
                "label": f"🟠 Đổi Email ({acc})",
                "reason": (
                    f"Nick {acc} trên ổ cứng đã đổi sang Email mới ({sv_ident['user_email'] or sv_ident['identity_key']}), "
                    f"khác chủ Project cũ ({diff_sv})."
                ),
            }
        return {
            "health": "OK",
            "usable": True,
            "label": f"🟢 {acc} còn sống",
            "reason": "Tài khoản còn trạng thái đăng nhập đã lưu đúng Email.",
        }
    return {
        "health": "OK",
        "usable": True,
        "unverified": True,
        "label": f"🟡 {acc} (Chưa kiểm live)",
        "reason": "Có dữ liệu Chrome nhưng chưa kiểm tra live — nên bấm Check Sống/Chết.",
    }


def clear_idea_project_binding_fields() -> Dict[str, Any]:
    """Trả dict các field cần reset khi gỡ link Project chết khỏi 1 Dàn ý (`saved_ideas` / `idea_info`)."""
    return {
        "bound_acc_id": "",
        "bound_cg_project_id": "",
        "bound_cg_project_url": "",
        "bound_project_name": "",
        "bound_tab_slot": None,
        "bound_tab_index": None,
        "bound_owner_email": "",
        "bound_owner_user_id": "",
        "bound_owner_identity": "",
        "bound_project_health": "",
        "bound_project_health_reason": "",
    }


PROJECT_ROTATE_FAIL_THRESHOLD = 2


def get_idea_failed_project_ids(idea_obj: Optional[Dict[str, Any]]) -> Set[str]:
    """Lấy tập ID ChatGPT Project cũ đã từng bị lỗi quá ngưỡng cho phép trên 1 Dàn Ý/Kịch bản."""
    if not isinstance(idea_obj, dict):
        return set()
    out: Set[str] = set()
    raw_list = idea_obj.get("failed_cg_project_ids")
    if isinstance(raw_list, (list, tuple, set)):
        for item in raw_list:
            s = str(item or "").strip()
            if s:
                out.add(s)
    last_pid = str(idea_obj.get("last_failed_cg_project_id") or "").strip()
    try:
        fail_cnt = int(idea_obj.get("project_fail_count") or 0)
    except Exception:
        fail_cnt = 0
    if last_pid and fail_cnt >= PROJECT_ROTATE_FAIL_THRESHOLD:
        out.add(last_pid)
    return out


def record_project_failure_on_idea(
    idea_obj: Optional[Dict[str, Any]],
    failed_project_id: Any = "",
    *,
    threshold: int = PROJECT_ROTATE_FAIL_THRESHOLD,
) -> Tuple[int, bool, Dict[str, Any]]:
    """
    Ghi nhận số lần lỗi liên tiếp trên cùng 1 ChatGPT Project cho 1 mã bài.
    Khi `new_count >= threshold` (mặc định 2 lần), trả về `should_rotate=True`
    để engine gỡ ngay Project cũ và tạo Project mới hoàn toàn ở lần chạy tiếp theo.
    """
    pid = str(failed_project_id or "").strip()
    if not pid:
        return 0, False, {}
    src = idea_obj if isinstance(idea_obj, dict) else {}
    prev_pid = str(src.get("last_failed_cg_project_id") or "").strip()
    try:
        prev_cnt = int(src.get("project_fail_count") or 0)
    except Exception:
        prev_cnt = 0
    new_cnt = (prev_cnt + 1) if prev_pid == pid else 1
    th = max(1, int(threshold or PROJECT_ROTATE_FAIL_THRESHOLD))
    should_rotate = new_cnt >= th

    failed_list: List[str] = []
    raw_list = src.get("failed_cg_project_ids")
    if isinstance(raw_list, (list, tuple, set)):
        for item in raw_list:
            s = str(item or "").strip()
            if s and s not in failed_list:
                failed_list.append(s)
    if should_rotate and pid not in failed_list:
        failed_list.append(pid)

    updates = {
        "last_failed_cg_project_id": pid,
        "project_fail_count": new_cnt,
        "failed_cg_project_ids": failed_list,
    }
    return new_cnt, should_rotate, updates


def clear_project_failure_fields() -> Dict[str, Any]:
    """Đặt lại bộ đếm lỗi Project sau khi kịch bản/dàn ý đã chạy xong hoặc Viết Lại từ đầu."""
    return {
        "last_failed_cg_project_id": "",
        "project_fail_count": 0,
        "failed_cg_project_ids": [],
    }


def enrich_ideas_with_project_health(
    ideas: List[Dict[str, Any]],
    project_manager: Any,
    live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Gắn trạng thái sức khỏe (còn sống / nick đã Out / link 404 / đổi Email) cho từng Dàn Ý đang khóa vào Project."""
    state = getattr(project_manager, "_state", {}) or {}
    dead_map = state.get("dead_projects") or {}
    raw_projs = state.get("projects")
    proj_by_id: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw_projs, dict):
        proj_by_id = {str(k): v for k, v in raw_projs.items() if isinstance(v, dict)}
    elif isinstance(raw_projs, list):
        for p in raw_projs:
            if isinstance(p, dict) and p.get("cg_project_id"):
                proj_by_id[str(p["cg_project_id"])] = p

    enriched: List[Dict[str, Any]] = []
    for it in ideas or []:
        row = dict(it)
        pid = str(row.get("bound_cg_project_id") or "").strip()
        bacc = str(row.get("bound_acc_id") or "").strip()
        if pid:
            p_ref = proj_by_id.get(pid) or {}
            dead_rec = dead_map.get(pid) or {}
            st_eff = str(dead_rec.get("status") or p_ref.get("status") or "").upper()
            h_info = evaluate_project_health(
                bacc,
                project_status=st_eff,
                inaccessible_flag=(st_eff == "INACCESSIBLE"),
                inaccessible_reason=str(p_ref.get("dead_reason") or dead_rec.get("reason") or ""),
                live_accounts_status=live_accounts_status,
                owner_email=str(row.get("bound_owner_email") or p_ref.get("owner_email") or ""),
                owner_user_id=str(row.get("bound_owner_user_id") or p_ref.get("owner_user_id") or ""),
                owner_identity=str(row.get("bound_owner_identity") or p_ref.get("owner_identity") or ""),
            )
            row["bound_project_health"] = h_info["health"]
            row["bound_project_usable"] = bool(h_info["usable"])
            row["bound_project_health_label"] = h_info["label"]
            row["bound_project_health_reason"] = h_info["reason"]
        else:
            row["bound_project_health"] = ""
            row["bound_project_usable"] = True
            row["bound_project_health_label"] = ""
            row["bound_project_health_reason"] = ""
        enriched.append(row)
    return enriched


def cleanup_channel_dead_project_bindings(
    ctx: Dict[str, Any],
    *,
    ma_ids: Optional[List[str]] = None,
    live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Gỡ sạch ràng buộc Project chết (Nick đã Out / link 404) khỏi `saved_ideas`, `idea_info.json`
    và `chatgpt_projects_registry.json`, bảo toàn 100% file Dàn Ý trên đĩa để viết tiếp trên Nick mới.
    """
    adas = ctx["adas_engine"]
    cgweb = ctx["cgweb"]
    pm = adas.cg_project_manager
    if live_accounts_status is None:
        try:
            live_accounts_status = (cgweb.check_all_web_accounts_status(force_refresh=False) or {}).get("accounts", {})
        except Exception:
            live_accounts_status = {}

    ideas = adas.load_saved_ideas()
    summary = pm.list_projects_summary(ideas=ideas, live_accounts_status=live_accounts_status)

    wanted_set = {str(x).strip() for x in (ma_ids or []) if str(x).strip()}
    dead_targets: List[Dict[str, Any]] = []
    if wanted_set:
        for it in ideas:
            mid = str(it.get("ma_id") or "").strip()
            if mid in wanted_set and str(it.get("bound_cg_project_id") or "").strip():
                dead_targets.append(
                    {
                        "ma_id": mid,
                        "bound_cg_project_id": str(it.get("bound_cg_project_id") or "").strip(),
                        "health": "MANUAL",
                        "reason": "Người dùng yêu cầu gỡ link Project cũ",
                    }
                )
    else:
        dead_targets = list(summary.get("dead_bound_ideas") or [])

    # Đồng thời đánh dấu các Project trong registry có chủ sở hữu đã Out hoặc Đổi Email mới
    for p in summary.get("projects") or []:
        if not p.get("project_usable") and p.get("cg_project_id"):
            ph = str(p.get("project_health") or "").upper()
            st_p = (
                "INACCESSIBLE"
                if ph == "INACCESSIBLE"
                else ("IDENTITY_CHANGED" if ph == "IDENTITY_CHANGED" else "DEAD_ACCOUNT")
            )
            pm.mark_project_dead(
                str(p["cg_project_id"]),
                dead_status=st_p,
                reason=str(p.get("project_health_reason") or "Nick đã Out hoặc đổi Email khác"),
            )

    cleaned_ids: List[str] = []
    reset_fields = clear_idea_project_binding_fields()
    for d in dead_targets:
        mid = str(d.get("ma_id") or "").strip()
        if not mid:
            continue
        dh = str(d.get("health") or "").upper()
        is_404 = dh == "INACCESSIBLE"
        is_ident = dh == "IDENTITY_CHANGED"
        if hasattr(pm, "unbind_idea_project"):
            pm.unbind_idea_project(
                mid,
                mark_project_dead=True,
                dead_status=("INACCESSIBLE" if is_404 else ("IDENTITY_CHANGED" if is_ident else "DEAD_ACCOUNT")),
                dead_reason=str(d.get("reason") or ""),
            )
        elif hasattr(pm, "unbind_item_project"):
            pm.unbind_item_project(
                mid,
                mark_project_dead=True,
                dead_status=("inaccessible" if is_404 else ("identity_changed" if is_ident else "dead_account")),
                dead_reason=str(d.get("reason") or ""),
            )
        adas._update_idea_record(mid, **reset_fields)
        cleaned_ids.append(mid)

    updated_ideas = adas.load_saved_ideas()
    updated_summary = pm.list_projects_summary(ideas=updated_ideas, live_accounts_status=live_accounts_status)
    return {
        "ok": True,
        "cleaned_count": len(cleaned_ids),
        "cleaned_ids": cleaned_ids,
        "summary": updated_summary,
        "message": (
            f"Đã gỡ link Project hỏng khỏi {len(cleaned_ids)} Dàn Ý (giữ nguyên 100% nội dung Dàn Ý để viết tiếp bằng Nick mới)."
            if cleaned_ids
            else "Không có Dàn Ý nào bị dính Nick/Project đã Out cần dọn."
        ),
    }


def check_channel_projects_health(
    ctx: Dict[str, Any],
    *,
    verify_urls: bool = False,
    auto_clean: bool = False,
) -> Dict[str, Any]:
    """
    Kiểm tra thực tế sức khỏe 5 Nick ChatGPT (`force_refresh=True`) + toàn bộ Project & Dàn Ý đang gắn Project.
    Tùy chọn `verify_urls=True`: mở trực tiếp link Project trên Nick sở hữu còn sống để phát hiện Project 404/đã xóa.
    Tùy chọn `auto_clean=True`: tự gỡ sạch các Dàn Ý dính Nick Out / Project 404.
    """
    adas = ctx["adas_engine"]
    cgweb = ctx["cgweb"]
    pm = adas.cg_project_manager

    try:
        st_res = cgweb.check_all_web_accounts_status(force_refresh=True, auto_close_logged_out=True) or {}
    except TypeError:
        st_res = cgweb.check_all_web_accounts_status(force_refresh=True) or {}
    live_st = st_res.get("accounts", {}) if isinstance(st_res, dict) else {}

    ideas = adas.load_saved_ideas()
    if hasattr(pm, "sync_slot_statuses"):
        try:
            pm.sync_slot_statuses(ideas, live_accounts_status=live_st)
        except TypeError:
            pm.sync_slot_statuses(ideas)
    summary = pm.list_projects_summary(ideas=ideas, live_accounts_status=live_st)

    verified_urls_count = 0
    if verify_urls:
        for p in summary.get("projects") or []:
            pid = str(p.get("cg_project_id") or "").strip()
            acc_id = str(p.get("acc_id") or "").strip()
            purl = str(p.get("project_url") or p.get("cg_project_url") or "").strip()
            if not pid or not acc_id or not purl:
                continue
            acc_live = live_st.get(acc_id) or {}
            if not acc_live.get("logged_in"):
                continue
            sess = None
            try:
                sess = cgweb.ChatGPTWebSession(
                    project_id=f"_HLTH_{pid[-6:]}",
                    acc_id=acc_id,
                    cg_project_url=purl,
                )
                probe = sess.check_project_url_accessible(purl, navigate_first=True)
                verified_urls_count += 1
                if probe.get("auth_expired"):
                    pm.mark_project_dead(pid, dead_status="DEAD_ACCOUNT", reason=str(probe.get("reason") or "Phiên đăng nhập hết hạn"))
                    if acc_id in live_st:
                        live_st[acc_id]["logged_in"] = False
                elif probe.get("not_found") or not probe.get("accessible"):
                    pm.mark_project_dead(pid, dead_status="INACCESSIBLE", reason=str(probe.get("reason") or "Link Project 404/không mở được"))
                else:
                    pm.restore_project_if_account_alive(pid)
            except Exception:
                pass
            finally:
                if sess is not None:
                    try:
                        sess.close_session_tab(keep_open=False)
                    except Exception:
                        pass
        summary = pm.list_projects_summary(ideas=adas.load_saved_ideas(), live_accounts_status=live_st)

    # Tự động đánh dấu mọi Project thuộc nick đã Out hoặc vừa đổi sang Email mới trên cùng slot
    for p in summary.get("projects") or []:
        ph = str(p.get("project_health") or "").upper()
        if ph in ("DEAD_ACCOUNT", "IDENTITY_CHANGED") and p.get("cg_project_id"):
            pm.mark_project_dead(
                str(p["cg_project_id"]),
                dead_status=ph,
                reason=str(p.get("project_health_reason") or "Nick đã Out hoặc đổi Email"),
            )

    clean_res: Optional[Dict[str, Any]] = None
    if auto_clean:
        clean_res = cleanup_channel_dead_project_bindings(ctx, live_accounts_status=live_st)
        summary = clean_res["summary"]
    else:
        summary = pm.list_projects_summary(ideas=adas.load_saved_ideas(), live_accounts_status=live_st)

    alive_p = sum(1 for p in (summary.get("projects") or []) if p.get("project_usable"))
    dead_p = sum(1 for p in (summary.get("projects") or []) if not p.get("project_usable"))
    dead_ideas_cnt = int(summary.get("dead_bound_count") or 0)
    alive_ideas_cnt = int(summary.get("alive_bound_ideas") or 0)

    msg = (
        f"Đã kiểm tra: {alive_p} Project còn sống / {dead_p} Project hỏng (Nick Out, Đổi Email hoặc 404) · "
        f"{alive_ideas_cnt} Dàn Ý chạy được / {dead_ideas_cnt} Dàn Ý dính Nick Out/Đổi Email."
    )
    if verified_urls_count:
        msg += f" (Đã mở verify trực tiếp {verified_urls_count} link Project)"
    if clean_res and clean_res.get("cleaned_count"):
        msg += f" · Đã tự gỡ link cũ ở {clean_res['cleaned_count']} Dàn Ý."

    return {
        "ok": True,
        "accounts": live_st,
        "summary": summary,
        "verified_urls_count": verified_urls_count,
        "cleaned": clean_res,
        "message": msg,
    }


IDLE_CHROME_CLOSE_SEC_DEFAULT = 30.0


def get_idle_chrome_close_sec() -> float:
    """Thời gian chờ (giây) trước khi tự tắt cửa sổ Chrome không sử dụng (mặc định 30s)."""
    raw = (os.environ.get("STUDIO_IDLE_CHROME_CLOSE_SEC") or "").strip()
    if raw:
        try:
            return max(0.15, float(raw))
        except Exception:
            pass
    return IDLE_CHROME_CLOSE_SEC_DEFAULT


def compute_needed_chrome_accounts(
    job_count: Optional[int],
    *,
    tabs_per_account: int = 3,
    preferred_acc_id: Optional[str] = None,
    max_accounts: Optional[int] = None,
) -> Optional[int]:
    """
    Tính số cửa sổ Chrome tối thiểu cần mở theo từng cụm `tabs_per_account` (mặc định 3 tab/Chrome):
    - 1..3 bài -> tối đa 1 Chrome; 4..6 bài -> 2 Chrome...
    - Nếu chỉ định `preferred_acc_id` -> tối đa 1 Chrome.
    """
    if str(preferred_acc_id or "").strip():
        return 1
    if max_accounts is not None:
        return max(1, int(max_accounts))
    if job_count is not None:
        cap = max(1, int(tabs_per_account or 3))
        n = max(1, int(job_count))
        return max(1, math.ceil(n / cap))
    return None


def ordered_account_candidates(
    acc_ids: Tuple[str, ...],
    *,
    preferred_acc_id: Optional[str] = None,
    exclude_accs: Optional[Set[str]] = None,
) -> List[str]:
    """Trả về danh sách tài khoản theo thứ tự ưu tiên, loại trừ `exclude_accs`."""
    excl = {str(x).strip() for x in (exclude_accs or set()) if str(x).strip()}
    pref = str(preferred_acc_id or "").strip()
    out: List[str] = []
    if pref and pref in acc_ids and pref not in excl:
        out.append(pref)
    for aid in acc_ids:
        if aid not in excl and aid not in out:
            out.append(aid)
    return out


def call_ensure_chatgpt_accounts_for_jobs(
    cgweb_mod: Any,
    *,
    needed_jobs: Optional[int] = None,
    max_accounts: Optional[int] = None,
    preferred_acc_id: Optional[str] = None,
    exclude_accs: Optional[Set[str]] = None,
    run_hidden: bool = False,
) -> List[str]:
    """Gọi `ensure_all_saved_chatgpt_accounts_open` theo đúng nhu cầu cụm tab, tương thích ngược mock cũ."""
    fn = getattr(cgweb_mod, "ensure_all_saved_chatgpt_accounts_open", None)
    if not callable(fn):
        return []
    kw: Dict[str, Any] = {"run_hidden": run_hidden}
    extra = {
        "needed_jobs": needed_jobs,
        "max_accounts": max_accounts,
        "preferred_acc_id": preferred_acc_id,
        "exclude_accs": exclude_accs,
    }
    try:
        sig = inspect.signature(fn)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        for k, v in extra.items():
            if v is not None and (has_var_kw or k in sig.parameters):
                kw[k] = v
    except Exception:
        pass
    try:
        return list(fn(**kw) or [])
    except TypeError:
        return list(fn(run_hidden=run_hidden) or [])


def cleanup_inactive_tabs_for_port(
    port: int,
    tabs: List[Dict[str, Any]],
    protected_ids: Set[str],
    *,
    cdp_eval_js_fn: Optional[Callable[..., Any]] = None,
    close_tab_fn: Optional[Callable[[int, str], Any]] = None,
    first_seen_map: Optional[Dict[str, float]] = None,
    min_idle_sec_for_untracked: float = 0.0,
    keep_one_if_idle: bool = True,
) -> int:
    """
    Đóng ngay toàn bộ tab không nằm trong `protected_ids` (tab rảnh, tab lỗi, tab dư).
    - Khi đã có ít nhất 1 tab đang chạy trong `protected_ids`: đóng 100% mọi tab khác (0 giữ tab chờ).
    - Khi không có tab nào chạy (`protected_ids` rỗng): chỉ giữ tối đa 1 tab nếu `keep_one_if_idle=True`.
    """
    if not tabs:
        if first_seen_map is not None:
            first_seen_map.clear()
        return 0

    now = time.time()
    existing_ids = {t.get("id") for t in tabs if t.get("id")}
    if first_seen_map is not None:
        for old_k in list(first_seen_map.keys()):
            if old_k not in existing_ids:
                first_seen_map.pop(old_k, None)

    eff_protected = {tid for tid in protected_ids if tid and tid in existing_ids}
    if not eff_protected and keep_one_if_idle:
        preferred = next(
            (
                t.get("id")
                for t in tabs
                if t.get("id")
                and (
                    "chatgpt.com" in (t.get("url") or "")
                    or "gemini.google.com" in (t.get("url") or "")
                )
                and not is_chatgpt_login_page_url(t.get("url") or "")
            ),
            None,
        )
        fallback_tid = preferred or next((t.get("id") for t in tabs if t.get("id")), None)
        if fallback_tid:
            eff_protected.add(fallback_tid)

    closed_count = 0
    for t in tabs:
        tid = t.get("id")
        if not tid or tid in eff_protected:
            if tid and first_seen_map is not None:
                first_seen_map.pop(tid, None)
            continue
        if min_idle_sec_for_untracked > 0.0 and first_seen_map is not None:
            seen_ts = first_seen_map.get(tid)
            if seen_ts is None:
                first_seen_map[tid] = now
                continue
            if (now - seen_ts) < min_idle_sec_for_untracked:
                continue
        ws = t.get("webSocketDebuggerUrl")
        if callable(cdp_eval_js_fn) and ws:
            try:
                cdp_eval_js_fn(
                    ws,
                    "window.onbeforeunload = null; true;",
                    await_promise=False,
                    timeout=0.6,
                )
            except Exception:
                pass
        if callable(close_tab_fn):
            try:
                close_tab_fn(int(port), str(tid))
                closed_count += 1
                if first_seen_map is not None:
                    first_seen_map.pop(tid, None)
            except Exception:
                pass
    return closed_count





