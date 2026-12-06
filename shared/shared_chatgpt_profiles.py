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
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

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


def write_profile_saved_login_state(
    profile_dir: str,
    *,
    logged_in: bool,
    user_email: str = "",
    plan_type: str = "",
    reason: str = "",
) -> None:
    if not profile_dir:
        return
    info_path = os.path.join(profile_dir, ".studio_account_info.json")
    try:
        os.makedirs(profile_dir, exist_ok=True)
        payload = {
            "logged_in": bool(logged_in),
            "user_email": str(user_email or "") if logged_in else "",
            "plan_type": str(plan_type or "") if logged_in else "",
            "reason": str(reason or "") if not logged_in else "",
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
    - Nếu `.studio_account_info.json` ĐÃ ghi rõ `logged_in=False`: trả False ngay để KHÔNG mở Chrome rác!
    - Nếu `.studio_account_info.json` ghi `logged_in=True`: trả True.
    - Chỉ khi chưa có file `.studio_account_info.json`: fallback kiểm tra file Cookies > 45KB (hồ sơ cũ lần đầu).
    """
    data = read_profile_saved_login_state(profile_dir)
    if data:
        if data.get("logged_in") is False:
            return False
        if data.get("logged_in") is True:
            return True
    try:
        cookie_path = os.path.join(profile_dir, "Default", "Network", "Cookies")
        if os.path.exists(cookie_path) and os.path.getsize(cookie_path) > 45000:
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
                if (tok || u.email) {
                    return {
                        logged_in: true,
                        definitive: true,
                        user: u.email || u.name || 'Đã đăng nhập ChatGPT',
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
            return { logged_in: true, definitive: true, user: email || 'Đã đăng nhập ChatGPT' };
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


