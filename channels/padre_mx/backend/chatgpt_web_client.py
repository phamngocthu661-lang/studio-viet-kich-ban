import os
import re
import sys
import json
import time
import socket
import ctypes
import threading
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable, Tuple

import requests
from websockets.sync.client import connect as ws_connect
from .logger_service import log_info, log_warn, log_error

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from shared import shared_chatgpt_profiles as scp
from shared.shared_chatgpt_profiles import (
    build_shared_chatgpt_accounts_config,
    create_shared_active_jobs_map,
    get_shared_active_tabs_for_port,
    has_existing_chrome_data,
    resolve_shared_chatgpt_profile_dir,
)
from shared import shared_title_project_sync as stps

# Cấu hình 5 Tài khoản ChatGPT Web dùng chung 100% cho cả 2 App & cả 2 Kênh
ROOT_DIR = Path(__file__).resolve().parent.parent
if ROOT_DIR.name.lower() == "app":
    ROOT_DIR = ROOT_DIR.parent
elif not (ROOT_DIR / "bin").exists() and (ROOT_DIR.parent / "bin").exists():
    ROOT_DIR = ROOT_DIR.parent


def _has_existing_chrome_data(p: Path) -> bool:
    """Giữ tương thích ngược chữ ký hàm cũ cho các module phụ trợ."""
    return has_existing_chrome_data(p)


def _resolve_persistent_profile_dir(acc_id: str, folder_name: str) -> str:
    """Giữ riêng profile Gemini theo kênh; còn toàn bộ ChatGPT trỏ chung sang D:\\STUDIO_CHATGPT_PROFILES."""
    if str(acc_id or "").startswith("gemini_") or str(folder_name or "").upper().startswith("GEMINI_"):
        local_gem = (ROOT_DIR / "config" / "browser_profiles" / folder_name).resolve()
        local_gem.mkdir(parents=True, exist_ok=True)
        return str(local_gem)
    return resolve_shared_chatgpt_profile_dir(acc_id, folder_name)


ACCOUNTS_CONFIG: Dict[str, Dict[str, Any]] = build_shared_chatgpt_accounts_config()

# Danh sách toàn bộ tài khoản ChatGPT (dùng chung cho mọi vòng lặp)
CHATGPT_ACC_IDS: Tuple[str, ...] = tuple(ACCOUNTS_CONFIG.keys())

_STATE_LOCK = threading.Lock()
_CHROME_HIDDEN_STATE: Dict[str, bool] = {aid: False for aid in CHATGPT_ACC_IDS}
_ACTIVE_JOBS_BY_ACC: Dict[str, Dict[str, str]] = create_shared_active_jobs_map(ACCOUNTS_CONFIG)  # tab_id -> project_id
_PENDING_PROJECTS_BY_ACC: Dict[str, set] = {aid: set() for aid in CHATGPT_ACC_IDS}
ACCOUNT_LIMIT_COOLDOWN_SEC = 1800  # Tạm dừng 30 phút (1800 giây) khi tài khoản bị Limit THẬT
# Lỗi tạm thời (quá thời gian chờ, nghẽn mạng, gửi lệnh trượt...) chỉ nghỉ ngắn 5 phút,
# tránh trường hợp vài lỗi lặt vặt khóa cả 3 nick 30 phút khiến mọi luồng đứng chờ.
ACCOUNT_SOFT_COOLDOWN_SEC = 300
_ACCOUNT_COOLDOWN_UNTIL: Dict[str, float] = {aid: 0.0 for aid in CHATGPT_ACC_IDS}
_ACCOUNT_COOLDOWN_REASON: Dict[str, str] = {aid: "" for aid in CHATGPT_ACC_IDS}


class AccountNotLoggedInError(RuntimeError):
    """Ngoại lệ khi tài khoản ChatGPT chưa đăng nhập."""


class AccountRateLimitError(RuntimeError):
    """Ngoại lệ chuyên biệt khi tài khoản ChatGPT bị giới hạn (Rate Limit / Quota / Không phản hồi)."""

    def __init__(self, acc_id: str, message: str = "", real_limit: bool = True):
        super().__init__(message)
        self.acc_id = acc_id
        self.message = message
        # True = ChatGPT báo Limit thật (đã khóa 30 phút); False = lỗi tạm thời (chỉ nghỉ ngắn)
        self.real_limit = bool(real_limit)

    def __reduce__(self):
        # Cho phép copy/pickle ngoại lệ giữa các luồng (trước đây lỗi "missing 'message'")
        return (self.__class__, (self.acc_id, self.message, self.real_limit))


def is_real_rate_limit_error(err: BaseException) -> bool:
    """True khi lỗi là Limit thật từ ChatGPT (nick đã bị khóa 30 phút ở nơi phát hiện)."""
    return isinstance(err, AccountRateLimitError) and bool(getattr(err, "real_limit", True))


def mark_account_rate_limited(
    acc_id: str,
    reason: str = "",
    cooldown_sec: int = ACCOUNT_LIMIT_COOLDOWN_SEC,
) -> float:
    """
    Đánh dấu tài khoản `acc_id` bị Limit -> Tạm dừng nhận kịch bản mới trong `cooldown_sec` (mặc định 30 phút = 1800s).
    Sau đúng 30 phút hệ thống sẽ tự động mở khóa để thử lại.
    """
    if acc_id not in ACCOUNTS_CONFIG:
        return 0.0
    now = time.time()
    until_ts = now + max(60, int(cooldown_sec))
    clean_reason = (reason or "Tài khoản chạm giới hạn (Rate Limit / Timeout)").strip()[:180]
    with _STATE_LOCK:
        _ACCOUNT_COOLDOWN_UNTIL[acc_id] = until_ts
        _ACCOUNT_COOLDOWN_REASON[acc_id] = clean_reason
        if acc_id in _PENDING_PROJECTS_BY_ACC:
            _PENDING_PROJECTS_BY_ACC[acc_id].clear()
    _STATUS_CACHE["ts"] = 0.0
    resume_str = time.strftime("%H:%M:%S", time.localtime(until_ts))
    label = ACCOUNTS_CONFIG.get(acc_id, {}).get("label", acc_id)
    log_warn(
        f"⏸️ [{label}] Phát hiện bị LIMIT / nghẽn ({clean_reason}) -> "
        f"Tạm dừng {label} trong {int(cooldown_sec // 60)} phút (Mở lại lúc {resume_str}) và chuyển kịch bản sang nick khác!",
        category="CHROME",
    )
    return until_ts


def is_account_in_cooldown(acc_id: str) -> tuple[bool, int, str]:
    """
    Kiểm tra xem `acc_id` có đang trong thời gian tạm dừng 30 phút vì Limit hay không.
    Tự động mở khóa ngay khi hết 30 phút.
    """
    if acc_id not in ACCOUNTS_CONFIG:
        return False, 0, ""
    now = time.time()
    unlocked_now = False
    with _STATE_LOCK:
        until_ts = float(_ACCOUNT_COOLDOWN_UNTIL.get(acc_id, 0.0) or 0.0)
        reason = str(_ACCOUNT_COOLDOWN_REASON.get(acc_id, "") or "")
        if until_ts <= 0.0:
            return False, 0, ""
        if now >= until_ts:
            _ACCOUNT_COOLDOWN_UNTIL[acc_id] = 0.0
            _ACCOUNT_COOLDOWN_REASON[acc_id] = ""
            unlocked_now = True
        else:
            return True, int(round(until_ts - now)), reason
    if unlocked_now:
        label = ACCOUNTS_CONFIG.get(acc_id, {}).get("label", acc_id)
        log_info(
            f"▶️ [{label}] Đã hết 30 phút tạm dừng Limit -> Tự động mở khóa {label} để hoạt động trở lại!",
            category="CHROME",
        )
    return False, 0, ""


def clear_account_cooldown(acc_id: Optional[str] = None) -> None:
    """Xóa trạng thái tạm dừng Limit cho 1 hoặc toàn bộ tài khoản."""
    with _STATE_LOCK:
        targets = [acc_id] if (acc_id and acc_id in ACCOUNTS_CONFIG) else list(ACCOUNTS_CONFIG.keys())
        for aid in targets:
            _ACCOUNT_COOLDOWN_UNTIL[aid] = 0.0
            _ACCOUNT_COOLDOWN_REASON[aid] = ""
    _STATUS_CACHE["ts"] = 0.0


def get_earliest_cooldown_remaining_sec(candidate_accs: Optional[List[str]] = None) -> int:
    """Trả về số giây còn lại ngắn nhất để ít nhất 1 tài khoản thoát khỏi trạng thái tạm dừng 30 phút."""
    accs = candidate_accs or list(ACCOUNTS_CONFIG.keys())
    rem_list: List[int] = []
    for aid in accs:
        in_cd, rem_s, _ = is_account_in_cooldown(aid)
        if not in_cd:
            return 0
        if rem_s > 0:
            rem_list.append(rem_s)
    return min(rem_list) if rem_list else 0


_RATE_LIMIT_PATTERNS = re.compile(
    r"(?:"
    r"you(?:['’]?ve|\s+have)?\s+reached\s+(?:your|the)(?:\s+\w+){0,3}\s+(?:limit|usage\s+cap|message\s+cap|cap|quota)|"
    r"you(?:['’]?ve|\s+have)?\s+hit\s+(?:your|the)(?:\s+\w+){0,3}\s+(?:limit|cap|quota)|"
    r"rate\s+limit|"
    r"usage\s+cap|"
    r"usage\s+limit|"
    r"message\s+cap|"
    r"too\s+many\s+requests|"
    r"requests\s+too\s+quickly|"
    r"wait\s+before\s+generating\s+more\s+images|"
    r"image\s+generation\s+limit|"
    r"limit\s+for\s+image\s+generations|"
    r"try\s+again\s+in\s+\d+\s*(?:minute|minutes|hour|hours)|"
    r"please\s+wait\s+\d+\s*(?:minute|minutes|hour|hours)\s+before|"
    r"unusual\s+activity\s+from\s+your\s+system|"
    r"subscription\s+(?:expired|inactive|ended)|"
    r"session\s+has\s+expired|"
    r"đã\s+đạt\s+giới\s+hạn|"
    r"vượt\s+quá\s+giới\s+hạn"
    r")",
    flags=re.IGNORECASE,
)


def _detect_rate_limit_in_text(text: str, max_len_for_content_check: int = 900) -> str:
    """Phát hiện thông báo giới hạn (Rate Limit / Quota) từ văn bản trả về hoặc banner cảnh báo của ChatGPT."""
    t = (text or "").strip()
    if not t or len(t) > max_len_for_content_check:
        return ""
    m = _RATE_LIMIT_PATTERNS.search(t)
    if m:
        return t[:180].replace("\n", " ").strip()
    return ""


CHATGPT_GUARD_URL = "https://chatgpt.com/?studio_login_guard=1#studio_login_guard"
_PROTECTED_WS_URLS: set = set()


def _fresh_guard_url() -> str:
    """Tạo URL trang chủ ChatGPT kèm timestamp query duy nhất để Page.navigate luôn tải trang mới thật sự (không bị Chrome coi là cuộn hash cùng trang)."""
    return f"https://chatgpt.com/?studio_login_guard={int(time.time() * 1000)}#studio_login_guard"


MAX_THREADS_PER_ACCOUNT = 3
COMPOSER_SELECTOR = (
    '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], '
    'div.ProseMirror[contenteditable="true"], [data-composer-markdown], '
    'div[role="textbox"][contenteditable="true"], main textarea'
)
# Kiểm tra ô soạn thảo THẬT đang hiển thị (bỏ qua ProseMirror 0x0 ẩn từ route Home khi chuyển SPA sang Project)
_VISIBLE_COMPOSER_CHECK_JS = (
    "(() => {"
    f"  const els = Array.from(document.querySelectorAll('{COMPOSER_SELECTOR}'));"
    "  const vis = els.find(c => { const r = c.getBoundingClientRect(); return r.width > 40 && r.height > 10 && !c.closest('[hidden],[inert],[aria-hidden=\"true\"]'); });"
    "  if (!vis) return false;"
    "  const fm = vis.closest('form');"
    "  const addBtn = fm ? fm.querySelector('button[aria-label=\"Add files and more\"]') : null;"
    "  if (addBtn && addBtn.disabled) return false;"
    "  return true;"
    "})()"
)
_STATUS_CACHE: Dict[str, Any] = {
    "ts": 0.0,
    "data": None,
}
_LAST_VERIFIED_LOGIN_BY_PORT: Dict[int, Dict[str, Any]] = {}
_LAST_BLANK_NAV_TS_BY_PORT: Dict[int, float] = {}
_KNOWN_EMAILS: Dict[str, str] = {}
_WS_LOCKS: Dict[str, threading.Lock] = {}
_ACC_TAB_LOCKS: Dict[str, threading.RLock] = {aid: threading.RLock() for aid in CHATGPT_ACC_IDS}
_ACC_PROJECT_CREATE_LOCKS: Dict[str, threading.Lock] = {aid: threading.Lock() for aid in CHATGPT_ACC_IDS}
_PORT_UI_ACTIVE_LOCKS: Dict[str, threading.Lock] = {str(cfg["port"]): threading.Lock() for cfg in ACCOUNTS_CONFIG.values()}
_PORT_INJECT_LOCKS: Dict[int, threading.Lock] = {cfg["port"]: threading.Lock() for cfg in ACCOUNTS_CONFIG.values()}
_ROUND_ROBIN_IDX = 0
_LAST_ACTIVITY_TS_BY_ACC: Dict[str, float] = {aid: 0.0 for aid in CHATGPT_ACC_IDS}
_UNTRACKED_TAB_FIRST_SEEN: Dict[int, Dict[str, float]] = {}
_CHATGPT_IDLE_WATCHER_STARTED = False
_CHATGPT_IDLE_WATCHER_LOCK = threading.Lock()
_BUSY_OPENING_ACCS: set = set()


def _touch_account_activity(acc_id: Optional[str]) -> None:
    aid = str(acc_id or "").strip()
    if aid and aid in ACCOUNTS_CONFIG:
        _LAST_ACTIVITY_TS_BY_ACC[aid] = time.time()


def _close_cdp_tab(port: int, tab_id: str) -> bool:
    if not tab_id:
        return False
    try:
        r = requests.get(f"http://127.0.0.1:{int(port)}/json/close/{tab_id}", timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def find_chrome_executable() -> str:
    """Tìm đường dẫn Google Chrome (hoặc Microsoft Edge Chromium dự phòng) trên Windows."""
    candidates = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return "chrome.exe"


def _cdp_get_tabs(port: int, timeout: float = 2.5) -> Optional[List[Dict[str, Any]]]:
    """Lấy danh sách các tab đang mở từ cổng CDP của Chrome (kiểm tra nhanh socket 350ms trước, tự động thử lại nếu Chrome đang tải nặng)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.35)
            if s.connect_ex(("127.0.0.1", int(port))) != 0:
                return None
        for _attempt in range(2):
            try:
                resp = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=max(1.5, timeout))
                if resp.status_code == 200:
                    tabs = resp.json()
                    return [t for t in tabs if t.get("type") == "page"]
            except Exception:
                time.sleep(0.2)
    except Exception:
        pass
    return None


def _install_chatgpt_tab_protection_js(ws_url: str) -> None:
    """
    Gắn chốt bảo vệ '#studio_login_guard' trên Tab ChatGPT (thông qua Page.addScriptToEvaluateOnNewDocument,
    bọc History.pushState/replaceState và setInterval 250ms) để ngăn mọi tiến trình dọn tab bên ngoài
    đóng nhầm hoặc chuyển hướng các Tab đang viết kịch bản.
    """
    if not ws_url:
        return
    guard_script = r"""
    (() => {
        try {
            window.onbeforeunload = null;
            const ensureGuardHash = () => {
                try {
                    const host = (window.location.hostname || '').toLowerCase();
                    if ((host.includes('chatgpt.com') || host.includes('openai.com')) && !window.location.hash.includes('studio_login_guard')) {
                        const cleanUrl = window.location.pathname + window.location.search + '#studio_login_guard';
                        window.history.replaceState(window.history.state, '', cleanUrl);
                    }
                } catch (e) {}
            };
            if (!window.__studioHistoryPatched) {
                window.__studioHistoryPatched = true;
                const origPush = window.history.pushState;
                const origReplace = window.history.replaceState;
                const patchUrl = (u) => {
                    if (typeof u === 'string' && u.length > 0 && !u.includes('studio_login_guard')) {
                        return u.split('#')[0] + '#studio_login_guard';
                    }
                    return u;
                };
                if (typeof origPush === 'function') {
                    window.history.pushState = function(state, title, url) {
                        return origPush.call(this, state, title, patchUrl(url));
                    };
                }
                if (typeof origReplace === 'function') {
                    window.history.replaceState = function(state, title, url) {
                        return origReplace.call(this, state, title, patchUrl(url));
                    };
                }
            }
            ensureGuardHash();
            if (!window.__chatgptTabProtectionTimer) {
                window.__chatgptTabProtectionTimer = setInterval(ensureGuardHash, 250);
            }
        } catch (e) {}
        return true;
    })()
    """
    with _STATE_LOCK:
        ws_lock = _WS_LOCKS.setdefault(ws_url, threading.Lock())
    with ws_lock:
        try:
            with ws_connect(ws_url, open_timeout=2.5, close_timeout=1.2) as ws:
                ws.send(
                    json.dumps(
                        {
                            "id": 9103,
                            "method": "Runtime.evaluate",
                            "params": {"expression": guard_script, "returnByValue": True},
                        }
                    )
                )
                ws.recv(timeout=1.2)
        except Exception:
            pass


def _project_guard_url(project_url: Optional[str] = None) -> str:
    """Trả về URL đích có gắn hash `#studio_login_guard` (giữ nguyên đường dẫn `/g/g-p-.../project` nếu có)."""
    raw = str(project_url or "").strip()
    if not raw:
        return CHATGPT_GUARD_URL
    base = raw.split("#")[0].strip()
    return f"{base}#studio_login_guard"


def _cdp_navigate(ws_url: str, url: str = CHATGPT_GUARD_URL, timeout: float = 3.0) -> bool:
    """Điều hướng tab tới URL bằng giao thức CDP Page.navigate (kèm cài sẵn chốt bảo vệ #studio_login_guard)."""
    if not ws_url:
        return False
    if url == CHATGPT_GUARD_URL or ("chatgpt.com" in url and "/c/" not in url and "/g/" not in url):
        url = _fresh_guard_url()
    elif "chatgpt.com" in url and "studio_login_guard" not in url:
        url = f"{url.split('#')[0]}#studio_login_guard"
    _install_chatgpt_tab_protection_js(ws_url)
    with _STATE_LOCK:
        ws_lock = _WS_LOCKS.setdefault(ws_url, threading.Lock())
    with ws_lock:
        try:
            with ws_connect(ws_url, open_timeout=3.0, close_timeout=1.5) as ws:
                msg_id = int(time.time() * 1000) % 1000000 + 7
                ws.send(json.dumps({"id": msg_id, "method": "Page.navigate", "params": {"url": url}}))
                ws.recv(timeout=timeout)
                return True
        except Exception:
            return False


def _extract_port_and_tab(ws_url: str) -> Tuple[str, str]:
    parts = str(ws_url or "").rstrip("/").split("/")
    tab_id = parts[-1] if parts else ""
    port_str = "9222"
    for seg in parts:
        if ":" in seg:
            port_str = seg.split(":")[-1]
    return port_str, tab_id


def _cdp_eval_js(ws_url: str, expression: str, await_promise: bool = True, timeout: float = 15.0) -> Any:
    """Thực thi biểu thức JavaScript trực tiếp trong Tab Chrome thông qua CDP WebSocket (có khóa đồng bộ & chống ngủ nền mỗi tab)."""
    if not ws_url:
        return None
    with _STATE_LOCK:
        ws_lock = _WS_LOCKS.setdefault(ws_url, threading.Lock())
    with ws_lock:
        try:
            if await_promise:
                # Kích hoạt nhanh tab để Chrome không bao giờ làm chậm setTimeout bên trong Promise
                # (nhưng nhường nếu cùng port đang thực hiện thao tác click UI tạo Project)
                port_str, tab_id = _extract_port_and_tab(ws_url)
                port_ui_lock = _PORT_UI_ACTIVE_LOCKS.get(port_str)
                can_activate = not (port_ui_lock is not None and port_ui_lock.locked())
                if can_activate and tab_id and len(tab_id) >= 16:
                    try:
                        requests.get(f"http://127.0.0.1:{port_str}/json/activate/{tab_id}", timeout=1.2)
                        time.sleep(0.05)
                    except Exception:
                        pass
            with ws_connect(ws_url, open_timeout=4.0, close_timeout=2.0, max_size=32 * 1024 * 1024) as ws:
                msg_id = int(time.time() * 1000) % 1000000 + 1
                payload = {
                    "id": msg_id,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": expression,
                        "returnByValue": True,
                        "awaitPromise": await_promise,
                    },
                }
                ws.send(json.dumps(payload))
                deadline = time.time() + timeout
                while time.time() < deadline:
                    raw = ws.recv(timeout=max(0.5, deadline - time.time()))
                    data = json.loads(raw)
                    if data.get("id") == msg_id:
                        res = data.get("result", {}).get("result", {})
                        return res.get("value")
        except Exception:
            pass
    return None


def _cdp_send_cmd(
    ws: Any,
    msg_id: int,
    method: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
    deadline = time.time() + timeout
    while time.time() < deadline:
        raw = ws.recv(timeout=max(0.3, deadline - time.time()))
        data = json.loads(raw)
        if data.get("id") == msg_id:
            return data
    return {}


def _cdp_real_click_target(
    ws_url: str,
    js_find_target_expr: str,
    timeout: float = 8.0,
    hover_target_js: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Tìm tọa độ phần tử DOM bằng JS rồi bấm bằng sự kiện chuột thật CDP (`Input.dispatchMouseEvent`),
    hỗ trợ tùy chọn `hover_target_js` để rê chuột mở các nút ẩn CSS `:hover` (như nút `+` Add new project).
    """
    if not ws_url:
        return {"found": False, "clicked": False, "error": "Thiếu ws_url"}
    port_str, tab_id = _extract_port_and_tab(ws_url)
    with _STATE_LOCK:
        ws_lock = _WS_LOCKS.setdefault(ws_url, threading.Lock())
    with ws_lock:
        try:
            if tab_id and len(tab_id) >= 16:
                try:
                    requests.get(f"http://127.0.0.1:{port_str}/json/activate/{tab_id}", timeout=1.5)
                    time.sleep(0.08)
                except Exception:
                    pass
            with ws_connect(ws_url, open_timeout=4.0, close_timeout=2.0, max_size=16 * 1024 * 1024) as ws:
                base_id = int(time.time() * 1000) % 800000 + 100
                _cdp_send_cmd(ws, base_id, "Page.bringToFront", {}, timeout=2.5)
                if hover_target_js:
                    hov_resp = _cdp_send_cmd(
                        ws,
                        base_id + 1,
                        "Runtime.evaluate",
                        {
                            "expression": hover_target_js,
                            "returnByValue": True,
                            "awaitPromise": True,
                        },
                        timeout=4.0,
                    )
                    hval = hov_resp.get("result", {}).get("result", {}).get("value")
                    if isinstance(hval, dict) and hval.get("found"):
                        hx = float(hval.get("x") or 0.0)
                        hy = float(hval.get("y") or 0.0)
                        if hx > 0.0 or hy > 0.0:
                            _cdp_send_cmd(ws, base_id + 2, "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": hx, "y": hy}, timeout=2.5)
                            time.sleep(0.35)
                eval_resp = _cdp_send_cmd(
                    ws,
                    base_id + 3,
                    "Runtime.evaluate",
                    {
                        "expression": js_find_target_expr,
                        "returnByValue": True,
                        "awaitPromise": True,
                    },
                    timeout=timeout,
                )
                val = eval_resp.get("result", {}).get("result", {}).get("value")
                if not isinstance(val, dict) or not val.get("found"):
                    return val if isinstance(val, dict) else {"found": False, "clicked": False, "error": "Không tìm thấy phần tử đích"}
                cx = float(val.get("x") or 0.0)
                cy = float(val.get("y") or 0.0)
                if cx <= 0.0 and cy <= 0.0:
                    return {**val, "clicked": False, "error": "Tọa độ phần tử bằng 0"}
                _cdp_send_cmd(ws, base_id + 4, "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy}, timeout=2.5)
                time.sleep(0.12)
                _cdp_send_cmd(
                    ws,
                    base_id + 5,
                    "Input.dispatchMouseEvent",
                    {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
                    timeout=2.5,
                )
                time.sleep(0.06)
                _cdp_send_cmd(
                    ws,
                    base_id + 6,
                    "Input.dispatchMouseEvent",
                    {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
                    timeout=2.5,
                )
                return {**val, "clicked": True}
        except Exception as e:
            return {"found": False, "clicked": False, "error": str(e)}


def _cdp_press_escape(ws_url: str) -> None:
    if not ws_url:
        return
    with _STATE_LOCK:
        ws_lock = _WS_LOCKS.setdefault(ws_url, threading.Lock())
    with ws_lock:
        try:
            with ws_connect(ws_url, open_timeout=2.5, close_timeout=1.5) as ws:
                base_id = int(time.time() * 1000) % 900000 + 200
                _cdp_send_cmd(
                    ws,
                    base_id,
                    "Input.dispatchKeyEvent",
                    {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27},
                    timeout=2.0,
                )
                _cdp_send_cmd(
                    ws,
                    base_id + 1,
                    "Input.dispatchKeyEvent",
                    {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27},
                    timeout=2.0,
                )
        except Exception:
            pass


def _get_pids_using_profile(profile_dir: str, port: int) -> List[int]:
    """Tìm các Process ID của cửa sổ Chrome thuộc về Profile/Port tương ứng."""
    pids: List[int] = []
    try:
        norm_prof = os.path.normpath(profile_dir).lower()
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe' OR Name = 'msedge.exe'\" | "
            "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="ignore",
        )
        if res.stdout.strip():
            items = json.loads(res.stdout.strip())
            if isinstance(items, dict):
                items = [items]
            for it in items:
                cmd = str(it.get("CommandLine") or "").lower()
                pid = it.get("ProcessId")
                if pid and (f"--remote-debugging-port={port}" in cmd or norm_prof in cmd):
                    pids.append(int(pid))
    except Exception:
        pass
    return pids


def _move_chrome_windows_for_pids(pids: List[int], visible: bool, bring_to_front: bool = False) -> int:
    """Ẩn cửa sổ Chrome xuống tọa độ (-3200, -3200) hoặc đưa trở lại màn hình bằng Win32 API."""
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
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pid_set:
                if visible:
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    user32.SetWindowPos(hwnd, 0, 90, 50, 1280, 860, SWP_SHOWWINDOW)
                    if bring_to_front:
                        user32.SetForegroundWindow(hwnd)
                else:
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    user32.SetWindowPos(hwnd, 0, -3200, -3200, 1280, 860, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
                moved_count += 1
            return True

        cb_func = WNDENUMPROC(enum_cb)
        user32.EnumWindows(cb_func, 0)
    except Exception:
        pass
    return moved_count


def _set_single_port_cdp_window_bounds(port: int, visible: bool = False, offset_idx: int = 0) -> int:
    """Dùng trực tiếp CDP Browser.getWindowForTarget + Browser.setWindowBounds để ẩn/hiện cửa sổ ở (-3200, -3200) với windowState='normal'."""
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
                if wid:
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
                    if visible:
                        left_pos = 50 + (offset_idx * 45)
                        top_pos = 35 + (offset_idx * 35)
                        ws.send(
                            json.dumps(
                                {
                                    "id": 3,
                                    "method": "Browser.setWindowBounds",
                                    "params": {
                                        "windowId": wid,
                                        "bounds": {
                                            "left": left_pos,
                                            "top": top_pos,
                                            "width": 1240,
                                            "height": 860,
                                        },
                                    },
                                }
                            )
                        )
                        ws.recv(timeout=2.0)
                        ws.send(json.dumps({"id": 4, "method": "Page.bringToFront", "params": {}}))
                        ws.recv(timeout=2.0)
                    else:
                        ws.send(
                            json.dumps(
                                {
                                    "id": 3,
                                    "method": "Browser.setWindowBounds",
                                    "params": {
                                        "windowId": wid,
                                        "bounds": {
                                            "left": -3200,
                                            "top": -3200,
                                            "width": 1100,
                                            "height": 850,
                                        },
                                    },
                                }
                            )
                        )
                        ws.recv(timeout=2.0)
                    changed += 1
                    break
        except Exception:
            pass
    return changed


def set_chrome_window_visibility(visible: bool = True, acc_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Ẩn toàn bộ cửa sổ Chrome xuống chạy ngầm (-3200, -3200) hoặc hiện lại lên màn hình.
    Chuẩn API #3 trong Master Blueprint V6.0 (kết hợp CDP Browser.setWindowBounds + Win32 API).
    """
    target_accs = [acc_id] if acc_id and acc_id in ACCOUNTS_CONFIG else list(ACCOUNTS_CONFIG.keys())
    total_moved = 0
    for idx, aid in enumerate(target_accs):
        cfg = ACCOUNTS_CONFIG[aid]
        with _STATE_LOCK:
            _CHROME_HIDDEN_STATE[aid] = not bool(visible)
        total_moved += _set_single_port_cdp_window_bounds(cfg["port"], visible=bool(visible), offset_idx=idx)
        pids = _get_pids_using_profile(cfg["profile_dir"], cfg["port"])
        total_moved += _move_chrome_windows_for_pids(pids, visible=bool(visible), bring_to_front=bool(visible))

    log_info(
        f"Đã {'hiện lại' if visible else 'ẩn ngầm (-3200, -3200)'} cửa sổ Chrome ({total_moved} cửa sổ bị tác động).",
        category="CHROME",
    )
    return {
        "success": True,
        "ok": True,
        "visible": bool(visible),
        "acc_id": acc_id,
        "windows_affected": total_moved,
        "hidden_state": dict(_CHROME_HIDDEN_STATE),
    }


set_all_chrome_visibility = set_chrome_window_visibility


def ensure_chrome_debug_browser_open(
    open_chatgpt_home: bool = True,
    force_bring_to_front: bool = True,
    run_hidden: bool = False,
    acc_id: str = "acc_1",
    fast_if_already_open: bool = False,
    manual_login: bool = False,
    verify_logged_in: bool = False,
    close_if_logged_out: bool = False,
) -> Dict[str, Any]:
    """
    Đảm bảo trình duyệt Chrome của tài khoản (acc_1 … acc_5) đã mở với cổng CDP.
    Nếu chưa mở sẽ khởi chạy Chrome với Profile riêng biệt.
    Khi `manual_login=True`, đánh dấu grace đăng nhập thủ công để không tự tắt Chrome.
    Khi `verify_logged_in=True`, kiểm tra phiên đăng nhập thực tế và tự tắt nếu `close_if_logged_out=True`.
    Chuẩn API #2 trong Master Blueprint V6.0.
    """
    if acc_id not in ACCOUNTS_CONFIG:
        acc_id = "acc_1"
    cfg = ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    profile_dir = cfg["profile_dir"]
    os.makedirs(profile_dir, exist_ok=True)
    _touch_account_activity(acc_id)
    if manual_login:
        scp.mark_manual_login_opened(acc_id)
    try:
        _start_chatgpt_idle_browser_watcher()
    except Exception:
        pass

    acc_lock = _ACC_TAB_LOCKS.setdefault(acc_id, threading.RLock())
    with _STATE_LOCK:
        _BUSY_OPENING_ACCS.add(acc_id)
    try:
        with acc_lock:
            tabs = _cdp_get_tabs(port)
            already_running = tabs is not None

            if already_running and fast_if_already_open and not verify_logged_in:
                return {
                    "success": True,
                    "acc_id": acc_id,
                    "label": cfg["label"],
                    "port": port,
                    "profile_dir": profile_dir,
                    "browser_open": True,
                    "open_tabs_count": len(tabs) if tabs else 0,
                }

            if tabs is None:
                chrome_exe = find_chrome_executable()
                start_url = CHATGPT_GUARD_URL if open_chatgpt_home else "about:blank"
                pos_arg = f"--window-position={'-3200,-3200' if run_hidden else '90,50'}"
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
                # Kiểm tra xem tiến trình Python hiện tại đã nằm trên Màn hình chính (WinSta0 + Default Desktop) chưa.
                is_interactive_winsta0 = True
                if os.name == "nt" and not os.environ.get("PYTEST_CURRENT_TEST") and "pytest" not in sys.modules:
                    try:
                        import ctypes
                        u32 = ctypes.windll.user32
                        k32 = ctypes.windll.kernel32
                        h_winsta = u32.GetProcessWindowStation()
                        buf = ctypes.create_unicode_buffer(128)
                        needed = ctypes.c_ulong(0)
                        # UOI_NAME = 2
                        if u32.GetUserObjectInformationW(h_winsta, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
                            winsta_name = (buf.value or "").strip()
                            if winsta_name and "winsta0" not in winsta_name.lower():
                                is_interactive_winsta0 = False
                        if is_interactive_winsta0:
                            h_desk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
                            buf_d = ctypes.create_unicode_buffer(128)
                            if u32.GetUserObjectInformationW(h_desk, 2, buf_d, ctypes.sizeof(buf_d), ctypes.byref(needed)):
                                desk_name = (buf_d.value or "").strip()
                                if desk_name and desk_name.lower() != "default":
                                    is_interactive_winsta0 = False
                    except Exception:
                        is_interactive_winsta0 = True

                launched_via_it = False
                if os.name == "nt" and not is_interactive_winsta0:
                    try:
                        bat_dir = (
                            r"E:\CACHE\App_Viet_Kich_Ban_Mexico_Chrome"
                            if os.path.exists("E:/")
                            else os.path.join(os.environ.get("LOCALAPPDATA") or str(ROOT_DIR), "App_Viet_Kich_Ban_Mexico_Chrome")
                        )
                        os.makedirs(bat_dir, exist_ok=True)
                        bat_path = os.path.join(bat_dir, f"launch_chrome_{acc_id}.bat")
                        with open(bat_path, "w", encoding="utf-8") as bf:
                            bf.write(
                                f'@echo off\r\nchcp 65001 >nul\r\nstart "" "{chrome_exe}" '
                                f'--remote-debugging-port={port} "--user-data-dir={profile_dir}" '
                                f'--remote-allow-origins=* --no-first-run --no-default-browser-check '
                                f'--disable-blink-features=AutomationControlled '
                                f'--disable-background-timer-throttling --disable-backgrounding-occluded-windows '
                                f'--disable-renderer-backgrounding --disable-popup-blocking '
                                f'--new-window {pos_arg} --window-size=1280,860 "{start_url}"\r\n'
                            )
                        task_name = f"AppVietKichBan_Chrome_{acc_id}"
                        subprocess.run(
                            ["schtasks", "/Create", "/TN", task_name, "/TR", f'"{bat_path}"', "/SC", "ONCE", "/ST", "00:00", "/IT", "/F"],
                            capture_output=True,
                            timeout=4,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                        )
                        subprocess.run(
                            ["schtasks", "/Run", "/TN", task_name],
                            capture_output=True,
                            timeout=4,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                        )
                        for _ in range(18):
                            time.sleep(0.35)
                            tabs = _cdp_get_tabs(port)
                            if tabs is not None:
                                launched_via_it = True
                                break
                    except Exception:
                        launched_via_it = False

                if not launched_via_it and tabs is None:
                    subprocess.Popen(
                        args,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                    )
                    # Đợi cổng CDP sẵn sàng
                    for _ in range(30):
                        time.sleep(0.35)
                        tabs = _cdp_get_tabs(port)
                        if tabs is not None:
                            break

        with _STATE_LOCK:
            _CHROME_HIDDEN_STATE[acc_id] = bool(run_hidden)

        if tabs is not None:
            has_chatgpt = any("chatgpt.com" in (t.get("url") or "") for t in tabs)
            if open_chatgpt_home and not has_chatgpt:
                # Nếu chỉ đang có 1 tab about:blank thì chuyển luôn tab đó sang CHATGPT_GUARD_URL
                blank_tab = next((t for t in tabs if (t.get("url") or "").startswith("about:blank")), None)
                if blank_tab and blank_tab.get("webSocketDebuggerUrl"):
                    _cdp_navigate(blank_tab["webSocketDebuggerUrl"], CHATGPT_GUARD_URL, timeout=2.5)
                    time.sleep(0.35)
                    tabs = _cdp_get_tabs(port) or tabs
                else:
                    try:
                        resp_new = requests.put(f"http://127.0.0.1:{port}/json/new?https://chatgpt.com/?studio_login_guard=1", timeout=3)
                        if resp_new.status_code == 200:
                            t_info = resp_new.json()
                            if t_info.get("webSocketDebuggerUrl"):
                                _install_chatgpt_tab_protection_js(t_info["webSocketDebuggerUrl"])
                        tabs = _cdp_get_tabs(port) or tabs
                    except Exception:
                        pass
            for t in (tabs or []):
                t_url = t.get("url") or ""
                t_ws = t.get("webSocketDebuggerUrl")
                if t_ws and ("chatgpt.com" in t_url or "openai.com" in t_url):
                    _install_chatgpt_tab_protection_js(t_ws)

        if not already_running or force_bring_to_front or run_hidden:
            _set_single_port_cdp_window_bounds(port, visible=not run_hidden)
            pids = _get_pids_using_profile(profile_dir, port)
            if run_hidden:
                _move_chrome_windows_for_pids(pids, visible=False, bring_to_front=False)
            elif force_bring_to_front:
                _move_chrome_windows_for_pids(pids, visible=True, bring_to_front=True)

        _STATUS_CACHE["ts"] = 0.0
        if verify_logged_in and tabs is not None:
            ok_login, st_login = verify_account_logged_in(
                acc_id,
                wait_sec=2.5 if already_running else 7.0,
                close_if_logged_out=bool(close_if_logged_out and not manual_login),
            )
            if not ok_login:
                closed_flag = bool(close_if_logged_out and not manual_login and not scp.is_manual_login_grace_active(acc_id))
                return {
                    "success": not closed_flag,
                    "acc_id": acc_id,
                    "label": cfg["label"],
                    "port": port,
                    "profile_dir": profile_dir,
                    "browser_open": False if closed_flag else bool(st_login.get("browser_open")),
                    "logged_in": False,
                    "logged_out_closed": closed_flag,
                    "email": st_login.get("email") or "Chưa đăng nhập ChatGPT",
                    "open_tabs_count": 0 if closed_flag else int(st_login.get("open_tabs_count") or 0),
                }
            return {
                "success": True,
                "acc_id": acc_id,
                "label": cfg["label"],
                "port": port,
                "profile_dir": profile_dir,
                "browser_open": True,
                "logged_in": True,
                "email": st_login.get("email") or "Đã đăng nhập ChatGPT",
                "user_email": st_login.get("user_email") or "",
                "user_id": st_login.get("user_id") or "",
                "identity_key": st_login.get("identity_key") or "",
                "open_tabs_count": int(st_login.get("open_tabs_count") or len(tabs or [])),
            }

        log_info(
            f"Đã mở trình duyệt {cfg['label']} (Cổng {port} | Profile: {profile_dir} | Số tab: {len(tabs) if tabs else 0})",
            category="CHROME",
        )
        return {
            "success": tabs is not None,
            "acc_id": acc_id,
            "label": cfg["label"],
            "port": port,
            "profile_dir": profile_dir,
            "browser_open": tabs is not None,
            "open_tabs_count": len(tabs) if tabs else 0,
        }
    finally:
        _touch_account_activity(acc_id)
        with _STATE_LOCK:
            _BUSY_OPENING_ACCS.discard(acc_id)


def _is_login_page_url(url: str) -> bool:
    """Chỉ xét phần địa chỉ trước dấu ? và # để không nhầm với tham số studio_login_guard của app."""
    return scp.is_chatgpt_login_page_url(url)


def close_account_chrome(acc_id: str, reason: str = "") -> Dict[str, Any]:
    """Đóng sạch cửa sổ Chrome của riêng tài khoản `acc_id` và dọn cache/lease."""
    if acc_id not in ACCOUNTS_CONFIG:
        return {"ok": False, "error": f"Unknown acc_id: {acc_id}"}
    cfg = ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    profile_dir = cfg["profile_dir"]
    with _STATE_LOCK:
        _PENDING_PROJECTS_BY_ACC.setdefault(acc_id, set()).clear()
        acc_jobs = _ACTIVE_JOBS_BY_ACC.get(acc_id)
        if acc_jobs is not None:
            acc_jobs.clear()
        _LAST_VERIFIED_LOGIN_BY_PORT.pop(port, None)
        _CHROME_HIDDEN_STATE[acc_id] = False
        _LAST_ACTIVITY_TS_BY_ACC[acc_id] = 0.0
        _UNTRACKED_TAB_FIRST_SEEN.pop(port, None)
        _STATUS_CACHE["ts"] = 0.0
    res = scp.close_chrome_browser_instance(
        port,
        profile_dir,
        cdp_get_tabs_fn=_cdp_get_tabs,
        ws_connect_fn=ws_connect,
        get_pids_fn=_get_pids_using_profile,
        requests_mod=requests,
    )
    reason_clean = str(reason or "").strip()
    log_warn(
        f"🚪 Đã tự động tắt Chrome {cfg['label']} (Cổng {port})"
        + (f": {reason_clean}" if reason_clean else " vì chưa đăng nhập hoặc không còn sử dụng."),
        category="CHROME",
    )
    return res


def _inspect_account_login_state(acc_id: str, force_verify: bool = False) -> Dict[str, Any]:
    """
    Kiểm tra trạng thái đăng nhập, email và danh sách tab của 1 tài khoản ChatGPT Web.
    Không tin mù quáng vào URL `/c/...` cũ hoặc cache disk nếu Chrome thực tế đang out.
    """
    cfg = ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    profile_dir = cfg["profile_dir"]
    tabs = _cdp_get_tabs(port, timeout=1.2)
    with _STATE_LOCK:
        active_map = dict(_ACTIVE_JOBS_BY_ACC.get(acc_id, {}))
        pending_set = set(_PENDING_PROJECTS_BY_ACC.get(acc_id, set()))
        is_hidden = bool(_CHROME_HIDDEN_STATE.get(acc_id, False))
    shared_map = get_shared_active_tabs_for_port(port)
    running_threads_cnt = len(active_map) + len(shared_map)
    all_active_projects = list(dict.fromkeys(list(active_map.values()) + list(shared_map.values()) + list(pending_set)))

    saved_disk_info = scp.read_profile_saved_login_state(profile_dir)

    if tabs is None:
        _LAST_VERIFIED_LOGIN_BY_PORT.pop(port, None)
        return {
            "acc_id": acc_id,
            "label": cfg["label"],
            "port": port,
            "browser_open": False,
            "browser_running": False,
            "logged_in": False,
            "definitive": True,
            "email": "Chưa mở Chrome",
            "user_email": "",
            "user_id": "",
            "identity_key": "",
            "identity_changed": False,
            "open_tabs_count": 0,
            "chatgpt_tabs": 0,
            "gemini_tabs": 0,
            "running_threads": running_threads_cnt,
            "active_threads": len(all_active_projects),
            "max_threads": MAX_THREADS_PER_ACCOUNT,
            "active_projects": all_active_projects,
            "hidden": is_hidden,
        }

    chatgpt_tabs = [t for t in tabs if "chatgpt.com" in (t.get("url") or "") or "openai.com" in (t.get("url") or "")]
    gemini_tabs = [t for t in tabs if "gemini.google.com" in (t.get("url") or "")]
    if not chatgpt_tabs and not gemini_tabs and tabs:
        first_ws = tabs[0].get("webSocketDebuggerUrl")
        now_nav = time.time()
        if (
            first_ws
            and (tabs[0].get("url") or "").startswith("about:blank")
            and (now_nav - _LAST_BLANK_NAV_TS_BY_PORT.get(port, 0.0)) > 25.0
        ):
            _LAST_BLANK_NAV_TS_BY_PORT[port] = now_nav
            _cdp_navigate(first_ws, CHATGPT_GUARD_URL, timeout=2.5)
            time.sleep(0.6)
            tabs = _cdp_get_tabs(port, timeout=1.2) or tabs
            chatgpt_tabs = [t for t in tabs if "chatgpt.com" in (t.get("url") or "") or "openai.com" in (t.get("url") or "")]

    for ct in chatgpt_tabs:
        ct_ws = ct.get("webSocketDebuggerUrl")
        ct_url = ct.get("url") or ""
        if ct_ws and "studio_login_guard" not in ct_url:
            _install_chatgpt_tab_protection_js(ct_ws)

    logged_in = False
    definitive = False
    email_or_user = "Chưa đăng nhập"
    real_user_id = ""
    real_identity_key = ""
    identity_changed_now = False

    any_login_tab = any(_is_login_page_url(t.get("url") or "") for t in chatgpt_tabs)
    working_tabs = [t for t in chatgpt_tabs if not _is_login_page_url(t.get("url") or "")]
    if chatgpt_tabs and any_login_tab and not working_tabs:
        _LAST_VERIFIED_LOGIN_BY_PORT.pop(port, None)
        definitive = True
        email_or_user = "Đang ở trang đăng nhập — cần đăng nhập lại"
        if not scp.is_manual_login_grace_active(acc_id):
            scp.write_profile_saved_login_state(profile_dir, logged_in=False, reason=email_or_user)
    elif chatgpt_tabs:
        cached_login = _LAST_VERIFIED_LOGIN_BY_PORT.get(port)
        if (
            not force_verify
            and not any_login_tab
            and cached_login
            and cached_login.get("logged_in")
            and (all_active_projects or (time.time() - float(cached_login.get("ts") or 0)) < 20.0)
        ):
            email_val = cached_login.get("user_email") or cached_login.get("email") or "Đã đăng nhập ChatGPT"
            in_cd, rem_cd_sec, cd_reason = is_account_in_cooldown(acc_id)
            return {
                "acc_id": acc_id,
                "label": cfg["label"],
                "port": port,
                "browser_open": True,
                "browser_running": True,
                "logged_in": True,
                "definitive": True,
                "email": email_val,
                "user_email": email_val,
                "user_id": str(cached_login.get("user_id") or ""),
                "identity_key": str(cached_login.get("identity_key") or ""),
                "identity_changed": bool(cached_login.get("identity_changed")),
                "open_tabs_count": len(chatgpt_tabs) + len(gemini_tabs),
                "chatgpt_tabs": len(chatgpt_tabs),
                "gemini_tabs": len(gemini_tabs),
                "total_tabs_count": len(tabs),
                "running_threads": running_threads_cnt,
                "active_threads": len(all_active_projects),
                "max_threads": MAX_THREADS_PER_ACCOUNT,
                "active_projects": all_active_projects,
                "hidden": is_hidden,
                "in_cooldown": in_cd,
                "cooldown_remaining_sec": rem_cd_sec,
                "cooldown_reason": cd_reason,
            }

        target_tab = working_tabs[0]
        ws_url = target_tab.get("webSocketDebuggerUrl")
        _install_chatgpt_tab_protection_js(ws_url)
        info = _cdp_eval_js(ws_url, scp.CHATGPT_LIVE_AUTH_JS, await_promise=True, timeout=4.0)
        if isinstance(info, dict):
            logged_in = bool(info.get("logged_in"))
            definitive = bool(info.get("definitive", False))
            ext_id = scp.extract_status_identity(info)
            real_email = ext_id["user_email"]
            real_user_id = ext_id["user_id"]
            real_identity_key = ext_id["identity_key"]
            email_or_user = str(
                real_email
                or info.get("user")
                or (saved_disk_info.get("user_email") if logged_in else "")
                or ("Đã đăng nhập" if logged_in else "Chưa đăng nhập")
            )
            if logged_in:
                prev_src = cached_login if (cached_login and (cached_login.get("user_email") or cached_login.get("identity_key"))) else saved_disk_info
                prev_em = str((prev_src or {}).get("user_email") or (prev_src or {}).get("last_user_email") or "").strip()
                prev_uid = str((prev_src or {}).get("user_id") or "").strip()
                prev_ident = str((prev_src or {}).get("identity_key") or (prev_src or {}).get("last_identity_key") or "").strip()
                same_id, diff_id = scp.identities_match(
                    prev_em, prev_uid, prev_ident,
                    real_email, real_user_id, real_identity_key,
                )
                if not same_id:
                    identity_changed_now = True
                    clear_account_cooldown(acc_id)
                    with _STATE_LOCK:
                        if acc_id in _PENDING_PROJECTS_BY_ACC:
                            _PENDING_PROJECTS_BY_ACC[acc_id].clear()
                    log_warn(
                        f"🔄 [{cfg['label']}] Phát hiện đã ĐỔI SANG EMAIL CHATGPT MỚI ({diff_id}) -> "
                        "Đã tự động xóa cooldown cũ & tách biệt toàn bộ Project của Email cũ!",
                        category="CHROME",
                    )

                new_cache = {
                    "logged_in": True,
                    "user_email": real_email or email_or_user,
                    "user_id": real_user_id,
                    "account_id": str(info.get("account_id") or ""),
                    "identity_key": real_identity_key,
                    "identity_changed": identity_changed_now,
                    "plan_type": info.get("plan") or (saved_disk_info.get("plan_type") if not identity_changed_now else "") or "",
                    "ts": time.time(),
                }
                _LAST_VERIFIED_LOGIN_BY_PORT[port] = new_cache
                scp.clear_manual_login_grace(acc_id)
                scp.write_profile_saved_login_state(
                    profile_dir,
                    logged_in=True,
                    user_email=str(new_cache["user_email"]),
                    user_id=real_user_id,
                    account_id=str(new_cache["account_id"]),
                    identity_key=real_identity_key,
                    plan_type=str(new_cache["plan_type"]),
                )
            elif definitive:
                _LAST_VERIFIED_LOGIN_BY_PORT.pop(port, None)
                if not scp.is_manual_login_grace_active(acc_id):
                    scp.write_profile_saved_login_state(profile_dir, logged_in=False, reason=email_or_user)
        elif not force_verify and cached_login and cached_login.get("logged_in") and not any_login_tab:
            logged_in = True
            email_or_user = (cached_login or {}).get("user_email") or "Đã đăng nhập ChatGPT"
            real_user_id = str((cached_login or {}).get("user_id") or "")
            real_identity_key = str((cached_login or {}).get("identity_key") or "")
    elif gemini_tabs:
        gem_ws = gemini_tabs[0].get("webSocketDebuggerUrl")
        gem_info = _cdp_eval_js(
            gem_ws,
            r"""
            (() => {
                const signedOutEl = document.querySelector('[data-test-id="signed-out-disclaimer"], a[href*="ServiceLogin"]');
                const avatarEl = document.querySelector('a[aria-label*="Google Account" i], a[aria-label*="Tài khoản Google" i], a[aria-label*="@"]');
                const hint = avatarEl ? (avatarEl.getAttribute('aria-label') || '') : '';
                const m = hint.match(/([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})/);
                const modeBtn = document.querySelector('[data-test-id="bard-mode-menu-button"], bard-mode-switcher button');
                const modeTxt = modeBtn ? (modeBtn.innerText || '').trim() : '';
                return {
                    logged_in: !signedOutEl && Boolean(avatarEl || modeBtn),
                    email: m ? m[1] : (modeTxt ? ('Gemini Pro (' + modeTxt + ')') : 'Đã đăng nhập Gemini')
                };
            })()
            """,
            await_promise=False,
            timeout=2.5,
        )
        if isinstance(gem_info, dict) and gem_info.get("logged_in"):
            logged_in = True
            definitive = True
            email_or_user = str(gem_info.get("email") or "Đã đăng nhập Gemini Pro")
        else:
            email_or_user = "Đang mở Gemini Web"
    else:
        email_or_user = "Chưa mở tab ChatGPT/Gemini"

    in_cd, rem_cd_sec, cd_reason = is_account_in_cooldown(acc_id)
    return {
        "acc_id": acc_id,
        "label": cfg["label"],
        "port": port,
        "browser_open": True,
        "browser_running": True,
        "logged_in": logged_in,
        "definitive": definitive,
        "email": email_or_user,
        "user_email": email_or_user if logged_in else "",
        "user_id": real_user_id if logged_in else "",
        "identity_key": (real_identity_key or scp.build_account_identity_key(email_or_user, real_user_id)) if logged_in else "",
        "identity_changed": identity_changed_now,
        "open_tabs_count": len(chatgpt_tabs) + len(gemini_tabs),
        "chatgpt_tabs": len(chatgpt_tabs),
        "gemini_tabs": len(gemini_tabs),
        "total_tabs_count": len(tabs),
        "running_threads": running_threads_cnt,
        "active_threads": len(all_active_projects),
        "max_threads": MAX_THREADS_PER_ACCOUNT,
        "active_projects": all_active_projects,
        "hidden": is_hidden,
        "in_cooldown": in_cd,
        "cooldown_remaining_sec": rem_cd_sec,
        "cooldown_reason": cd_reason,
    }


def verify_account_logged_in(
    acc_id: str,
    wait_sec: float = 8.0,
    close_if_logged_out: bool = True,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Chờ trang ChatGPT tải xong & xác thực trực tiếp xem tài khoản còn đăng nhập thật không.
    Nếu phát hiện đã đăng xuất / chưa đăng nhập (không nằm trong cửa sổ đăng nhập thủ công)
    -> tự động tắt Chrome (`close_account_chrome`) để tránh mở Chrome rác trên màn hình.
    """
    deadline = time.time() + max(0.8, float(wait_sec or 0.0))
    last_st: Dict[str, Any] = _inspect_account_login_state(acc_id, force_verify=True)
    while (
        last_st.get("browser_open")
        and not last_st.get("logged_in")
        and not last_st.get("definitive")
        and time.time() < deadline
    ):
        time.sleep(0.55)
        last_st = _inspect_account_login_state(acc_id, force_verify=True)

    if last_st.get("logged_in"):
        return True, last_st

    cfg = ACCOUNTS_CONFIG.get(acc_id, {})
    prof = cfg.get("profile_dir", "")
    saved_before = scp.read_profile_saved_login_state(prof) if prof else {}
    in_grace = scp.is_manual_login_grace_active(acc_id)
    if prof and not in_grace and (last_st.get("definitive") or not saved_before.get("logged_in")):
        scp.write_profile_saved_login_state(
            prof,
            logged_in=False,
            reason=str(last_st.get("email") or "Chưa đăng nhập ChatGPT"),
        )

    if (
        close_if_logged_out
        and last_st.get("browser_open")
        and not last_st.get("gemini_tabs")
        and not last_st.get("running_threads")
        and not in_grace
        and (last_st.get("definitive") or not saved_before.get("logged_in"))
    ):
        close_account_chrome(acc_id, reason=str(last_st.get("email") or "Chưa đăng nhập ChatGPT"))
        last_st = {
            **last_st,
            "browser_open": False,
            "browser_running": False,
            "open_tabs_count": 0,
            "chatgpt_tabs": 0,
            "logged_in": False,
        }
    return False, last_st


def _profile_has_saved_chatgpt_login(profile_dir: str) -> bool:
    """Kiểm tra trên ổ cứng xem Profile này còn phiên đăng nhập hợp lệ hay đã đánh dấu đăng xuất."""
    return scp.profile_has_saved_chatgpt_login(profile_dir)


def ensure_all_saved_chatgpt_accounts_open(
    run_hidden: bool = False,
    max_accounts: Optional[int] = None,
    needed_jobs: Optional[int] = None,
    preferred_acc_id: Optional[str] = None,
    exclude_accs: Optional[set] = None,
) -> List[str]:
    """
    Mở các profile có phiên đăng nhập lưu hợp lệ, XÁC THỰC TRỰC TIẾP trên Chrome,
    và tự động TẮT ngay bất kỳ Chrome nào bị phát hiện chưa đăng nhập / đã out khỏi ChatGPT!
    - Khi truyền `max_accounts` hoặc `needed_jobs`: CHỈ mở đủ số Chrome cần dùng (cụm 3 tab/Chrome),
      tuyệt đối không bật các cửa sổ Chrome không sử dụng để tiết kiệm RAM/CPU.
    """
    _start_chatgpt_idle_browser_watcher()
    excl = {str(x).strip() for x in (exclude_accs or set()) if str(x).strip()}
    target_limit = scp.compute_needed_chrome_accounts(
        needed_jobs,
        tabs_per_account=MAX_THREADS_PER_ACCOUNT,
        preferred_acc_id=preferred_acc_id,
        max_accounts=max_accounts,
    )
    cand_order = scp.ordered_account_candidates(
        tuple(CHATGPT_ACC_IDS),
        preferred_acc_id=preferred_acc_id,
        exclude_accs=excl if target_limit is not None else None,
    )

    spawned_accs = set()
    checked_accs: List[str] = []
    logged: List[str] = []
    healthy_logged: List[str] = []

    if target_limit is None:
        for aid in cand_order:
            cfg = ACCOUNTS_CONFIG[aid]
            port = cfg["port"]
            prof = cfg["profile_dir"]
            tabs = _cdp_get_tabs(port, timeout=0.8)
            if tabs is None and _profile_has_saved_chatgpt_login(prof):
                ensure_chrome_debug_browser_open(
                    open_chatgpt_home=True,
                    force_bring_to_front=False,
                    run_hidden=run_hidden,
                    acc_id=aid,
                    fast_if_already_open=True,
                )
                spawned_accs.add(aid)
                checked_accs.append(aid)
                time.sleep(0.3)
            elif tabs is not None:
                has_cg = any("chatgpt.com" in (t.get("url") or "") for t in tabs)
                has_gem = any("gemini.google.com" in (t.get("url") or "") for t in tabs)
                if not has_cg and not has_gem and _profile_has_saved_chatgpt_login(prof):
                    ensure_chrome_debug_browser_open(
                        open_chatgpt_home=True,
                        force_bring_to_front=False,
                        run_hidden=run_hidden,
                        acc_id=aid,
                        fast_if_already_open=False,
                    )
                checked_accs.append(aid)

        for aid in checked_accs:
            wait_s = 11.0 if aid in spawned_accs else 3.0
            ok_login, _st = verify_account_logged_in(aid, wait_sec=wait_s, close_if_logged_out=True)
            if ok_login:
                logged.append(aid)
        _STATUS_CACHE["ts"] = 0.0
        return logged

    unopened_candidates: List[str] = []
    for aid in cand_order:
        cfg = ACCOUNTS_CONFIG[aid]
        port = cfg["port"]
        prof = cfg["profile_dir"]
        tabs = _cdp_get_tabs(port, timeout=0.8)
        if tabs is not None:
            has_cg = any("chatgpt.com" in (t.get("url") or "") for t in tabs)
            has_gem = any("gemini.google.com" in (t.get("url") or "") for t in tabs)
            if not has_cg and not has_gem and _profile_has_saved_chatgpt_login(prof):
                ensure_chrome_debug_browser_open(
                    open_chatgpt_home=True,
                    force_bring_to_front=False,
                    run_hidden=run_hidden,
                    acc_id=aid,
                    fast_if_already_open=False,
                )
            ok_login, _st = verify_account_logged_in(aid, wait_sec=3.0, close_if_logged_out=True)
            if ok_login:
                _touch_account_activity(aid)
                logged.append(aid)
                if not is_account_in_cooldown(aid)[0]:
                    healthy_logged.append(aid)
        elif _profile_has_saved_chatgpt_login(prof) and not is_account_in_cooldown(aid)[0]:
            unopened_candidates.append(aid)

    for aid in unopened_candidates:
        if len(healthy_logged) >= target_limit:
            break
        with _STATE_LOCK:
            _BUSY_OPENING_ACCS.add(aid)
        try:
            ensure_chrome_debug_browser_open(
                open_chatgpt_home=True,
                force_bring_to_front=False,
                run_hidden=run_hidden,
                acc_id=aid,
                fast_if_already_open=True,
            )
            time.sleep(0.3)
            ok_login, _st = verify_account_logged_in(aid, wait_sec=11.0, close_if_logged_out=True)
            if ok_login:
                _touch_account_activity(aid)
                logged.append(aid)
                if not is_account_in_cooldown(aid)[0]:
                    healthy_logged.append(aid)
        finally:
            with _STATE_LOCK:
                _BUSY_OPENING_ACCS.discard(aid)

    _STATUS_CACHE["ts"] = 0.0
    return logged


def check_all_web_accounts_status(
    force_refresh: bool = False,
    auto_close_logged_out: bool = False,
) -> Dict[str, Any]:
    """
    Kiểm tra trạng thái toàn bộ tài khoản (Acc #1 → Acc #5).
    Khi `auto_close_logged_out=True`, tự động đóng mọi Chrome rảnh đang hiện trang Login
    (trừ trường hợp người dùng vừa chủ động bấm mở đăng nhập thủ công).
    """
    now = time.time()
    if not force_refresh and not auto_close_logged_out and _STATUS_CACHE["data"] and (now - _STATUS_CACHE["ts"] < 2.5):
        return _STATUS_CACHE["data"]

    accounts = {}
    any_hidden = False
    any_open = False
    for aid in list(CHATGPT_ACC_IDS):
        st = _inspect_account_login_state(aid, force_verify=bool(force_refresh))
        if (
            auto_close_logged_out
            and st.get("browser_open")
            and not st.get("logged_in")
            and st.get("definitive")
            and not st.get("gemini_tabs")
            and not st.get("running_threads")
            and not scp.is_manual_login_grace_active(aid)
        ):
            close_account_chrome(aid, reason=str(st.get("email") or "Phiên đăng nhập ChatGPT đã thoát"))
            st = {
                **st,
                "browser_open": False,
                "browser_running": False,
                "open_tabs_count": 0,
                "chatgpt_tabs": 0,
            }
        accounts[aid] = st
        if st["browser_open"]:
            any_open = True
        if st["hidden"]:
            any_hidden = True

    result = {
        "success": True,
        "accounts": accounts,
        "any_browser_open": any_open,
        "chrome_hidden": any_hidden,
        "timestamp": int(now),
    }
    _STATUS_CACHE["ts"] = now
    _STATUS_CACHE["data"] = result
    return result


def _close_inactive_tabs_on_account(
    acc_id: str,
    keep_tab_id: Optional[str] = None,
    min_idle_sec_for_untracked: float = 0.0,
) -> int:
    """
    Đóng ngay lập tức toàn bộ các Tab không hoạt động (tab rảnh, tab lỗi, đã xong hoặc dư thừa)
    trên trình duyệt Chrome của tài khoản `acc_id`.
    - Chỉ giữ lại các Tab đang thực sự chạy dự án (`_ACTIVE_JOBS_BY_ACC` + `get_shared_active_tabs_for_port`)
      và `keep_tab_id` vừa mở. TUYỆT ĐỐI KHÔNG giữ thêm bể 3 tab rảnh mở song song tốn RAM!
    """
    if acc_id not in ACCOUNTS_CONFIG:
        return 0
    port = ACCOUNTS_CONFIG[acc_id]["port"]
    tabs = _cdp_get_tabs(port, timeout=1.5)
    if not tabs:
        return 0

    existing_ids = {t.get("id") for t in tabs if t.get("id")}
    with _STATE_LOCK:
        acc_jobs = _ACTIVE_JOBS_BY_ACC.setdefault(acc_id, {})
        for tid in list(acc_jobs.keys()):
            if tid not in existing_ids:
                acc_jobs.pop(tid, None)
        protected_ids = set(acc_jobs.keys())
        protected_ids.update(get_shared_active_tabs_for_port(port).keys())
        if keep_tab_id and keep_tab_id in existing_ids:
            protected_ids.add(keep_tab_id)

    for t in tabs:
        tid = t.get("id")
        if tid and "gemini.google.com" in (t.get("url") or ""):
            protected_ids.add(tid)

    first_seen = _UNTRACKED_TAB_FIRST_SEEN.setdefault(port, {})
    closed_count = scp.cleanup_inactive_tabs_for_port(
        port,
        tabs,
        protected_ids,
        cdp_eval_js_fn=_cdp_eval_js,
        close_tab_fn=_close_cdp_tab,
        first_seen_map=first_seen,
        min_idle_sec_for_untracked=min_idle_sec_for_untracked,
        keep_one_if_idle=(not bool(protected_ids)),
    )
    if closed_count > 0:
        _STATUS_CACHE["ts"] = 0.0
    return closed_count


def _start_chatgpt_idle_browser_watcher() -> None:
    """
    Luồng nền giám sát tài nguyên cho Chrome ChatGPT:
    1) Khi Chrome đang có tab hoạt động -> tự dọn ngay mọi tab dư thừa / tab lỗi không thuộc job nào.
    2) Khi Chrome hoàn toàn không có tab nào chạy quá 30s (trừ lúc đang đăng nhập thủ công) -> tự tắt luôn Chrome.
    """
    global _CHATGPT_IDLE_WATCHER_STARTED
    if ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")) and os.environ.get("STUDIO_ENABLE_IDLE_WATCHER_IN_TESTS") != "1":
        return
    with _CHATGPT_IDLE_WATCHER_LOCK:
        if _CHATGPT_IDLE_WATCHER_STARTED:
            return
        _CHATGPT_IDLE_WATCHER_STARTED = True

    def _watcher() -> None:
        global _CHATGPT_IDLE_WATCHER_STARTED
        while True:
            if ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")) and os.environ.get("STUDIO_ENABLE_IDLE_WATCHER_IN_TESTS") != "1":
                with _CHATGPT_IDLE_WATCHER_LOCK:
                    _CHATGPT_IDLE_WATCHER_STARTED = False
                return
            idle_limit = scp.get_idle_chrome_close_sec()
            interval = min(5.0, max(0.2, idle_limit / 4.0))
            time.sleep(interval)
            if ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")) and os.environ.get("STUDIO_ENABLE_IDLE_WATCHER_IN_TESTS") != "1":
                with _CHATGPT_IDLE_WATCHER_LOCK:
                    _CHATGPT_IDLE_WATCHER_STARTED = False
                return
            now = time.time()
            for aid in list(CHATGPT_ACC_IDS):
                try:
                    cfg = ACCOUNTS_CONFIG[aid]
                    port = cfg["port"]
                    tabs = _cdp_get_tabs(port, timeout=0.9)
                    if tabs is None:
                        _UNTRACKED_TAB_FIRST_SEEN.pop(port, None)
                        continue
                    with _STATE_LOCK:
                        active_local = dict(_ACTIVE_JOBS_BY_ACC.get(aid, {}))
                        pending_set = set(_PENDING_PROJECTS_BY_ACC.get(aid, set()))
                        is_opening_now = aid in _BUSY_OPENING_ACCS
                    shared_map = get_shared_active_tabs_for_port(port)
                    if is_opening_now:
                        _touch_account_activity(aid)
                        continue
                    has_active = bool(active_local) or bool(shared_map) or bool(pending_set)

                    if has_active:
                        _touch_account_activity(aid)
                        active_count = len(set(active_local.keys()) | set(shared_map.keys()))
                        if len(tabs) > max(1, active_count):
                            _close_inactive_tabs_on_account(aid, min_idle_sec_for_untracked=12.0)
                        continue

                    if len(tabs) > 1:
                        _close_inactive_tabs_on_account(aid, min_idle_sec_for_untracked=8.0)

                    if scp.is_manual_login_grace_active(aid):
                        _touch_account_activity(aid)
                        continue

                    last_act = float(_LAST_ACTIVITY_TS_BY_ACC.get(aid, 0.0) or 0.0)
                    if last_act <= 0.0:
                        _LAST_ACTIVITY_TS_BY_ACC[aid] = now
                        continue

                    if (now - last_act) >= idle_limit:
                        st = _inspect_account_login_state(aid, force_verify=False)
                        if (
                            st.get("browser_open")
                            and not st.get("running_threads")
                            and not st.get("gemini_tabs")
                            and not _PENDING_PROJECTS_BY_ACC.get(aid)
                            and not scp.is_manual_login_grace_active(aid)
                        ):
                            close_account_chrome(
                                aid,
                                reason=f"Tự động tắt Chrome không sử dụng sau {int(round(idle_limit))}s rảnh",
                            )
                except Exception:
                    pass

    threading.Thread(target=_watcher, daemon=True, name="chatgpt_idle_watcher_mx").start()


def sweep_completed_and_idle_tabs_across_all_accounts(close_idle_browsers: bool = True) -> Dict[str, Any]:
    """
    Đóng toàn bộ các Tab không hoạt động / tab lỗi trên các tài khoản đang chạy
    và tự tắt các cửa sổ Chrome đã đăng xuất hoặc hoàn toàn không còn sử dụng.
    """
    closed_total = 0
    closed_browsers: List[str] = []
    details: Dict[str, int] = {}

    for aid in ACCOUNTS_CONFIG.keys():
        st = _inspect_account_login_state(aid, force_verify=True)
        if not st.get("browser_open"):
            details[aid] = 0
            continue
        with _STATE_LOCK:
            has_pending = bool(_PENDING_PROJECTS_BY_ACC.get(aid))
        is_logged_out = (
            not st.get("logged_in")
            and st.get("definitive")
            and not st.get("gemini_tabs")
            and not st.get("running_threads")
            and not scp.is_manual_login_grace_active(aid)
        )
        is_idle_chrome = (
            bool(close_idle_browsers)
            and not st.get("running_threads")
            and not has_pending
            and not st.get("gemini_tabs")
            and not scp.is_manual_login_grace_active(aid)
        )
        if is_logged_out or is_idle_chrome:
            reason_txt = (
                str(st.get("email") or "Chưa đăng nhập ChatGPT")
                if is_logged_out
                else "Chrome không còn tab nào hoạt động — tự tắt để tiết kiệm tài nguyên"
            )
            close_account_chrome(aid, reason=reason_txt)
            closed_browsers.append(aid)
            details[aid] = 0
            continue
        closed_acc = _close_inactive_tabs_on_account(aid, keep_tab_id=None, min_idle_sec_for_untracked=0.0)
        details[aid] = closed_acc
        closed_total += closed_acc

    _STATUS_CACHE["ts"] = 0.0
    log_info(
        f"Đã dọn sạch {closed_total} tab không hoạt động ({details})"
        + (f" & tự tắt {len(closed_browsers)} Chrome không dùng/hết phiên: {closed_browsers}" if closed_browsers else ""),
        category="CHROME",
    )
    return {
        "success": True,
        "closed_tabs": closed_total,
        "closed_logged_out_browsers": closed_browsers,
        "closed_browsers": closed_browsers,
        "by_account": details,
        "message": f"Đã dọn sạch {closed_total} tab"
        + (f" và tắt {len(closed_browsers)} Chrome không sử dụng!" if closed_browsers else "!"),
    }


def cleanup_stale_tabs() -> Dict[str, Any]:
    """Alias tương thích endpoint `/api/chrome/sweep-tabs`."""
    return sweep_completed_and_idle_tabs_across_all_accounts()


def select_best_available_account(
    preferred_acc_id: Optional[str] = None,
    project_id: Optional[str] = None,
    exclude_accs: Optional[set] = None,
    allow_open_new_chrome: bool = True,
) -> str:
    """
    Chọn tài khoản ChatGPT đã XÁC THỰC đăng nhập thật, KHÔNG bị cooldown và đang rảnh nhất.
    - KHÔNG tự bật hàng loạt Chrome không dùng tới; chỉ mở thêm 1 Chrome khi không còn nick đang mở
      khả dụng hoặc toàn bộ nick đang mở đã đạt ngưỡng 3 tab/Chrome.
    """
    global _ROUND_ROBIN_IDX
    excl = set(exclude_accs or set())

    def _live_load(a: str) -> int:
        act_projs = set(_ACTIVE_JOBS_BY_ACC.get(a, {}).values())
        act_projs.update(get_shared_active_tabs_for_port(ACCOUNTS_CONFIG[a]["port"]).values())
        pend_projs = set(_PENDING_PROJECTS_BY_ACC.get(a, set()))
        return len(act_projs | pend_projs)

    if preferred_acc_id and preferred_acc_id in ACCOUNTS_CONFIG and preferred_acc_id not in excl:
        in_cd, _, _ = is_account_in_cooldown(preferred_acc_id)
        if not in_cd:
            pref_cfg = ACCOUNTS_CONFIG[preferred_acc_id]
            tabs_pref = _cdp_get_tabs(pref_cfg["port"], timeout=0.9)
            pref_ok = False
            if tabs_pref is not None:
                pref_ok, _ = verify_account_logged_in(preferred_acc_id, wait_sec=2.5, close_if_logged_out=True)
            elif allow_open_new_chrome and _profile_has_saved_chatgpt_login(pref_cfg["profile_dir"]):
                r_pref = ensure_chrome_debug_browser_open(
                    open_chatgpt_home=True,
                    force_bring_to_front=False,
                    run_hidden=False,
                    acc_id=preferred_acc_id,
                    fast_if_already_open=True,
                    verify_logged_in=True,
                    close_if_logged_out=True,
                )
                pref_ok = bool(r_pref.get("logged_in"))
            if pref_ok:
                _touch_account_activity(preferred_acc_id)
                if project_id:
                    with _STATE_LOCK:
                        for aid in _PENDING_PROJECTS_BY_ACC:
                            _PENDING_PROJECTS_BY_ACC[aid].discard(project_id)
                        _PENDING_PROJECTS_BY_ACC.setdefault(preferred_acc_id, set()).add(project_id)
                return preferred_acc_id
            excl.add(preferred_acc_id)

    status_all = check_all_web_accounts_status(force_refresh=True, auto_close_logged_out=True).get("accounts", {})
    logged_in_accs = [aid for aid in list(CHATGPT_ACC_IDS) if status_all.get(aid, {}).get("logged_in")]
    ready_accs = [
        aid for aid in logged_in_accs
        if aid not in excl and not is_account_in_cooldown(aid)[0]
    ]
    with _STATE_LOCK:
        min_ready_load = min((_live_load(a) for a in ready_accs), default=MAX_THREADS_PER_ACCOUNT)

    has_unopened_saved = any(
        not status_all.get(aid, {}).get("browser_open")
        and _profile_has_saved_chatgpt_login(ACCOUNTS_CONFIG[aid]["profile_dir"])
        and not is_account_in_cooldown(aid)[0]
        for aid in list(CHATGPT_ACC_IDS)
        if aid not in excl
    )
    need_extra_chrome = bool(allow_open_new_chrome and has_unopened_saved and ((not ready_accs) or (min_ready_load >= MAX_THREADS_PER_ACCOUNT)))
    if need_extra_chrome:
        opened_accs = ensure_all_saved_chatgpt_accounts_open(
            run_hidden=False,
            max_accounts=len([a for a in logged_in_accs if not is_account_in_cooldown(a)[0]]) + 1,
            exclude_accs=excl,
        )
        for oaid in opened_accs:
            if oaid not in logged_in_accs:
                logged_in_accs.append(oaid)

    ready_accs = [
        aid for aid in logged_in_accs
        if aid not in excl and not is_account_in_cooldown(aid)[0]
    ]
    if not ready_accs:
        ready_accs = [aid for aid in logged_in_accs if aid not in excl]
    if not ready_accs and logged_in_accs:
        cand_pool = [aid for aid in logged_in_accs if aid not in excl] or list(logged_in_accs)
        cand_pool.sort(key=lambda a: is_account_in_cooldown(a)[1])
        ready_accs = [cand_pool[0]]

    if ready_accs:
        _start_chatgpt_idle_browser_watcher()
        with _STATE_LOCK:
            if project_id:
                for aid in _PENDING_PROJECTS_BY_ACC:
                    _PENDING_PROJECTS_BY_ACC[aid].discard(project_id)

            loads = {a: _live_load(a) for a in ready_accs}
            min_load = min(loads.values())
            least_loaded = [a for a in ready_accs if loads[a] == min_load]
            chosen = least_loaded[_ROUND_ROBIN_IDX % len(least_loaded)]
            _ROUND_ROBIN_IDX += 1
            if project_id:
                _PENDING_PROJECTS_BY_ACC.setdefault(chosen, set()).add(project_id)
            _touch_account_activity(chosen)
            return chosen

    raise AccountRateLimitError(
        preferred_acc_id or "acc_1",
        "Không có tài khoản ChatGPT nào đang đăng nhập (các nick chưa đăng nhập đã bị tự động đóng Chrome). "
        "Vui lòng bấm GPT #1..#5 trên thanh trên cùng để đăng nhập lại!",
        real_limit=False,
    )


class ChatGPTWebSession:
    """
    Phiên làm việc trực tiếp trên 1 Tab ChatGPT Web thông qua Chrome DevTools Protocol (CDP).
    Hỗ trợ hội thoại nhiều bước liên tiếp (STEP 2 -> STEP 3 -> STEP 4 A/B/C -> STEP 5 -> STEP 6)
    trong cùng 1 đoạn chat để giữ trọn vẹn ngữ cảnh, kèm cơ chế tự động đổi sang Nick khác khi bị Limit/Lỗi.
    """

    # Cho biết send_prompt_and_wait() hỗ trợ nhận diện dấu kết thúc (done_re)
    SUPPORTS_DONE_RE = True

    def __init__(
        self,
        project_id: str,
        acc_id: Optional[str] = None,
        exclude_accs: Optional[set] = None,
        cg_project_url: Optional[str] = None,
        expected_owner_email: Optional[str] = None,
        expected_owner_identity: Optional[str] = None,
    ):
        self.project_id = project_id
        self.excluded_accs: set = set(exclude_accs or set())
        req_acc = str(acc_id or "").strip()
        self.acc_id = select_best_available_account(acc_id, project_id=project_id, exclude_accs=self.excluded_accs)
        self.cfg = ACCOUNTS_CONFIG[self.acc_id]
        self.port = self.cfg["port"]
        self.tab_id: Optional[str] = None
        self.ws_url: Optional[str] = None
        self.resumed_existing_chat: bool = False
        self.logged_out_detected: bool = False
        self.project_inaccessible_detected: bool = False
        self.project_inaccessible_reason: str = ""
        self.project_invalidated_from_account: str = ""
        self.old_dead_project_url: str = ""
        self.expected_owner_email: str = str(expected_owner_email or "").strip().lower()
        self.expected_owner_identity: str = str(expected_owner_identity or "").strip().lower()
        self.on_project_account_switched: Optional[Callable[[str, str, str], Optional[str]]] = None

        raw_purl = str(cg_project_url or "").strip() or None
        if raw_purl and req_acc and self.acc_id != req_acc:
            log_info(
                f"[{project_id}] ⚠️ Nick {req_acc} không khả dụng (chuyển sang {self.acc_id}) -> GỠ bỏ link Project cũ {raw_purl}, cấm dùng chéo Nick!",
                category="CHROME",
                project_id=project_id,
            )
            self.project_invalidated_from_account = req_acc
            self.old_dead_project_url = raw_purl
            self.cg_project_url = None
            self.cg_project_owner_acc = None
        else:
            self.cg_project_url = raw_purl
            self.cg_project_owner_acc = self.acc_id if raw_purl else None

    def set_project_url(
        self,
        cg_project_url: Optional[str],
        owner_acc: Optional[str] = None,
        owner_email: Optional[str] = None,
        owner_identity: Optional[str] = None,
    ) -> None:
        raw_purl = str(cg_project_url or "").strip() or None
        eff_owner = str(owner_acc or "").strip()
        if raw_purl and eff_owner and eff_owner != self.acc_id:
            self.old_dead_project_url = raw_purl
            self.project_invalidated_from_account = eff_owner
            self.cg_project_url = None
            self.cg_project_owner_acc = None
            return
        self.cg_project_url = raw_purl
        self.cg_project_owner_acc = self.acc_id if raw_purl else None
        if owner_email is not None:
            self.expected_owner_email = str(owner_email or "").strip().lower()
        if owner_identity is not None:
            self.expected_owner_identity = str(owner_identity or "").strip().lower()
        self.project_inaccessible_detected = False
        self.project_inaccessible_reason = ""

    def _get_target_home_url(self) -> str:
        return _project_guard_url(self.cg_project_url) if self.cg_project_url else CHATGPT_GUARD_URL

    def _get_cg_project_id_token(self) -> str:
        if not self.cg_project_url:
            return ""
        m = re.search(r"/g/(g-p-[A-Za-z0-9_-]+|[A-Za-z0-9_-]+)", self.cg_project_url)
        return m.group(1) if m else ""

    def check_project_url_accessible(
        self,
        project_url: Optional[str] = None,
        navigate_first: bool = True,
    ) -> Dict[str, Any]:
        """Kiểm tra Project URL có còn truy cập được trên tài khoản hiện tại hay đã hết hạn / 404."""
        target = str(project_url or self.cg_project_url or "").strip()
        if not self.ws_url and not self.open_session_tab(force_new_chat=True, lock_thinking_medium=False):
            return {"accessible": False, "auth_expired": True, "not_found": False, "reason": "NO_TAB"}
        return stps.cdp_check_project_url_accessible(
            self.ws_url,
            target,
            eval_js_fn=_cdp_eval_js,
            navigate_fn=_cdp_navigate,
            guard_url_fn=_project_guard_url,
            navigate_first=navigate_first,
        )

    def attach_local_file_cdp(
        self,
        file_path: str,
        prefer_dialog_only: bool = False,
        timeout_sec: float = 25.0,
    ) -> Dict[str, Any]:
        """Đính kèm file từ ổ cứng local qua CDP `DOM.setFileInputFiles`."""
        if not self.ws_url:
            return {"ok": False, "error": "NO_WS_URL"}
        with _STATE_LOCK:
            ws_lock = _WS_LOCKS.setdefault(self.ws_url, threading.Lock())
        return stps.cdp_attach_local_file(
            self.ws_url,
            file_path,
            ws_connect_fn=ws_connect,
            send_cmd_fn=_cdp_send_cmd,
            eval_js_fn=_cdp_eval_js,
            ws_lock=ws_lock,
            real_click_fn=_cdp_real_click_target,
            prefer_dialog_only=prefer_dialog_only,
            timeout_sec=timeout_sec,
        )

    def attach_file_to_project_sources(
        self,
        file_path: str,
        project_url: Optional[str] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Tải file bảng tiêu đề lên phần Project Files / Sources của Project ChatGPT hiện tại."""
        target = str(project_url or self.cg_project_url or "").strip()
        if target:
            self.set_project_url(target)
        if not self.ws_url and not self.open_session_tab(force_new_chat=True, lock_thinking_medium=False):
            return {"ok": False, "auth_expired": True, "not_found": False, "error": "NO_TAB"}
        with _STATE_LOCK:
            ws_lock = _WS_LOCKS.setdefault(self.ws_url, threading.Lock())
        return stps.cdp_attach_file_to_project_sources(
            self.ws_url,
            file_path,
            target,
            ws_connect_fn=ws_connect,
            send_cmd_fn=_cdp_send_cmd,
            eval_js_fn=_cdp_eval_js,
            navigate_fn=_cdp_navigate,
            guard_url_fn=_project_guard_url,
            real_click_fn=_cdp_real_click_target,
            ws_lock=ws_lock,
            should_stop_cb=should_stop_cb,
        )

    def switch_to_another_account(self, extra_exclude: Optional[set] = None) -> bool:
        """
        Đóng tab hiện tại trên tài khoản vừa bị Limit/Out và chuyển phiên sang nick khác.
        KHÓA CỨNG: Xóa ngay `cg_project_url` của nick cũ để KHÔNG BAO GIỜ mở link Project riêng của nick cũ trên nick mới!
        """
        old_acc = self.acc_id
        old_url = self.cg_project_url
        try:
            self.close_session_tab(keep_open=False)
        except Exception:
            pass
        self.excluded_accs.add(old_acc)
        if extra_exclude:
            self.excluded_accs.update(extra_exclude)
        new_acc = select_best_available_account(
            preferred_acc_id=None,
            project_id=self.project_id,
            exclude_accs=self.excluded_accs,
        )
        self.acc_id = new_acc
        self.cfg = ACCOUNTS_CONFIG[self.acc_id]
        self.port = self.cfg["port"]
        self.tab_id = None
        self.ws_url = None
        self.resumed_existing_chat = False
        if old_url and new_acc != old_acc:
            self.old_dead_project_url = old_url
            self.project_invalidated_from_account = old_acc
            self.cg_project_url = None
            self.cg_project_owner_acc = None
            log_info(
                f"[{self.project_id}] 🔒 Đã GỠ link Project cũ của {old_acc} ({old_url}) khi chuyển sang {self.cfg['label']}!",
                category="CHROME",
                project_id=self.project_id,
            )
            if callable(self.on_project_account_switched):
                try:
                    new_purl = self.on_project_account_switched(old_acc, new_acc, old_url)
                    if new_purl:
                        self.set_project_url(new_purl)
                except Exception:
                    pass
        log_info(
            f"[{self.project_id}] 🔀 Đã chuyển phiên từ {ACCOUNTS_CONFIG.get(old_acc, {}).get('label', old_acc)} "
            f"sang {self.cfg['label']} (Cổng {self.port})!",
            category="CHROME",
            project_id=self.project_id,
        )
        return self.open_session_tab(force_new_chat=True)

    def open_session_tab(
        self,
        force_new_chat: bool = True,
        lock_thinking_medium: bool = True,
        thinking_effort: str = "medium",
    ) -> bool:
        """
        Cấp phát 1 Tab độc lập 100% cho `self.project_id` trên trình duyệt của `self.acc_id`.
        Tự động kiểm tra tình trạng đăng nhập; nếu phát hiện Chrome bị đăng xuất khỏi ChatGPT
        thì tự động tắt Chrome ngay, và nếu `cg_project_url` thuộc nick khác / báo 404 thì chặn ngay lập tức.
        """
        self.logged_out_detected = False
        self.project_inaccessible_detected = False
        self.project_inaccessible_reason = ""
        if self.cg_project_url and self.cg_project_owner_acc and self.cg_project_owner_acc != self.acc_id:
            self.old_dead_project_url = self.cg_project_url
            self.project_invalidated_from_account = self.cg_project_owner_acc
            self.cg_project_url = None
            self.cg_project_owner_acc = None
            self.project_inaccessible_detected = True
            self.project_inaccessible_reason = "PROJECT_CROSS_ACCOUNT_BLOCKED"
            return False
        with _STATE_LOCK:
            is_hidden = _CHROME_HIDDEN_STATE.get(self.acc_id, False)

        res_open = ensure_chrome_debug_browser_open(
            open_chatgpt_home=True,
            force_bring_to_front=False,
            run_hidden=is_hidden,
            acc_id=self.acc_id,
            fast_if_already_open=True,
            verify_logged_in=True,
            close_if_logged_out=True,
        )
        if res_open.get("logged_out_closed") or not res_open.get("browser_open"):
            self.logged_out_detected = True
            self.tab_id = None
            self.ws_url = None
            return False

        if self.cg_project_url and (self.expected_owner_email or self.expected_owner_identity):
            live_ident = scp.extract_status_identity(res_open)
            if not (live_ident["user_email"] or live_ident["identity_key"]):
                live_ident = scp.get_account_saved_identity(self.acc_id, ACCOUNTS_CONFIG)
            same_owner, diff_owner = scp.identities_match(
                self.expected_owner_email, "", self.expected_owner_identity,
                live_ident["user_email"], live_ident["user_id"], live_ident["identity_key"],
            )
            if not same_owner:
                log_warn(
                    f"[{self.project_id}] 🔒 Chặn mở Project cũ của Email khác ({diff_owner}) trên {self.cfg['label']}!",
                    category="CHROME",
                )
                self.old_dead_project_url = self.cg_project_url
                self.project_invalidated_from_account = self.acc_id
                self.cg_project_url = None
                self.cg_project_owner_acc = None
                self.project_inaccessible_detected = True
                self.project_inaccessible_reason = f"ACCOUNT_IDENTITY_CHANGED:{diff_owner}"
                return False

        acc_lock = _ACC_TAB_LOCKS.setdefault(self.acc_id, threading.RLock())
        with acc_lock:
            tabs = _cdp_get_tabs(self.port, timeout=3.0) or []
            existing_tab_ids = {t.get("id") for t in tabs if t.get("id")}

            with _STATE_LOCK:
                acc_jobs = _ACTIVE_JOBS_BY_ACC.setdefault(self.acc_id, {})
                # CHỈ dọn các tab_id mồ côi khi lấy được danh sách tab hợp lệ (existing_tab_ids không rỗng),
                # TUYỆT ĐỐI KHÔNG xóa acc_jobs nếu _cdp_get_tabs tạm thời timeout khi Chrome đang tải nặng!
                if existing_tab_ids:
                    for tid_old in list(acc_jobs.keys()):
                        if tid_old not in existing_tab_ids:
                            acc_jobs.pop(tid_old, None)
                # Nếu project_id này đã có tab đăng ký trước đó thì giải phóng để cấp mới
                for tid_old, pid_old in list(acc_jobs.items()):
                    if pid_old == self.project_id and tid_old != self.tab_id:
                        acc_jobs.pop(tid_old, None)
                busy_tabs = set(acc_jobs.keys()) | set(get_shared_active_tabs_for_port(self.port).keys())

            # 0. Nếu không ép mở chat mới và đã có tab hội thoại (/c/...) chứa đúng mã dự án -> nối tiếp
            if not force_new_chat and self.project_id:
                for t in tabs:
                    tid = t.get("id")
                    turl = (t.get("url") or "").strip()
                    ws = t.get("webSocketDebuggerUrl")
                    if tid and tid not in busy_tabs and ws and "/c/" in turl:
                        has_proj = _cdp_eval_js(
                            ws,
                            f"Boolean(document.body && (document.body.innerText || '').includes({json.dumps(self.project_id)}))",
                            await_promise=False,
                            timeout=2.0,
                        )
                        if has_proj:
                            self.tab_id = tid
                            self.ws_url = ws
                            self.resumed_existing_chat = True
                            break

            # 1. Tái sử dụng tab rảnh trong Bể 3 Tab (Pool) của tài khoản nếu chưa bị bất kỳ luồng nào giữ
            target_home_url = self._get_target_home_url()
            pid_tok = self._get_cg_project_id_token()
            if not self.ws_url:
                for t in tabs:
                    tid = t.get("id")
                    turl = (t.get("url") or "").strip()
                    turl_base = turl.split("#")[0].split("?")[0].strip().rstrip("/")
                    ws = t.get("webSocketDebuggerUrl")
                    if tid and ws and tid not in busy_tabs:
                        if self.cg_project_url:
                            # Chế độ Project-only: nếu tab đang nằm sẵn ở đúng Project home (chưa vào /c/) thì dùng luôn;
                            # ngược lại điều hướng thẳng về đúng URL Project đó!
                            if pid_tok and pid_tok in turl_base and "/c/" not in turl_base:
                                _install_chatgpt_tab_protection_js(ws)
                                self.tab_id = tid
                                self.ws_url = ws
                                break
                            elif turl_base.startswith("https://chatgpt.com") or turl_base.startswith("https://chat.openai.com") or turl.startswith("about:blank"):
                                _cdp_navigate(ws, target_home_url, timeout=2.5)
                                self.tab_id = tid
                                self.ws_url = ws
                                break
                        else:
                            if turl_base in ("https://chatgpt.com", "https://chat.openai.com"):
                                _install_chatgpt_tab_protection_js(ws)
                                self.tab_id = tid
                                self.ws_url = ws
                                break
                            elif turl.startswith("about:blank") or ("/c/" in turl and force_new_chat):
                                _cdp_navigate(ws, target_home_url, timeout=2.5)
                                self.tab_id = tid
                                self.ws_url = ws
                                break

            # 2. Mở 1 Tab ChatGPT mới tinh riêng biệt cho luồng này (Đảm bảo 3 luồng = 3 Tab độc lập!)
            if not self.ws_url:
                for _attempt in range(3):
                    try:
                        # Ưu tiên Target.createTarget qua CDP WebSocket để giữ nguyên hash #studio_login_guard
                        ws_seed = next((t.get("webSocketDebuggerUrl") for t in (tabs or []) if t.get("webSocketDebuggerUrl")), None)
                        if ws_seed:
                            try:
                                with ws_connect(ws_seed, open_timeout=2.5, close_timeout=1.5) as cws:
                                    cws.send(json.dumps({"id": 7711, "method": "Target.createTarget", "params": {"url": target_home_url}}))
                                    cr = json.loads(cws.recv(timeout=3.0))
                                new_tid = (cr.get("result") or {}).get("targetId") if isinstance(cr, dict) else None
                                if new_tid and new_tid not in busy_tabs:
                                    time.sleep(0.25)
                                    tabs_new = _cdp_get_tabs(self.port, timeout=2.0) or []
                                    hit = next((t for t in tabs_new if t.get("id") == new_tid and t.get("webSocketDebuggerUrl")), None)
                                    if hit:
                                        self.tab_id = new_tid
                                        self.ws_url = hit["webSocketDebuggerUrl"]
                                        _install_chatgpt_tab_protection_js(self.ws_url)
                                        break
                            except Exception:
                                pass
                        resp = requests.put(
                            f"http://127.0.0.1:{self.port}/json/new?{target_home_url}",
                            timeout=5,
                        )
                        if resp.status_code != 200:
                            resp = requests.get(
                                f"http://127.0.0.1:{self.port}/json/new?{target_home_url}",
                                timeout=5,
                            )
                        if resp.status_code == 200:
                            tab_info = resp.json()
                            new_tid = tab_info.get("id")
                            new_ws = tab_info.get("webSocketDebuggerUrl")
                            new_url = (tab_info.get("url") or "").strip()
                            if new_tid and new_ws and new_tid not in busy_tabs:
                                _install_chatgpt_tab_protection_js(new_ws)
                                if not new_url or new_url.startswith("about:blank") or (pid_tok and pid_tok not in new_url):
                                    _cdp_navigate(new_ws, target_home_url, timeout=2.5)
                                self.tab_id = new_tid
                                self.ws_url = new_ws
                                break
                    except Exception:
                        time.sleep(0.3)

            # 3. Đăng ký NGAY LẬP TỨC tab_id của luồng này vào _ACTIVE_JOBS_BY_ACC bên trong khóa acc_lock!
            if self.tab_id:
                _install_chatgpt_tab_protection_js(self.ws_url)
                with _STATE_LOCK:
                    _PENDING_PROJECTS_BY_ACC.setdefault(self.acc_id, set()).discard(self.project_id)
                    _ACTIVE_JOBS_BY_ACC.setdefault(self.acc_id, {})[self.tab_id] = self.project_id
                    active_now = dict(_ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}))
                log_info(
                    f"[{self.project_id}] Đã mở & khóa Tab độc lập ({self.tab_id[:8]}) trên {self.cfg['label']} "
                    f"(Tổng {len(active_now)} luồng đang chạy song song trên {self.cfg['label']}: {list(active_now.values())})",
                    category="CHROME",
                    project_id=self.project_id,
                )

        if not self.ws_url or not self.tab_id:
            return False

        def _cleanup_failed_tab(reason_tag: str = "") -> None:
            _touch_account_activity(self.acc_id)
            tid_fail = self.tab_id
            ws_fail = self.ws_url
            with _STATE_LOCK:
                if tid_fail:
                    _ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}).pop(tid_fail, None)
                _PENDING_PROJECTS_BY_ACC.get(self.acc_id, set()).discard(self.project_id)
            if tid_fail:
                try:
                    tabs_now = _cdp_get_tabs(self.port, timeout=1.2) or []
                    other_now = [t for t in tabs_now if t.get("id") and t.get("id") != tid_fail]
                    if other_now:
                        if ws_fail:
                            try:
                                _cdp_eval_js(ws_fail, "window.onbeforeunload = null; true;", await_promise=False, timeout=0.6)
                            except Exception:
                                pass
                        _close_cdp_tab(self.port, tid_fail)
                    elif ws_fail:
                        _cdp_navigate(ws_fail, "about:blank", timeout=1.5)
                except Exception:
                    pass
            self.tab_id = None
            self.ws_url = None
            self.resumed_existing_chat = False

        # Đợi ô nhập ChatGPT (ProseMirror / #prompt-textarea / #mobile-composer-prompt) xuất hiện trên Tab của luồng này
        composer_sel = COMPOSER_SELECTOR
        pid_tok_js = json.dumps(pid_tok)
        target_home_url = self._get_target_home_url()
        last_seen_st: Dict[str, Any] = {}
        try:
            for tick in range(50):
                _install_chatgpt_tab_protection_js(self.ws_url)
                st = _cdp_eval_js(
                    self.ws_url,
                    f"""
                    (() => {{
                        const href = window.location.href || '';
                        const lowHref = href.toLowerCase().split('?')[0].split('#')[0];
                        const path = window.location.pathname || '/';
                        if (
                            lowHref.includes('/auth/login') ||
                            lowHref.includes('/u/login') ||
                            lowHref.includes('auth.openai.com') ||
                            lowHref.includes('auth0.openai.com') ||
                            document.querySelector('[data-testid="login-button"], [data-testid="mobile-login-button"], a[href*="/auth/login"]')
                        ) {{
                            return {{ blank: false, wrong_proj: false, ready: false, login_req: true }};
                        }}
                        if (href.startsWith('about:blank') || (!href.includes('chatgpt.com') && !href.includes('openai.com'))) {{
                            return {{ blank: true, wrong_proj: false, ready: false, login_req: false }};
                        }}
                        const expProj = {pid_tok_js};
                        const wrongProj = Boolean(expProj && (!path.includes(expProj) || ({"true" if force_new_chat else "false"} && path.includes('/c/'))));
                        const boxes = Array.from(document.querySelectorAll('{composer_sel}'));
                        const visBox = boxes.find(c => {{
                            const r = c.getBoundingClientRect();
                            return r.width > 40 && r.height > 10 && !c.closest('[hidden],[inert],[aria-hidden="true"]');
                        }});
                        const fm = visBox ? visBox.closest('form') : null;
                        const addBtn = fm ? fm.querySelector('button[aria-label="Add files and more"]') : null;
                        const boxHydrated = Boolean(visBox && (!addBtn || !addBtn.disabled));
                        const bodyHead = String((document.body && document.body.innerText) || '').slice(0, 1000);
                        return {{
                            blank: false,
                            wrong_proj: wrongProj,
                            ready: Boolean(!wrongProj && boxHydrated),
                            login_req: false,
                            path: path,
                            doc_ready: document.readyState === 'complete',
                            box_hydrated: boxHydrated,
                            body_head: bodyHead
                        }};
                    }})()
                    """,
                    await_promise=False,
                    timeout=3.0,
                )
                if isinstance(st, dict):
                    last_seen_st = st
                    if st.get("login_req"):
                        self.logged_out_detected = True
                        scp.write_profile_saved_login_state(
                            self.cfg["profile_dir"],
                            logged_in=False,
                            reason="Phiên ChatGPT đã bị đăng xuất khi mở Tab",
                        )
                        with _STATE_LOCK:
                            _ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}).pop(self.tab_id, None)
                            _PENDING_PROJECTS_BY_ACC.get(self.acc_id, set()).discard(self.project_id)
                            remaining_jobs = dict(_ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}))
                        if remaining_jobs:
                            _cleanup_failed_tab("login_req")
                        else:
                            self.tab_id = None
                            self.ws_url = None
                            if not scp.is_manual_login_grace_active(self.acc_id):
                                close_account_chrome(self.acc_id, reason="Mở Tab gặp trang Login ChatGPT")
                        return False
                    if pid_tok:
                        b_head = str(st.get("body_head") or "")
                        matched_err, err_code = stps.is_account_or_project_expiry_error(b_head)
                        redirected_home = bool(
                            st.get("doc_ready")
                            and st.get("box_hydrated")
                            and pid_tok not in str(st.get("path") or "")
                            and tick >= 4
                        )
                        if (matched_err and err_code == "PROJECT_INACCESSIBLE") or redirected_home:
                            self.project_inaccessible_detected = True
                            self.project_inaccessible_reason = err_code if matched_err else "PROJECT_REDIRECTED_HOME"
                            self.old_dead_project_url = str(self.cg_project_url or "")
                            self.cg_project_url = None
                            self.cg_project_owner_acc = None
                            _cleanup_failed_tab(self.project_inaccessible_reason)
                            return False
                    if st.get("ready"):
                        time.sleep(0.4)
                        if lock_thinking_medium:
                            self.ensure_thinking_effort_medium(target_effort=thinking_effort)
                        _touch_account_activity(self.acc_id)
                        return True
                    if (st.get("blank") or st.get("wrong_proj")) and tick in (0, 3, 8, 16, 28):
                        _cdp_navigate(self.ws_url, target_home_url, timeout=2.5)
                time.sleep(0.5)
            if pid_tok and last_seen_st and (last_seen_st.get("wrong_proj") or (last_seen_st.get("doc_ready") and not last_seen_st.get("box_hydrated"))):
                self.project_inaccessible_detected = True
                self.project_inaccessible_reason = "PROJECT_UNREACHABLE_OR_STUCK"
            _cleanup_failed_tab("open_timeout")
            return False
        except Exception:
            _cleanup_failed_tab("open_exception")
            raise

    def ensure_thinking_effort_medium(self, target_effort: str = "medium") -> Dict[str, Any]:
        """
        BẮT BUỘC KHÓA MODEL VIẾT Ở CHẾ ĐỘ 'Thinking effort: Medium' (Mốc 1/2 trên thanh trượt Power Slider hoặc menu Medium),
        TUYỆT ĐỐI KHÔNG ĐỂ NGẪU NHIÊN (Instant / Low / High):
        1. Chờ nút 'Select ChatGPT model' (`button[aria-label="Select ChatGPT model"]` hoặc `form button[aria-haspopup="menu"]`)
           tải xong trên thanh công cụ dưới ô chat (tối đa 5 giây sau khi trang mở).
        2. Nếu nút đã hiện 'Medium' -> Giữ nguyên.
        3. Nếu đang ở 'Instant', 'High', 'Low', 'Auto'... -> Bấm mở menu bằng chuỗi sự kiện Radix UI (`pointerdown` + `mousedown` + `click`),
           sau đó điều khiển thanh trượt `[data-reasoning-slider="true"]` / `[role="slider"]` (hoặc menu item truyền thống)
           về đúng nấc **Medium** (`aria-valuenow="1"`) rồi đóng menu.
        """
        if not self.ws_url:
            return {"ok": False, "reason": "NO_WS_URL"}
        eff_norm = str(target_effort or "medium").strip().lower()
        if eff_norm in ("fast", "instant", "low", "quick", "auto", "standard"):
            # Với bước vẽ ảnh/tác vụ nhanh: thử chuyển về Instant/Auto nếu cần
            js_fast = r"""
            (async () => {
                const b = document.querySelector('button[aria-label*="Select ChatGPT model" i], form button[aria-haspopup="menu"]');
                if (!b) return { ok: false };
                const t = (b.innerText || '').toLowerCase();
                if (t.includes('instant') || t.includes('fast') || !t.includes('medium')) return { ok: true, alreadyFast: true };
                b.click();
                await new Promise(r => setTimeout(r, 220));
                const items = Array.from(document.querySelectorAll('[role="menuitem"], [role="menuitemradio"], [role="option"]'));
                const itFast = items.find(x => /instant|fast|auto|standard/i.test(x.innerText || ''));
                if (itFast) itFast.click();
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true }));
                return { ok: true };
            })()
            """
            port_lock = _PORT_INJECT_LOCKS.setdefault(self.port, threading.Lock())
            with port_lock:
                res_f = _cdp_eval_js(self.ws_url, js_fast, await_promise=True, timeout=8.0)
            return res_f if isinstance(res_f, dict) else {"ok": False}

        js_lock_medium = r"""
        (async () => {
            function dispatchMouseClickAt(el, x, y) {
                if (!el) return;
                const opts = {
                    bubbles: true,
                    cancelable: true,
                    view: window,
                    button: 0,
                    buttons: 1,
                    clientX: x,
                    clientY: y,
                    pointerId: 1,
                    pointerType: 'mouse',
                    isPrimary: true
                };
                el.dispatchEvent(new PointerEvent('pointerdown', opts));
                el.dispatchEvent(new MouseEvent('mousedown', opts));
                if (typeof el.focus === 'function') el.focus();
                el.dispatchEvent(new PointerEvent('pointerup', opts));
                el.dispatchEvent(new MouseEvent('mouseup', opts));
                el.dispatchEvent(new MouseEvent('click', opts));
            }

            function radixClick(el) {
                if (!el) return;
                const r = el.getBoundingClientRect();
                dispatchMouseClickAt(el, r.left + r.width / 2, r.top + r.height / 2);
            }

            function findModelEffortBtn() {
                return (
                    document.querySelector('button[aria-label="Select ChatGPT model"]')
                    || document.querySelector('button[aria-label*="Select ChatGPT model" i]')
                    || document.querySelector('button[aria-label*="Thinking effort" i]')
                    || Array.from(document.querySelectorAll('form button[aria-haspopup="menu"]')).find(
                        b => /thinking|effort|instant|medium|high|low|standard|extended|gpt/i.test((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || ''))
                    )
                    || document.querySelector('form button[aria-haspopup="menu"]')
                );
            }

            // Nếu tab bị chuyển về about:blank thì điều hướng ngay lại https://chatgpt.com/
            if (!window.location.href || window.location.href.startsWith('about:blank')) {
                window.location.replace('https://chatgpt.com/');
                await new Promise(r => setTimeout(r, 2500));
            }

            // Chờ nút chọn Model / Thinking effort render xong (vì nút này tải sau #prompt-textarea khoảng 0.5s - 2.5s)
            let modelBtn = null;
            for (let w = 0; w < 25; w++) {
                modelBtn = findModelEffortBtn();
                if (modelBtn && (modelBtn.innerText || '').trim().length > 0) break;
                await new Promise(r => setTimeout(r, 220));
            }
            if (!modelBtn) {
                return { ok: false, reason: 'NO_MODEL_BTN' };
            }

            const initTxt = (modelBtn.innerText || '').trim();
            if (initTxt.toLowerCase().includes('medium')) {
                return { ok: true, before: initTxt, after: initTxt, alreadyMedium: true };
            }

            for (let attempt = 0; attempt < 3; attempt++) {
                const curBtn = findModelEffortBtn() || modelBtn;
                if ((curBtn.innerText || '').toLowerCase().includes('medium')) {
                    break;
                }

                // Mở menu: Gọi .click() trước, chỉ dùng pointerdown nếu menu vẫn chưa mở (tránh toggle đóng ngược!)
                let openMenuNow = document.querySelector('[role="menu"][data-state="open"], [data-reasoning-slider="true"], [role="slider"]');
                if (!openMenuNow) {
                    curBtn.click();
                    await new Promise(r => setTimeout(r, 280));
                    openMenuNow = document.querySelector('[role="menu"][data-state="open"], [data-reasoning-slider="true"], [role="slider"]');
                }
                if (!openMenuNow) {
                    const rect = curBtn.getBoundingClientRect();
                    curBtn.dispatchEvent(new PointerEvent('pointerdown', {
                        bubbles: true, cancelable: true, view: window, button: 0, buttons: 1,
                        clientX: rect.left + 10, clientY: rect.top + 10, pointerId: 1, pointerType: 'mouse', isPrimary: true
                    }));
                    await new Promise(r => setTimeout(r, 280));
                }

                const reasoningRow = document.querySelector('[data-reasoning-slider="true"], [aria-label="Power"]');
                const slider = document.querySelector('[role="slider"]');
                if (reasoningRow || slider) {
                    const keyTarget = reasoningRow || slider;
                    if (typeof keyTarget.focus === 'function') keyTarget.focus();

                    // Bước 1: Đưa thanh trượt về mốc 0 (Instant / trái cùng) trước
                    for (let i = 0; i < 4; i++) {
                        keyTarget.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', code: 'ArrowLeft', keyCode: 37, which: 37, bubbles: true, cancelable: true }));
                        keyTarget.dispatchEvent(new KeyboardEvent('keyup', { key: 'ArrowLeft', code: 'ArrowLeft', keyCode: 37, which: 37, bubbles: true, cancelable: true }));
                        await new Promise(r => setTimeout(r, 85));
                    }

                    // Bước 2: Dịch từng nấc sang phải cho đến khi chữ trên nút đạt đúng "Medium" (mốc 1/2)
                    for (let step = 0; step < 4; step++) {
                        const nowTxt = ((findModelEffortBtn() || curBtn).innerText || '').toLowerCase();
                        if (nowTxt.includes('medium')) break;
                        keyTarget.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', code: 'ArrowRight', keyCode: 39, which: 39, bubbles: true, cancelable: true }));
                        keyTarget.dispatchEvent(new KeyboardEvent('keyup', { key: 'ArrowRight', code: 'ArrowRight', keyCode: 39, which: 39, bubbles: true, cancelable: true }));
                        await new Promise(r => setTimeout(r, 120));
                        if (((findModelEffortBtn() || curBtn).innerText || '').toLowerCase().includes('medium')) break;
                    }

                    // Bước 3 (Dự phòng): Nếu chưa sang Medium, click thẳng vào chính giữa (50%) thanh trượt Power Slider
                    if (!((findModelEffortBtn() || curBtn).innerText || '').toLowerCase().includes('medium')) {
                        const track = document.querySelector('[data-model-picker-power-slider] [data-orientation="horizontal"]')
                            || document.querySelector('[data-model-picker-power-slider]')
                            || reasoningRow;
                        if (track) {
                            const tr = track.getBoundingClientRect();
                            if (tr.width > 10) {
                                dispatchMouseClickAt(track, tr.left + tr.width * 0.5, tr.top + tr.height * 0.5);
                                await new Promise(r => setTimeout(r, 180));
                            }
                        }
                    }
                } else {
                    // Giao diện menu danh sách truyền thống
                    const items = Array.from(document.querySelectorAll('[role="menuitem"], [role="menuitemradio"], [role="option"]'));
                    const medItem = items.find(x => (x.innerText || '').toLowerCase().includes('medium'));
                    if (medItem) {
                        medItem.click();
                        await new Promise(r => setTimeout(r, 180));
                    }
                }

                // Đóng menu bằng phím Escape để không che khung soạn thảo
                document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true }));
                await new Promise(r => setTimeout(r, 140));

                if (((findModelEffortBtn() || curBtn).innerText || '').toLowerCase().includes('medium')) {
                    break;
                }
            }

            const finalBtn = findModelEffortBtn() || modelBtn;
            const finalTxt = (finalBtn.innerText || '').trim();
            return {
                ok: finalTxt.toLowerCase().includes('medium'),
                before: initTxt,
                after: finalTxt
            };
        })()
        """
        port_lock = _PORT_INJECT_LOCKS.setdefault(self.port, threading.Lock())
        with port_lock:
            res = _cdp_eval_js(self.ws_url, js_lock_medium, await_promise=True, timeout=12.0)
        if isinstance(res, dict) and res.get("before") != res.get("after"):
            log_info(
                f"[{self.project_id}] 🎯 Đã tự động chuyển Model viết từ '{res.get('before', '').replace(chr(10), ' ')}' -> '{res.get('after', '').replace(chr(10), ' ')}' (Khóa cố định Medium)!",
                category="CHROME",
                project_id=self.project_id,
            )
        return res if isinstance(res, dict) else {"ok": False}

    def start_fresh_chat(self, step_name: str = "", lock_thinking_medium: bool = True, thinking_effort: str = "medium") -> bool:
        """
        Chuyển về ĐOẠN CHAT MỚI HOÀN TOÀN (New Chat) ngay trên Tab đang khóa của chính luồng này (`self.tab_id`),
        luôn duy trì chốt bảo vệ `#studio_login_guard` để không bao giờ bị tiến trình ngoài đóng Tab,
        đồng thời TUYỆT ĐỐI KHÔNG ĐỤNG CHẠM tới các Tab của các luồng khác đang chạy song song!
        """
        if not self.ws_url or not self.tab_id:
            return self.open_session_tab(force_new_chat=True)

        self.resumed_existing_chat = False

        # Kiểm tra xem tab hiện tại của luồng này còn sống trên trình duyệt hay không
        tabs_now = _cdp_get_tabs(self.port, timeout=1.5) or []
        if not any(t.get("id") == self.tab_id for t in tabs_now):
            self.tab_id = None
            self.ws_url = None
            return self.open_session_tab(force_new_chat=True)

        _install_chatgpt_tab_protection_js(self.ws_url)
        target_home_url = self._get_target_home_url()
        pid_tok = self._get_cg_project_id_token()
        pid_tok_js = json.dumps(pid_tok)

        # Kiểm tra xem tab hiện tại của luồng này có đang ở sẵn New Chat sạch (hoặc Project home sạch, chưa vào /c/...) hay không
        cur_path = _cdp_eval_js(
            self.ws_url,
            "window.location.pathname || '/'",
            await_promise=False,
            timeout=2.5,
        )
        is_clean_home = (
            isinstance(cur_path, str)
            and cur_path != "blank"
            and ("/c/" not in cur_path)
            and (not pid_tok or pid_tok in cur_path)
        )
        if cur_path is None:
            # Nếu renderer của tab cũ bị treo sau khi render DOM lớn (ví dụ STEP 3 GenUI), đóng ngay tab đó và mở tab mới!
            try:
                requests.get(f"http://127.0.0.1:{self.port}/json/close/{self.tab_id}", timeout=2.0)
            except Exception:
                pass
            with _STATE_LOCK:
                _ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}).pop(self.tab_id, None)
            self.tab_id = None
            self.ws_url = None
            return self.open_session_tab(force_new_chat=True, lock_thinking_medium=lock_thinking_medium)
        elif is_clean_home:
            # Tab hiện tại của luồng này đã là trang chủ (hoặc Project home) sạch sẽ -> dùng luôn!
            pass
        else:
            # Điều hướng trực tiếp tab đã khóa của luồng này về trang chủ / Project New Chat kèm chốt bảo vệ
            nav_ok = _cdp_navigate(self.ws_url, target_home_url, timeout=3.0)
            if not nav_ok:
                self.tab_id = None
                self.ws_url = None
                return self.open_session_tab(force_new_chat=True, lock_thinking_medium=lock_thinking_medium)

        time.sleep(0.5)

        composer_sel = COMPOSER_SELECTOR
        none_nav_ticks = 0
        for tick in range(45):
            _install_chatgpt_tab_protection_js(self.ws_url)
            st = _cdp_eval_js(
                self.ws_url,
                f"""
                (() => {{
                    const path = window.location.pathname || '/';
                    const boxes = Array.from(document.querySelectorAll('{composer_sel}'));
                    const visBox = boxes.find(c => {{
                        const r = c.getBoundingClientRect();
                        return r.width > 40 && r.height > 10 && !c.closest('[hidden],[inert],[aria-hidden="true"]');
                    }});
                    const fm = visBox ? visBox.closest('form') : null;
                    const addBtn = fm ? fm.querySelector('button[aria-label="Add files and more"]') : null;
                    const hasBox = Boolean(visBox && (!addBtn || !addBtn.disabled));
                    const expProj = {pid_tok_js};
                    const inProj = !expProj || path.includes(expProj);
                    const isFresh = (!path.includes('/c/')) && inProj;
                    return {{ ready: Boolean(hasBox && isFresh), path: path, isFresh: isFresh }};
                }})()
                """,
                await_promise=False,
                timeout=3.0,
            )
            if isinstance(st, dict):
                none_nav_ticks = 0
                if st.get("ready"):
                    time.sleep(0.4)
                    if lock_thinking_medium:
                        self.ensure_thinking_effort_medium()
                    return True
                if not st.get("isFresh") and tick in (3, 10, 20):
                    _cdp_navigate(self.ws_url, target_home_url, timeout=2.5)
            else:
                none_nav_ticks += 1
                if none_nav_ticks >= 3:
                    try:
                        requests.get(f"http://127.0.0.1:{self.port}/json/close/{self.tab_id}", timeout=2.0)
                    except Exception:
                        pass
                    with _STATE_LOCK:
                        _ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}).pop(self.tab_id, None)
                    self.tab_id = None
                    self.ws_url = None
                    return self.open_session_tab(force_new_chat=True, lock_thinking_medium=lock_thinking_medium)
            time.sleep(0.5)
        return False

    def close_session_tab(self, keep_open: bool = False, is_error: bool = False):
        tid = self.tab_id
        ws = self.ws_url
        with _STATE_LOCK:
            _PENDING_PROJECTS_BY_ACC.setdefault(self.acc_id, set()).discard(self.project_id)
            if tid:
                _ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}).pop(tid, None)
        _touch_account_activity(self.acc_id)
        if tid and not keep_open:
            acc_lock = _ACC_TAB_LOCKS.setdefault(self.acc_id, threading.RLock())
            with acc_lock:
                try:
                    tabs = _cdp_get_tabs(self.port, timeout=1.5) or []
                    other_tabs = [t for t in tabs if t.get("id") and t.get("id") != tid]
                    if other_tabs:
                        # Đóng NGAY lập tức tab vừa xong / bị lỗi, KHÔNG giữ bể 3 tab rảnh mở song song!
                        if ws:
                            try:
                                _cdp_eval_js(ws, "window.onbeforeunload = null; true;", await_promise=False, timeout=0.6)
                            except Exception:
                                pass
                        _close_cdp_tab(self.port, tid)
                    elif ws:
                        # Tab duy nhất còn lại trên Chrome: chuyển sang trang nhẹ/trắng, Idle Watcher sẽ tắt Chrome sau 30s rảnh
                        if is_error or self.logged_out_detected or self.project_inaccessible_detected:
                            _cdp_navigate(ws, "about:blank", timeout=1.8)
                        else:
                            _cdp_navigate(ws, _fresh_guard_url(), timeout=2.0)
                except Exception:
                    pass
        if not keep_open:
            self.tab_id = None
            self.ws_url = None
            self.resumed_existing_chat = False

    def _harvest_latest_turn_from_backend_api(self) -> str:
        """
        Tầng 1 (Master Blueprint V6.0): Gọi fetch('/backend-api/conversation/' + convId)
        ngay bên trong Tab (kèm Bearer Token từ /api/auth/session) để thu hoạch 100% văn bản
        Markdown gốc của lượt trả lời cuối cùng mà không bị ảnh hưởng bởi DOM ảo hóa.
        """
        if not self.ws_url:
            return ""
        harvest_js = r"""
        (async () => {
            try {
                const mUrl = window.location.pathname.match(/\/c\/([0-9a-fA-F\-]{16,})/);
                if (!mUrl || !mUrl[1]) return "";
                const convId = mUrl[1];
                if (!window.__studioAccessToken) {
                    const sr = await fetch('/api/auth/session', { credentials: 'include' });
                    if (sr.ok) {
                        const sd = await sr.json();
                        if (sd && sd.accessToken) window.__studioAccessToken = sd.accessToken;
                    }
                }
                if (!window.__studioAccessToken) return "";
                const cr = await fetch('/backend-api/conversation/' + convId, {
                    credentials: 'include',
                    headers: {
                        'Authorization': 'Bearer ' + window.__studioAccessToken,
                        'Accept': 'application/json'
                    }
                });
                if (!cr.ok) return "";
                const conv = await cr.json();
                const mapping = conv.mapping || {};
                let cur = conv.current_node;
                const seen = new Set();
                const chain = [];
                while (cur && !seen.has(cur) && mapping[cur]) {
                    seen.add(cur);
                    chain.push(mapping[cur]);
                    cur = mapping[cur].parent;
                }
                chain.reverse();
                let lastUserIdx = -1;
                for (let i = 0; i < chain.length; i++) {
                    const msg = chain[i].message;
                    if (!msg) continue;
                    const role = (msg.author && msg.author.role) || "";
                    if (role === "user") lastUserIdx = i;
                }
                if (lastUserIdx < 0) return "";
                const asstParts = [];
                for (let i = lastUserIdx + 1; i < chain.length; i++) {
                    const msg = chain[i].message;
                    if (!msg || (msg.metadata && msg.metadata.is_visually_hidden_from_conversation)) continue;
                    const role = (msg.author && msg.author.role) || "";
                    const content = msg.content || {};
                    const ctype = content.content_type || "";
                    const rec = msg.recipient || "all";
                    const ch = msg.channel || "final";
                    if (role === "assistant" && (ctype === "text" || ctype === "multimodal_text") && (rec === "all" || !msg.recipient) && (ch === "final" || !msg.channel)) {
                        const parts = Array.isArray(content.parts) ? content.parts.filter(p => typeof p === "string") : [];
                        const txt = parts.join("\n").trim();
                        if (txt) asstParts.push(txt);
                    }
                }
                return asstParts.join("\n\n").trim();
            } catch (e) {
                return "";
            }
        })()
        """
        res = _cdp_eval_js(self.ws_url, harvest_js, await_promise=True, timeout=10.0)
        raw_md = str(res).strip() if isinstance(res, str) else ""
        if raw_md:
            # Làm sạch các thẻ GenUI nội bộ của ChatGPT (<box>, <title>, <text>, <badge>, <button>...) nếu có
            raw_md = re.sub(r"<button\b[^>]*>[\s\S]*?</button>", "", raw_md, flags=re.IGNORECASE)
            raw_md = re.sub(r"<icon\b[^>]*/>|<icon\b[^>]*>[\s\S]*?</icon>", "", raw_md, flags=re.IGNORECASE)
            raw_md = re.sub(r"</?(?:box|row|col|text|title|badge|list|list-item)\b[^>]*>", "\n", raw_md, flags=re.IGNORECASE)
            raw_md = re.sub(r"\n{3,}", "\n\n", raw_md).strip()
        return raw_md

    def send_prompt_and_wait(
        self,
        prompt_text: str,
        step_label: str = "STEP",
        timeout_sec: int = 900,
        progress_cb: Optional[Callable[[str, int], None]] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
        lock_thinking_medium: bool = True,
        done_re: Optional["re.Pattern[str]"] = None,
        stall_sec: int = 600,
        timeout: Optional[int] = None,
        attachment_path: Optional[str] = None,
    ) -> str:
        """
        `done_re` (chỉ chế độ Thẻ truyện dùng; mặc định None = giữ nguyên cách chờ cũ): mẫu nhận diện DẤU KẾT THÚC.
        - Trang ChatGPT đôi khi vẫn báo "đang viết" nhiều phút sau khi đã viết xong -> có dấu kết thúc + đứng yên 15s thì nhận ngay.
        - Trang ngừng cập nhật -> mỗi 60s lấy bài từ máy chủ ChatGPT, chỉ nhận khi có dấu kết thúc.
        - Đang viết dở mà đứng yên `stall_sec`, hoặc hết `timeout_sec` -> báo lỗi, KHÔNG trả về bài viết dở.

        Bơm prompt vào ô chat của ChatGPT Web, tự động khóa Thinking effort: Medium,
        bấm Gửi kèm xác nhận sentConfirmed, theo dõi streaming (chống ảo hóa DOM đa lượt)
        và thu hoạch 2 tầng (Backend API + DOM).
        """
        if timeout is not None:
            timeout_sec = int(timeout)
        if not self.ws_url:
            opened_ok = self.open_session_tab()
            if not opened_ok and getattr(self, "project_inaccessible_detected", False) and callable(getattr(self, "on_project_account_switched", None)):
                try:
                    new_purl = self.on_project_account_switched(
                        self.acc_id,
                        self.acc_id,
                        getattr(self, "old_dead_project_url", ""),
                    )
                    if new_purl:
                        self.set_project_url(new_purl)
                        opened_ok = self.open_session_tab(force_new_chat=True)
                except Exception:
                    pass
            if not opened_ok and (self.logged_out_detected or getattr(self, "project_inaccessible_detected", False)):
                for _sw in range(len(CHATGPT_ACC_IDS)):
                    try:
                        if self.switch_to_another_account():
                            opened_ok = True
                            break
                    except Exception:
                        break
            if not opened_ok:
                raise AccountRateLimitError(
                    self.acc_id,
                    f"Không thể kết nối tới khung chat ChatGPT trên {self.cfg['label']} (hoặc nick đã bị đăng xuất). "
                    f"Hãy bấm mở {self.cfg['label']} trên thanh điều khiển để kiểm tra đăng nhập!",
                    real_limit=False,
                )

        step_stamp = f"seen_{int(time.time() * 1000)}"
        # Kiểm tra xem tab vừa nối tiếp có đang trong quá trình sinh câu trả lời dở (in_progress) hay không,
        # đồng thời đóng dấu (data-studio-seen) toàn bộ các node cũ để chống hiện tượng ChatGPT Web
        # ẩn/gỡ (unmount) các lượt đầu tiên khi hội thoại dài >= 4 lượt khiến nodes.length không tăng.
        init_state = _cdp_eval_js(
            self.ws_url,
            f"""
            (() => {{
                const stamp = {json.dumps(step_stamp)};
                const turnStates = Array.from(document.querySelectorAll('[data-talvt-turn-state]')).map(e => e.getAttribute('data-talvt-turn-state'));
                const hasIncomplete = turnStates.some(s => s && s !== 'complete');
                const stopBtn = document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop" i], .result-streaming');
                const isStreaming = Boolean(stopBtn || hasIncomplete);
                let nodes = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"]'));
                if (nodes.length === 0) {{
                    nodes = Array.from(document.querySelectorAll('[data-content-search-unit-key$=":assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
                }}
                let prevLastHead = '';
                if (nodes.length > 0) {{
                    const lastMd = nodes[nodes.length - 1].querySelector('.markdown') || nodes[nodes.length - 1];
                    prevLastHead = (lastMd.innerText || '').trim().slice(0, 120);
                }}
                return {{
                    isStreaming: isStreaming,
                    count: nodes.length,
                    prevLastHead: prevLastHead
                }};
            }})()
            """,
            await_promise=False,
            timeout=5.0,
        )
        already_streaming = bool(isinstance(init_state, dict) and init_state.get("isStreaming") and self.resumed_existing_chat)
        prev_last_head = "" if already_streaming else (str(init_state.get("prevLastHead") or "") if isinstance(init_state, dict) else "")

        # Đóng dấu các node cũ trước khi gửi lệnh mới
        _cdp_eval_js(
            self.ws_url,
            f"""
            (() => {{
                const stamp = {json.dumps(step_stamp)};
                const keepLastUnmarked = {'true' if already_streaming else 'false'};
                let nodes = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"]'));
                if (nodes.length === 0) {{
                    nodes = Array.from(document.querySelectorAll('[data-content-search-unit-key$=":assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
                }}
                const limit = keepLastUnmarked ? Math.max(0, nodes.length - 1) : nodes.length;
                for (let i = 0; i < limit; i++) {{
                    nodes[i].setAttribute('data-studio-seen', stamp);
                }}
                return limit;
            }})()
            """,
            await_promise=False,
            timeout=4.0,
        )
        prev_backend_md = "" if already_streaming else self._harvest_latest_turn_from_backend_api()
        prev_backend_head = prev_backend_md[:120].strip() if prev_backend_md else ""

        if not already_streaming:
            # BẮT BUỘC KHÓA MODEL VIẾT Ở CHẾ ĐỘ "Thinking effort: Medium" TRƯỚC MỖI LẦN GỬI LỆNH (nếu bật)
            if lock_thinking_medium:
                self.ensure_thinking_effort_medium()

            if attachment_path and os.path.exists(str(attachment_path)):
                att_res = self.attach_local_file_cdp(str(attachment_path))
                if att_res.get("ok"):
                    log_info(
                        f"[{self.project_id}] Đã đính kèm file {att_res.get('file_name')} vào khung chat ({self.cfg['label']}).",
                        category="CHROME",
                        project_id=self.project_id,
                    )
                else:
                    log_warn(
                        f"[{self.project_id}] Chưa xác nhận chip đính kèm {attachment_path}: {att_res.get('error', '')}",
                        category="CHROME",
                        project_id=self.project_id,
                    )

            # Dùng ensure_ascii=True để mã hóa an toàn tuyệt đối mọi ký tự tiếng Nhật / Việt (\uXXXX)
            escaped_prompt_json = json.dumps(prompt_text, ensure_ascii=True)
            inject_js = f"""
            (async () => {{
                const text = {escaped_prompt_json};
                // Kiểm tra chốt chặn lần cuối: nếu nút Model chưa phải Medium thì tự động gạt thanh trượt Power Slider về Medium (mốc 1/2)
                try {{
                    function dispatchMouseClickAt(el, x, y) {{
                        if (!el) return;
                        const opts = {{ bubbles: true, cancelable: true, view: window, button: 0, buttons: 1, clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse', isPrimary: true }};
                        el.dispatchEvent(new PointerEvent('pointerdown', opts));
                        el.dispatchEvent(new MouseEvent('mousedown', opts));
                        if (typeof el.focus === 'function') el.focus();
                        el.dispatchEvent(new PointerEvent('pointerup', opts));
                        el.dispatchEvent(new MouseEvent('mouseup', opts));
                        el.dispatchEvent(new MouseEvent('click', opts));
                    }}
                    const modelBtn = document.querySelector('button[aria-label="Select ChatGPT model"]')
                        || document.querySelector('form button[aria-haspopup="menu"]');
                    if (modelBtn && !(modelBtn.innerText || '').toLowerCase().includes('medium')) {{
                        modelBtn.click();
                        await new Promise(res => setTimeout(res, 280));
                        const reasoningRow = document.querySelector('[data-reasoning-slider="true"], [aria-label="Power"]');
                        const slider = document.querySelector('[role="slider"]');
                        if (reasoningRow || slider) {{
                            const keyTarget = reasoningRow || slider;
                            if (typeof keyTarget.focus === 'function') keyTarget.focus();
                            for (let i = 0; i < 4; i++) {{
                                keyTarget.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowLeft', code: 'ArrowLeft', keyCode: 37, which: 37, bubbles: true, cancelable: true }}));
                                await new Promise(res => setTimeout(res, 80));
                            }}
                            for (let step = 0; step < 4; step++) {{
                                if ((modelBtn.innerText || '').toLowerCase().includes('medium')) break;
                                keyTarget.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowRight', code: 'ArrowRight', keyCode: 39, which: 39, bubbles: true, cancelable: true }}));
                                await new Promise(res => setTimeout(res, 110));
                            }}
                        }} else {{
                            const items = Array.from(document.querySelectorAll('[role="menuitem"], [role="menuitemradio"], [role="option"]'));
                            const medItem = items.find(x => (x.innerText || '').toLowerCase().includes('medium'));
                            if (medItem) medItem.click();
                        }}
                        document.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true }}));
                        await new Promise(res => setTimeout(res, 120));
                    }}
                }} catch (e) {{}}

                const findVisibleComposer = () => {{
                    const all = Array.from(document.querySelectorAll(
                        '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [data-composer-markdown], div[role="textbox"][contenteditable="true"], main textarea'
                    ));
                    const vis = all.find(c => {{
                        const r = c.getBoundingClientRect();
                        return r.width > 40 && r.height > 10 && !c.closest('[hidden],[inert],[aria-hidden="true"]');
                    }});
                    return vis || all.find(c => c.getBoundingClientRect().width > 0) || null;
                }};

                const el = findVisibleComposer();
                if (!el) return {{ ok: false, err: 'NO_PROMPT_BOX' }};
                const formScope = el.closest('form') || document;
                formScope.querySelectorAll('button[aria-label="Remove pasted text attachment"]').forEach(b => b.click());
                el.focus();

                if (el.tagName === 'TEXTAREA') {{
                    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
                    nativeSetter.call(el, text);
                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    await new Promise(r => setTimeout(r, 120));
                }} else {{
                    // Master Blueprint V6.0: DataTransfer + ClipboardEvent('paste') vào đúng ô soạn thảo hiển thị
                    el.focus();
                    if ((el.innerText || '').trim().length > 0) {{
                        const sel = window.getSelection();
                        const range = document.createRange();
                        range.selectNodeContents(el);
                        sel.removeAllRanges();
                        sel.addRange(range);
                        document.execCommand('delete', false, null);
                        await new Promise(r => setTimeout(r, 90));
                    }}
                    if (text.length > 12000) {{
                        const headLine = text.slice(0, 1200) + '\\n\\n[xem toàn bộ nội dung đính kèm bên dưới]';
                        const dtHead = new DataTransfer();
                        dtHead.setData('text/plain', headLine);
                        el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dtHead, bubbles: true, cancelable: true }}));
                        await new Promise(r => setTimeout(r, 60));
                        const dtFull = new DataTransfer();
                        dtFull.setData('text/plain', text);
                        el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dtFull, bubbles: true, cancelable: true }}));
                        await new Promise(r => setTimeout(r, 180));
                    }} else {{
                        const lines = text.split('\\n');
                        const chunks = [];
                        let cur = [];
                        let curLen = 0;
                        for (const ln of lines) {{
                            if (cur.length >= 45 || (curLen + ln.length) > 3200) {{
                                chunks.push(cur.join('\\n') + '\\n');
                                cur = [];
                                curLen = 0;
                            }}
                            cur.push(ln);
                            curLen += ln.length + 1;
                        }}
                        if (cur.length > 0) chunks.push(cur.join('\\n'));
                        for (const ch of chunks) {{
                            const dt = new DataTransfer();
                            dt.setData('text/plain', ch);
                            el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }}));
                            await new Promise(r => setTimeout(r, 15));
                        }}
                        await new Promise(r => setTimeout(r, 120));
                    }}
                }}

                // Vòng lặp xác nhận gửi thật sự trên form hiển thị (sentConfirmed - Master Blueprint V6.0)
                let sentConfirmed = false;
                for (let s = 0; s < 90; s++) {{
                    await new Promise(r => setTimeout(r, 320));
                    const curBox = findVisibleComposer();
                    const curScope = (curBox && curBox.closest('form')) || formScope || document;
                    const stopNow = curScope.querySelector('[data-testid="stop-button"], button[aria-label="Stop"], button[aria-label*="Stop" i], button[aria-label*="Stop streaming" i]')
                        || document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop streaming" i]');
                    const curTextLen = curBox ? ((curBox.tagName === 'TEXTAREA' ? curBox.value : curBox.innerText) || '').trim().length : 0;
                    const hasAttachment = Array.from(curScope.querySelectorAll('button')).some(
                        b => (b.getAttribute('aria-label') || '').includes('Remove pasted text')
                    );
                    if (stopNow || (s > 0 && curTextLen === 0 && !hasAttachment)) {{
                        sentConfirmed = true;
                        break;
                    }}
                    const sendBtn = curScope.querySelector(
                        'button[data-testid="send-button"], button[data-testid="fruitjuice-send-button"], button[aria-label="Send"], button[aria-label*="Send" i], button[type="submit"]'
                    );
                    if (sendBtn && !sendBtn.disabled) {{
                        const sr = sendBtn.getBoundingClientRect();
                        if (sr.width > 2 && sr.height > 2) {{
                            dispatchMouseClickAt(sendBtn, sr.left + sr.width / 2, sr.top + sr.height / 2);
                        }} else {{
                            sendBtn.click();
                        }}
                    }} else if (s >= 5 && !hasAttachment && curBox) {{
                        const enterEvt = new KeyboardEvent('keydown', {{
                            key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true
                        }});
                        curBox.dispatchEvent(enterEvt);
                    }}
                }}
                return {{ ok: sentConfirmed, method: 'paste_sent_confirmed' }};
            }})()
            """
            port_lock = _PORT_INJECT_LOCKS.setdefault(self.port, threading.Lock())
            prompt_head_norm = " ".join(prompt_text.split())[:80]
            sent_probe_js = """
            (() => {
                const users = Array.from(document.querySelectorAll('[data-message-author-role="user"]'));
                let head = '';
                if (users.length > 0) head = (users[users.length - 1].innerText || '').split(/\\s+/).join(' ').trim().slice(0, 200);
                const stopBtn = document.querySelector('[data-testid="stop-button"], button[aria-label="Stop"], button[aria-label*="Stop" i], button[aria-label*="Stop streaming" i]');
                return { userCount: users.length, lastUserHead: head, streaming: Boolean(stopBtn), href: location.href };
            })()
            """
            base_probe = _cdp_eval_js(self.ws_url, sent_probe_js, await_promise=False, timeout=4.0)
            base_probe = base_probe if isinstance(base_probe, dict) else {}

            def _prompt_already_sent() -> bool:
                """Kiểm tra lệnh đã thật sự vào khung chat chưa -> tránh gửi trùng 2 lần."""
                if not self.ws_url:
                    return False
                cur = _cdp_eval_js(self.ws_url, sent_probe_js, await_promise=False, timeout=4.0)
                if not isinstance(cur, dict):
                    return False
                if cur.get("streaming"):
                    return True
                head_now = str(cur.get("lastUserHead") or "")
                head_match = bool(prompt_head_norm) and head_now.startswith(prompt_head_norm[:60])
                if not head_match:
                    return False
                if int(cur.get("userCount") or 0) > int(base_probe.get("userCount") or 0):
                    return True
                return head_now != str(base_probe.get("lastUserHead") or "")

            js_find_visible_send_btn = r"""
            (() => {
                const all = Array.from(document.querySelectorAll(
                    '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [data-composer-markdown], div[role="textbox"][contenteditable="true"], main textarea'
                ));
                const el = all.find(c => {
                    const r = c.getBoundingClientRect();
                    return r.width > 40 && r.height > 10 && !c.closest('[hidden],[inert],[aria-hidden="true"]');
                });
                const scope = (el && el.closest('form')) || document;
                const sb = scope.querySelector('button[data-testid="send-button"], button[data-testid="fruitjuice-send-button"], button[aria-label="Send"], button[aria-label*="Send" i], button[type="submit"]');
                if (!sb || sb.disabled) return { found: false };
                const r = sb.getBoundingClientRect();
                if (r.width <= 2 || r.height <= 2) return { found: false };
                return { found: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: sb.getAttribute('aria-label') || 'Send' };
            })()
            """

            inj_res = None
            for inj_attempt in range(3):
                _install_chatgpt_tab_protection_js(self.ws_url)
                with port_lock:
                    inj_res = _cdp_eval_js(self.ws_url, inject_js, await_promise=True, timeout=60.0)
                if isinstance(inj_res, dict) and inj_res.get("ok"):
                    break
                # Nếu JS click nút Send chưa ăn trong giao diện Radix/React mới, thử bấm bằng chuột thật CDP
                try:
                    with port_lock:
                        cdp_send_res = _cdp_real_click_target(self.ws_url, js_find_visible_send_btn, timeout=4.0)
                    if cdp_send_res.get("clicked"):
                        time.sleep(1.2)
                        if _prompt_already_sent():
                            inj_res = {"ok": True, "method": "cdp_real_click_send"}
                            break
                except Exception:
                    pass
                if _prompt_already_sent():
                    log_info(
                        f"[{self.project_id}] Lệnh đã vào ChatGPT ({self.cfg['label']}) dù chưa kịp xác nhận -> Không gửi lại, tiếp tục chờ trả lời.",
                        category="CHROME",
                        project_id=self.project_id,
                    )
                    inj_res = {"ok": True, "method": "sent_detected_after_retry_check"}
                    break
                log_warn(
                    f"[{self.project_id}] Thử gửi lệnh lại vào ChatGPT ({self.cfg['label']}) lần {inj_attempt + 2}/3 (kết quả trước: {inj_res})...",
                    category="CHROME",
                    project_id=self.project_id,
                )
                tabs_chk = _cdp_get_tabs(self.port, timeout=1.5) or []
                if not any(t.get("id") == self.tab_id for t in tabs_chk):
                    self.tab_id = None
                    self.ws_url = None
                    self.open_session_tab(force_new_chat=True)
                    base_probe = {}
                else:
                    # Giữ nguyên đoạn chat hiện tại (không mở chat mới) để không mất ngữ cảnh các lượt trước.
                    has_box_now = _cdp_eval_js(
                        self.ws_url,
                        _VISIBLE_COMPOSER_CHECK_JS,
                        await_promise=False,
                        timeout=2.0,
                    )
                    if not has_box_now:
                        cur_href = str(base_probe.get("href") or "")
                        reload_url = cur_href if "/c/" in cur_href else self._get_target_home_url()
                        _cdp_navigate(self.ws_url, reload_url, timeout=2.5)
                    for _w in range(20):
                        time.sleep(0.5)
                        has_box = _cdp_eval_js(
                            self.ws_url,
                            _VISIBLE_COMPOSER_CHECK_JS,
                            await_promise=False,
                            timeout=2.0,
                        )
                        if has_box:
                            break
                    if lock_thinking_medium:
                        self.ensure_thinking_effort_medium()
            if not isinstance(inj_res, dict) or not inj_res.get("ok"):
                raise RuntimeError(f"Không thể gửi lệnh vào ChatGPT ({self.cfg['label']}): {inj_res}")

        # Chờ ChatGPT bắt đầu sinh câu trả lời và theo dõi streaming cho đến khi hoàn tất
        start_t = time.time()
        last_text = ""
        stable_ticks = 0
        started_responding = False

        poll_js = f"""
        (() => {{
            try {{
                if (!window.location.hash.includes('studio_login_guard')) {{
                    window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search + '#studio_login_guard');
                }}
            }} catch (e) {{}}
            const stamp = {json.dumps(step_stamp)};
            const prevLastHead = {json.dumps(prev_last_head, ensure_ascii=True)};
            // Tự động bấm nút Continue generating nếu xuất hiện
            const btns = Array.from(document.querySelectorAll('button'));
            for (const b of btns) {{
                const t = (b.innerText || '').trim().toLowerCase();
                if (t.includes('continue generating') || t.includes('tiếp tục tạo') || b.getAttribute('data-testid') === 'continue-button') {{
                    b.click();
                }}
            }}
            const turnStates = Array.from(document.querySelectorAll('[data-talvt-turn-state]')).map(e => e.getAttribute('data-talvt-turn-state'));
            const hasIncompleteTurn = turnStates.some(s => s && s !== 'complete');
            const stopBtn = document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .result-streaming');
            const isStreaming = Boolean(stopBtn || hasIncompleteTurn);
            let nodes = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"]'));
            if (nodes.length === 0) {{
                nodes = Array.from(document.querySelectorAll('[data-content-search-unit-key$=":assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
            }}
            if (nodes.length > 0) {{
                try {{ nodes[nodes.length - 1].scrollIntoView({{ block: 'end' }}); }} catch (e) {{}}
            }}
            let newNodes = nodes.filter(n => n.getAttribute('data-studio-seen') !== stamp);
            if (newNodes.length === 0 && nodes.length > 0 && prevLastHead) {{
                const lastMd = nodes[nodes.length - 1].querySelector('.markdown') || nodes[nodes.length - 1];
                const lastTxt = (lastMd.innerText || '').trim();
                if (lastTxt && lastTxt.slice(0, 120) !== prevLastHead) {{
                    newNodes = [nodes[nodes.length - 1]];
                }}
            }}
            let latestText = '';
            if (newNodes.length > 0) {{
                const parts = [];
                for (const n of newNodes) {{
                    const md = n.querySelector('.markdown') || n;
                    const txt = (md.innerText || '').trim();
                    if (txt) parts.push(txt);
                }}
                latestText = parts.join('\\n\\n');
            }}
            let alertText = '';
            try {{
                const alertNodes = Array.from(document.querySelectorAll('[role="alert"], .toast-root, [data-testid*="limit"], [data-testid*="rate"], [class*="rate-limit"]'));
                if (alertNodes.length > 0) {{
                    alertText = alertNodes.map(a => (a.innerText || '').trim()).filter(Boolean).join(' | ').slice(0, 400);
                }}
            }} catch (e) {{}}
            return {{
                hasNewTurn: newNodes.length > 0,
                isStreaming: isStreaming,
                text: latestText,
                alertText: alertText,
                href: String(window.location.href || ''),
                bodyHead: String((document.body && document.body.innerText) || '').slice(0, 500)
            }};
        }})()
        """

        def _finished_reply_from_server() -> str:
            md = self._harvest_latest_turn_from_backend_api()
            if md and md[:120].strip() != prev_backend_head and done_re is not None and done_re.search(md):
                return md
            return ""

        none_poll_ticks = 0
        grow_text = ""
        grow_t = start_t
        next_server_check = start_t + 60
        while time.time() - start_t < timeout_sec:
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng tiến trình theo yêu cầu người dùng.")

            if done_re is not None and started_responding and time.time() - grow_t >= 60:
                if time.time() >= next_server_check:
                    done_md = _finished_reply_from_server()
                    if done_md:
                        return done_md
                    next_server_check = time.time() + 60
                if time.time() - grow_t >= stall_sec:
                    raise RuntimeError(
                        f"ChatGPT đứng yên {stall_sec // 60} phút khi đang viết dở tại {step_label} -> không nhận bài viết dở."
                    )

            time.sleep(1.5)
            state = _cdp_eval_js(self.ws_url, poll_js, await_promise=False, timeout=6.0)
            if not isinstance(state, dict):
                none_poll_ticks += 1
                # Nếu văn bản đã nhận được rất đầy đủ (>= 5.000 ký tự) và tab đột ngột đơ DOM khi hoàn tất render GenUI
                if done_re is None and len(last_text) >= 5000 and none_poll_ticks >= 3:
                    return last_text
                continue
            none_poll_ticks = 0

            has_new_turn = bool(state.get("hasNewTurn"))
            is_streaming = bool(state.get("isStreaming"))
            curr_text = str(state.get("text") or "").strip()
            alert_text = str(state.get("alertText") or "").strip()
            curr_href = str(state.get("href") or "").strip()
            body_head = str(state.get("bodyHead") or "").strip()

            rl_detected = _detect_rate_limit_in_text(alert_text, 500) or (
                _detect_rate_limit_in_text(curr_text, 600) if not is_streaming else ""
            )
            is_auth_out = False
            if not rl_detected:
                if _is_login_page_url(curr_href):
                    rl_detected = f"Phiên đăng nhập ChatGPT đã hết hạn ({curr_href})"
                    is_auth_out = True
                elif alert_text and stps.is_account_or_project_expiry_error(alert_text)[0]:
                    rl_detected = alert_text[:180]
                    is_auth_out = stps.is_account_or_project_expiry_error(alert_text)[1] == "AUTH_EXPIRED"
                elif not has_new_turn and not is_streaming and stps.is_account_or_project_expiry_error(body_head)[1] in {"AUTH_EXPIRED", "PROJECT_INACCESSIBLE"}:
                    rl_detected = body_head[:180].replace("\n", " ")
                    is_auth_out = stps.is_account_or_project_expiry_error(body_head)[1] == "AUTH_EXPIRED"
            if is_auth_out:
                scp.write_profile_saved_login_state(self.cfg["profile_dir"], logged_in=False, reason=rl_detected)
                try:
                    self.close_session_tab(keep_open=False)
                except Exception:
                    pass
                with _STATE_LOCK:
                    has_other = bool(_ACTIVE_JOBS_BY_ACC.get(self.acc_id))
                if not has_other and not scp.is_manual_login_grace_active(self.acc_id):
                    close_account_chrome(self.acc_id, reason=rl_detected)
            if rl_detected:
                mark_account_rate_limited(
                    self.acc_id,
                    reason=f"ChatGPT báo giới hạn tại {step_label}: {rl_detected}",
                    cooldown_sec=ACCOUNT_LIMIT_COOLDOWN_SEC,
                )
                raise AccountRateLimitError(
                    self.acc_id,
                    f"Tài khoản {self.cfg['label']} bị giới hạn (Limit) tại {step_label}: {rl_detected}",
                )

            if has_new_turn and curr_text:
                started_responding = True
                if progress_cb:
                    progress_cb(step_label, len(curr_text))

                if curr_text != grow_text:
                    grow_text, grow_t = curr_text, time.time()
                elif (
                    done_re is not None
                    and is_streaming
                    and time.time() - grow_t >= 15
                    and done_re.search(curr_text)
                ):
                    # Đã có dấu kết thúc và đứng yên 15s dù trang vẫn báo đang viết -> ưu tiên bản Markdown gốc trên máy chủ
                    return _finished_reply_from_server() or curr_text

                if curr_text == last_text and not is_streaming:
                    stable_ticks += 1
                    # Khi nút Stop đã biến mất và văn bản đứng yên suốt 4.5 giây (3 nhịp) -> Thu hoạch Tầng 1 Backend API + Tầng 2 DOM!
                    if stable_ticks >= 3:
                        backend_md = self._harvest_latest_turn_from_backend_api()
                        if backend_md and len(backend_md) >= int(len(curr_text) * 0.85):
                            return backend_md
                        return curr_text
                else:
                    stable_ticks = 0
                    last_text = curr_text
            else:
                # Dự phòng Tầng 1: Nếu không còn streaming sau 12s mà DOM chưa hiện node mới, kiểm tra thẳng Backend API
                if not is_streaming and (time.time() - start_t) > 12:
                    backend_md = self._harvest_latest_turn_from_backend_api()
                    if backend_md and backend_md[:120].strip() != prev_backend_head and len(backend_md) > 80:
                        if progress_cb:
                            progress_cb(step_label, len(backend_md))
                        return backend_md

                # Nếu sau 25 giây vẫn chưa thấy phản hồi mới, kiểm tra xem nút Send còn đó không và bấm lại
                if not started_responding and not is_streaming and (time.time() - start_t) > 20:
                    _cdp_eval_js(
                        self.ws_url,
                        """
                        (() => {
                            const b = document.querySelector('button[type="submit"], [data-testid="send-button"], button[aria-label="Send" i]');
                            if (b && !b.disabled) b.click();
                        })()
                        """,
                        await_promise=False,
                        timeout=3.0,
                    )

        if last_text and done_re is not None:
            done_md = _finished_reply_from_server()
            if done_md:
                return done_md
            raise RuntimeError(
                f"Hết {timeout_sec // 60} phút mà ChatGPT chưa viết xong tại {step_label} -> không nhận bài viết dở."
            )
        if last_text:
            backend_md = self._harvest_latest_turn_from_backend_api()
            if backend_md and len(backend_md) >= int(len(last_text) * 0.85):
                return backend_md
            return last_text
        # Không phản hồi sau timeout_sec: chưa chắc là Limit (có thể mạng/tab đơ) -> chỉ nghỉ ngắn 5 phút rồi chuyển nick
        mark_account_rate_limited(
            self.acc_id,
            reason=f"Quá thời gian chờ ({timeout_sec}s) không phản hồi tại bước {step_label}",
            cooldown_sec=ACCOUNT_SOFT_COOLDOWN_SEC,
        )
        raise AccountRateLimitError(
            self.acc_id,
            f"Quá thời gian chờ ({timeout_sec}s) phản hồi từ ChatGPT trên {self.cfg['label']} tại bước {step_label} -> Nghỉ {self.cfg['label']} {ACCOUNT_SOFT_COOLDOWN_SEC // 60} phút và chuyển sang nick khác!",
            real_limit=False,
        )

    def generate_image_and_harvest_base64(
        self,
        prompt_text: str,
        step_label: str = "THUMBNAIL_GEN",
        timeout_sec: int = 300,
        progress_cb: Optional[Callable[[str, int], None]] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """
        Gửi lệnh tạo ảnh Thumbnail vào ChatGPT Web, chờ công cụ tạo ảnh (GPT-4o / DALL-E)
        vẽ xong ảnh thực tế và thu hoạch ảnh chất lượng gốc về dưới dạng Base64 PNG
        (kết hợp Tầng 1 Backend API asset_pointer + Tầng 2 DOM <img> / Canvas).
        """
        if not self.ws_url:
            if not self.open_session_tab(force_new_chat=True):
                raise RuntimeError(f"Không thể kết nối tới khung chat ChatGPT trên {self.cfg['label']}.")

        img_stamp = f"img_seen_{int(time.time() * 1000)}"
        # Đóng dấu toàn bộ ảnh và lượt trả lời cũ trước khi gửi lệnh tạo ảnh mới
        _cdp_eval_js(
            self.ws_url,
            f"""
            (() => {{
                const stamp = {json.dumps(img_stamp)};
                document.querySelectorAll('img').forEach(im => im.setAttribute('data-studio-img-seen', stamp));
                document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"], article[data-turn="assistant"], div[data-turn="assistant"]').forEach(n => n.setAttribute('data-studio-turn-seen', stamp));
                return true;
            }})()
            """,
            await_promise=False,
            timeout=4.0,
        )

        escaped_prompt_json = json.dumps(prompt_text, ensure_ascii=True)
        inject_js = f"""
        (async () => {{
            const text = {escaped_prompt_json};
            const findVisibleComposer = () => {{
                const all = Array.from(document.querySelectorAll(
                    '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [data-composer-markdown], div[role="textbox"][contenteditable="true"], main textarea'
                ));
                return all.find(c => {{
                    const r = c.getBoundingClientRect();
                    return r.width > 40 && r.height > 10 && !c.closest('[hidden],[inert],[aria-hidden="true"]');
                }}) || all.find(c => c.getBoundingClientRect().width > 0) || null;
            }};
            const el = findVisibleComposer();
            if (!el) return {{ ok: false, err: 'NO_PROMPT_BOX' }};
            const formScope = el.closest('form') || document;
            formScope.querySelectorAll('button[aria-label="Remove pasted text attachment"]').forEach(b => b.click());
            el.focus();
            if (el.tagName === 'TEXTAREA') {{
                const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
                nativeSetter.call(el, text);
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                await new Promise(r => setTimeout(r, 120));
            }} else {{
                if ((el.innerText || '').trim().length > 0) {{
                    const sel = window.getSelection();
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    sel.removeAllRanges();
                    sel.addRange(range);
                    document.execCommand('delete', false, null);
                    await new Promise(r => setTimeout(r, 80));
                }}
                const dt = new DataTransfer();
                dt.setData('text/plain', text);
                el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }}));
                await new Promise(r => setTimeout(r, 100));
            }}

            let sentConfirmed = false;
            for (let s = 0; s < 25; s++) {{
                await new Promise(r => setTimeout(r, 320));
                const curBox = findVisibleComposer();
                const curScope = (curBox && curBox.closest('form')) || formScope || document;
                const stopNow = curScope.querySelector('[data-testid="stop-button"], button[aria-label="Stop"], button[aria-label*="Stop" i], button[aria-label*="Stop streaming" i]')
                    || document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop streaming" i]');
                const curTextLen = curBox ? ((curBox.tagName === 'TEXTAREA' ? curBox.value : curBox.innerText) || '').trim().length : 0;
                if (stopNow || (s > 0 && curTextLen === 0)) {{
                    sentConfirmed = true;
                    break;
                }}
                const sendBtn = curScope.querySelector('button[data-testid="send-button"], button[data-testid="fruitjuice-send-button"], button[aria-label="Send"], button[aria-label*="Send" i], button[type="submit"]');
                if (sendBtn && !sendBtn.disabled) {{
                    sendBtn.click();
                }} else if (s >= 6 && curBox) {{
                    curBox.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }}));
                }}
            }}
            return {{ ok: sentConfirmed }};
        }})()
        """
        inj_res = _cdp_eval_js(self.ws_url, inject_js, await_promise=True, timeout=35.0)
        if not isinstance(inj_res, dict) or not inj_res.get("ok"):
            return {"success": False, "error": f"Không thể gửi lệnh tạo ảnh: {inj_res}"}

        start_t = time.time()
        idle_after_stream_ticks = 0

        poll_img_js = f"""
        (() => {{
            const stamp = {json.dumps(img_stamp)};
            const turnStates = Array.from(document.querySelectorAll('[data-talvt-turn-state]')).map(e => e.getAttribute('data-talvt-turn-state'));
            const hasIncompleteTurn = turnStates.some(s => s && s !== 'complete');
            const stopBtn = document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .result-streaming');
            const bodyTxt = (document.body ? document.body.innerText : '').slice(-1500).toLowerCase();
            const isCreatingImgText = bodyTxt.includes('creating image') || bodyTxt.includes('đang tạo hình ảnh') || bodyTxt.includes('generating image');
            const isStreaming = Boolean(stopBtn || hasIncompleteTurn);

            const allImgs = Array.from(document.querySelectorAll('main img, article img, [data-message-author-role="assistant"] img'));
            const newImgs = allImgs.filter(im => {{
                if (im.getAttribute('data-studio-img-seen') === stamp) return false;
                const alt = (im.getAttribute('alt') || '').toLowerCase();
                if (alt.includes('user') || alt.includes('profile') || alt.includes('avatar')) return false;
                const nw = im.naturalWidth || 0;
                const nh = im.naturalHeight || 0;
                const src = im.currentSrc || im.src || '';
                return im.complete && nw >= 350 && nh >= 200 && src.length > 10;
            }});

            if (newImgs.length > 0) {{
                try {{ newImgs[newImgs.length - 1].scrollIntoView({{ block: 'center' }}); }} catch (e) {{}}
            }}

            let latestText = '';
            const turns = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
            const newTurns = turns.filter(n => n.getAttribute('data-studio-turn-seen') !== stamp);
            if (newTurns.length > 0) {{
                latestText = newTurns.map(n => (n.innerText || '').trim()).join('\\n').trim();
            }}
            let alertText = '';
            try {{
                const alertNodes = Array.from(document.querySelectorAll('[role="alert"], .toast-root, [data-testid*="limit"], [data-testid*="rate"], [class*="rate-limit"]'));
                if (alertNodes.length > 0) {{
                    alertText = alertNodes.map(a => (a.innerText || '').trim()).filter(Boolean).join(' | ').slice(0, 400);
                }}
            }} catch (e) {{}}

            return {{
                isStreaming: isStreaming,
                isCreatingImgText: isCreatingImgText,
                newImgCount: newImgs.length,
                latestText: latestText,
                alertText: alertText
            }};
        }})()
        """

        harvest_img_js = f"""
        (async () => {{
            const stamp = {json.dumps(img_stamp)};
            const blobToDataUrl = (blob) => new Promise((resolve) => {{
                const reader = new FileReader();
                reader.onloadend = () => resolve(reader.result || '');
                reader.onerror = () => resolve('');
                reader.readAsDataURL(blob);
            }});

            // Tầng 1: Thu hoạch trực tiếp từ thẻ <img> đã tải xong trên giao diện
            const allImgs = Array.from(document.querySelectorAll('main img, article img, [data-message-author-role="assistant"] img'));
            const newImgs = allImgs.filter(im => {{
                if (im.getAttribute('data-studio-img-seen') === stamp) return false;
                const alt = (im.getAttribute('alt') || '').toLowerCase();
                if (alt.includes('user') || alt.includes('profile') || alt.includes('avatar')) return false;
                const nw = im.naturalWidth || 0;
                const nh = im.naturalHeight || 0;
                return im.complete && nw >= 350 && nh >= 200;
            }});

            if (newImgs.length > 0) {{
                const targetImg = newImgs[newImgs.length - 1];
                const src = targetImg.currentSrc || targetImg.src || '';
                const nw = targetImg.naturalWidth || 1024;
                const nh = targetImg.naturalHeight || 1024;
                try {{
                    const r = await fetch(src, {{ credentials: 'include' }});
                    if (r.ok) {{
                        const b = await r.blob();
                        if (b && b.size > 15000) {{
                            const dUrl = await blobToDataUrl(b);
                            if (dUrl && dUrl.includes('base64,')) {{
                                return {{ ok: true, b64: dUrl.split('base64,')[1], width: nw, height: nh, source: 'dom_fetch' }};
                            }}
                        }}
                    }}
                }} catch (e) {{}}
                try {{
                    const canvas = document.createElement('canvas');
                    canvas.width = nw;
                    canvas.height = nh;
                    const ctx = canvas.getContext('2d');
                    ctx.drawImage(targetImg, 0, 0);
                    const dUrl = canvas.toDataURL('image/png');
                    if (dUrl && dUrl.includes('base64,')) {{
                        return {{ ok: true, b64: dUrl.split('base64,')[1], width: nw, height: nh, source: 'dom_canvas' }};
                    }}
                }} catch (e) {{}}
            }}

            // Tầng 2: Thu hoạch từ Backend API (/backend-api/conversation/ -> asset_pointer -> /backend-api/files/download/)
            try {{
                const mUrl = window.location.pathname.match(/\\/c\\/([0-9a-fA-F\\-]{{16,}})/);
                if (mUrl && mUrl[1]) {{
                    const convId = mUrl[1];
                    if (!window.__studioAccessToken) {{
                        const sr = await fetch('/api/auth/session', {{ credentials: 'include' }});
                        if (sr.ok) {{
                            const sd = await sr.json();
                            if (sd && sd.accessToken) window.__studioAccessToken = sd.accessToken;
                        }}
                    }}
                    if (window.__studioAccessToken) {{
                        const cr = await fetch('/backend-api/conversation/' + convId, {{
                            credentials: 'include',
                            headers: {{ 'Authorization': 'Bearer ' + window.__studioAccessToken, 'Accept': 'application/json' }}
                        }});
                        if (cr.ok) {{
                            const conv = await cr.json();
                            const mapping = conv.mapping || {{}};
                            let cur = conv.current_node;
                            const seen = new Set();
                            let foundPointer = '';
                            let w = 1536, h = 1024;
                            while (cur && !seen.has(cur) && mapping[cur]) {{
                                seen.add(cur);
                                const msg = mapping[cur].message;
                                if (msg && msg.content && Array.isArray(msg.content.parts)) {{
                                    for (const pt of msg.content.parts) {{
                                        if (pt && typeof pt === 'object' && pt.asset_pointer) {{
                                            foundPointer = pt.asset_pointer;
                                            w = pt.width || w;
                                            h = pt.height || h;
                                            break;
                                        }}
                                    }}
                                }}
                                if (foundPointer) break;
                                cur = mapping[cur].parent;
                            }}
                            if (foundPointer) {{
                                const fileId = foundPointer.replace('sediment://', '').replace('file-service://', '').trim();
                                const dlResp = await fetch('/backend-api/files/download/' + fileId + '?inline=false', {{
                                    credentials: 'include',
                                    headers: {{ 'Authorization': 'Bearer ' + window.__studioAccessToken }}
                                }});
                                if (dlResp.ok) {{
                                    const dlJson = await dlResp.json();
                                    const dlUrl = dlJson.download_url || '';
                                    if (dlUrl) {{
                                        const imgResp = await fetch(dlUrl);
                                        if (imgResp.ok) {{
                                            const b = await imgResp.blob();
                                            const dUrl = await blobToDataUrl(b);
                                            if (dUrl && dUrl.includes('base64,')) {{
                                                return {{ ok: true, b64: dUrl.split('base64,')[1], width: w, height: h, source: 'backend_api' }};
                                            }}
                                        }}
                                    }}
                                }}
                            }}
                        }}
                    }}
                }}
            }} catch (e) {{}}

            return {{ ok: false }};
        }})()
        """

        while time.time() - start_t < timeout_sec:
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng tiến trình theo yêu cầu người dùng.")

            time.sleep(2.5)
            elapsed = int(time.time() - start_t)
            st = _cdp_eval_js(self.ws_url, poll_img_js, await_promise=False, timeout=6.0)
            if not isinstance(st, dict):
                continue

            is_streaming = bool(st.get("isStreaming"))
            new_img_count = int(st.get("newImgCount") or 0)
            latest_text = str(st.get("latestText") or "").strip()
            alert_text = str(st.get("alertText") or "").strip()

            rl_img = _detect_rate_limit_in_text(alert_text, 500) or (
                _detect_rate_limit_in_text(latest_text, 700) if not is_streaming else ""
            )
            if rl_img:
                mark_account_rate_limited(
                    self.acc_id,
                    reason=f"Giới hạn tạo ảnh Thumbnail ({step_label}): {rl_img}",
                    cooldown_sec=ACCOUNT_LIMIT_COOLDOWN_SEC,
                )
                return {
                    "success": False,
                    "rate_limited": True,
                    "acc_id": self.acc_id,
                    "error": f"Tài khoản {self.cfg['label']} bị giới hạn (Limit) tạo ảnh: {rl_img}",
                    "assistant_text": latest_text,
                }

            if progress_cb:
                progress_cb(step_label, elapsed)

            if new_img_count > 0 and not is_streaming:
                # Chờ thêm 1.5s để ảnh render hoàn chỉnh độ phân giải cao nhất
                time.sleep(1.5)
                harv = _cdp_eval_js(self.ws_url, harvest_img_js, await_promise=True, timeout=25.0)
                if isinstance(harv, dict) and harv.get("ok") and harv.get("b64"):
                    return {
                        "success": True,
                        "b64_data": harv["b64"],
                        "width": int(harv.get("width") or 1024),
                        "height": int(harv.get("height") or 1024),
                        "source": harv.get("source", "dom"),
                        "assistant_text": latest_text,
                    }

            if not is_streaming and elapsed > 18:
                idle_after_stream_ticks += 1
                if idle_after_stream_ticks >= 4:
                    harv = _cdp_eval_js(self.ws_url, harvest_img_js, await_promise=True, timeout=25.0)
                    if isinstance(harv, dict) and harv.get("ok") and harv.get("b64"):
                        return {
                            "success": True,
                            "b64_data": harv["b64"],
                            "width": int(harv.get("width") or 1024),
                            "height": int(harv.get("height") or 1024),
                            "source": harv.get("source", "api"),
                            "assistant_text": latest_text,
                        }
                    if idle_after_stream_ticks >= 8 and latest_text:
                        return {
                            "success": False,
                            "acc_id": self.acc_id,
                            "error": f"ChatGPT trả lời văn bản nhưng chưa xuất ảnh: {latest_text[:150]}",
                            "assistant_text": latest_text,
                        }
            else:
                idle_after_stream_ticks = 0

        return {
            "success": False,
            "acc_id": self.acc_id,
            "timeout": True,
            "error": f"Quá thời gian chờ tạo ảnh ({timeout_sec}s) tại bước {step_label}.",
        }

    def create_project_only_on_chatgpt(
        self,
        project_name: str,
        should_stop_cb: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """
        Tự động tạo 1 Project mới trên ChatGPT Web với chế độ Memory BẮT BUỘC là `Project-only`.
        Nếu không tìm thấy hoặc không xác nhận chọn được `Project-only`, sẽ hủy hộp thoại và ném RuntimeError
        (không bao giờ tạo lộn sang Project Default).
        """
        if not self.ws_url or not self.tab_id:
            if not self.open_session_tab(force_new_chat=True, lock_thinking_medium=False):
                raise RuntimeError(f"Không mở được tab Chrome cho {self.cfg['label']} để tạo Project mới.")

        proj_create_lock = _ACC_PROJECT_CREATE_LOCKS.setdefault(self.acc_id, threading.Lock())
        port_ui_lock = _PORT_UI_ACTIVE_LOCKS.setdefault(str(self.port), threading.Lock())
        created_url = ""
        created_pid = ""

        # Chỉ 1 tab trên cùng tài khoản/port được phép active & bấm chuột tạo Project-only tại 1 thời điểm (~4-6s)
        with proj_create_lock, port_ui_lock:
            # Đưa tab về trang chủ ChatGPT sạch để mở sidebar + Add new project an toàn
            _cdp_navigate(self.ws_url, _fresh_guard_url(), timeout=3.5)
            time.sleep(1.2)
            _install_chatgpt_tab_protection_js(self.ws_url)

            # Kiểm tra trang load xong & đã đăng nhập
            login_chk = False
            for _ in range(20):
                if should_stop_cb and should_stop_cb():
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng khi chuẩn bị tạo Project-only.")
                login_chk = _cdp_eval_js(
                    self.ws_url,
                    f"(document.readyState === 'complete') && Boolean(document.querySelector('{COMPOSER_SELECTOR}') || document.querySelector('nav'))",
                    await_promise=False,
                    timeout=3.0,
                )
                if login_chk:
                    break
                time.sleep(0.5)

            if not login_chk:
                raise RuntimeError(f"[{self.cfg['label']}] Trang chủ ChatGPT chưa sẵn sàng hoặc chưa đăng nhập để tạo Project-only.")

            # Đóng modal sót lại nếu có
            has_stray_dlg = _cdp_eval_js(self.ws_url, "Boolean(document.querySelector('[role=\"dialog\"]'))", await_promise=False, timeout=2.0)
            if has_stray_dlg:
                _cdp_press_escape(self.ws_url)
                time.sleep(0.35)

            # Đảm bảo ngăn sidebar Home đã mở (không ở trạng thái inert / data-sidebar-collapsed)
            js_is_sidebar_collapsed = r"""
            (() => {
                const sc = document.querySelector('[data-slate-sidebar-content]');
                if (sc && (sc.hasAttribute('inert') || sc.hasAttribute('data-sidebar-collapsed'))) return true;
                const homeBtn = document.querySelector('button[data-sidebar-destination="builtin:home"]');
                if (homeBtn && homeBtn.getAttribute('aria-expanded') === 'false') return true;
                return false;
            })()
            """

            js_open_sidebar_target = r"""
            (() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 4 && r.height > 4;
                };
                const homeBtn = document.querySelector('button[data-sidebar-destination="builtin:home"]');
                if (homeBtn && isVisible(homeBtn) && homeBtn.getAttribute('aria-expanded') !== 'true') {
                    const r = homeBtn.getBoundingClientRect();
                    return { found: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: 'Home' };
                }
                const sb = document.querySelector('[data-testid="open-sidebar-button"], button[aria-label*="Open sidebar" i], button[aria-label*="Mở thanh bên" i]');
                if (!isVisible(sb)) return { found: false };
                const r = sb.getBoundingClientRect();
                return { found: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: sb.getAttribute('aria-label') || 'sidebar' };
            })()
            """

            if _cdp_eval_js(self.ws_url, js_is_sidebar_collapsed, await_promise=False, timeout=3.0):
                _cdp_real_click_target(self.ws_url, js_open_sidebar_target, timeout=4.0)
                time.sleep(0.85)

            js_hover_projects_row = r"""
            (() => {
                const b = document.querySelector('button[aria-label="Add new project"], button[data-app-action-sidebar-project-create]');
                if (!b || b.closest('[inert]') || b.closest('[data-sidebar-collapsed]')) return { found: false };
                try { b.scrollIntoView({ block: 'center', inline: 'center' }); } catch (e) {}
                const br = b.getBoundingClientRect();
                const row = b.closest('section') || b.parentElement?.parentElement?.parentElement?.parentElement;
                const rr = row ? row.getBoundingClientRect() : br;
                if (rr.width <= 4 && br.width <= 4) return { found: false };
                return {
                    found: true,
                    x: Math.max(60, rr.left + 80),
                    y: (br.height > 2 ? br.top : rr.top) + 10,
                };
            })()
            """

            js_find_add_project_btn = r"""
            (() => {
                const isVisible = (el) => {
                    if (!el || el.closest('[inert]') || el.closest('[data-sidebar-collapsed]')) return false;
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 4 && r.height > 4;
                };
                const isPointerClickable = (el) => {
                    let p = el;
                    for (let i = 0; i < 6 && p; i++) {
                        const st = window.getComputedStyle(p);
                        if (st.pointerEvents === 'none' || st.opacity === '0') return false;
                        p = p.parentElement;
                    }
                    return true;
                };
                const direct = document.querySelector('button[aria-label="Add new project"], button[data-app-action-sidebar-project-create], [data-testid="new-project-button"], [data-testid="create-project-button"]');
                let picked = (isVisible(direct) && isPointerClickable(direct)) ? direct : null;
                if (!picked) {
                    const els = Array.from(document.querySelectorAll('nav button, nav a, nav [role="button"], aside button, aside [role="button"], button, [role="button"]'));
                    for (const el of els) {
                        if (!isVisible(el) || !isPointerClickable(el)) continue;
                        const txt = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
                        const aria = (el.getAttribute('aria-label') || '').trim().toLowerCase();
                        const tid = (el.getAttribute('data-testid') || '').trim().toLowerCase();
                        const hasAct = el.hasAttribute('data-app-action-sidebar-project-create');
                        if (
                            hasAct ||
                            aria === 'add new project' || aria === 'new project' || aria.includes('add new project') || aria.includes('new project') ||
                            txt === 'new project' || txt === '+ new project' || txt === 'dự án mới' ||
                            tid.includes('new-project') || tid.includes('create-project')
                        ) {
                            picked = el;
                            break;
                        }
                    }
                }
                if (!picked) return { found: false, error: 'Không tìm thấy nút "Add new project" / "New project" trên thanh bên ChatGPT.' };
                try { picked.scrollIntoView({ block: 'center', inline: 'center' }); } catch (e) {}
                const r = picked.getBoundingClientRect();
                return {
                    found: true,
                    x: r.left + Math.max(2, r.width / 2),
                    y: r.top + Math.max(2, r.height / 2),
                    label: (picked.getAttribute('aria-label') || picked.innerText || 'add_new_project').trim(),
                };
            })()
            """

            click_add_res: Dict[str, Any] = {"found": False, "clicked": False}
            for _ in range(10):
                if should_stop_cb and should_stop_cb():
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng khi tìm nút Add new project.")
                if _cdp_eval_js(self.ws_url, js_is_sidebar_collapsed, await_promise=False, timeout=2.5):
                    _cdp_real_click_target(self.ws_url, js_open_sidebar_target, timeout=4.0)
                    time.sleep(0.75)
                click_add_res = _cdp_real_click_target(
                    self.ws_url,
                    js_find_add_project_btn,
                    timeout=5.0,
                    hover_target_js=js_hover_projects_row,
                )
                if click_add_res.get("found") and click_add_res.get("clicked"):
                    break
                time.sleep(0.45)

            if not (click_add_res.get("found") and click_add_res.get("clicked")):
                err = click_add_res.get("error") or 'Không tìm thấy nút "Add new project" / "New project" trên thanh bên ChatGPT.'
                raise RuntimeError(f"[{self.cfg['label']}] {err}")

            # Chờ hộp thoại [role="dialog"] hiện ra (nếu chưa hiện sau 2.5s thì hover+click CDP lại 1 lần)
            dlg_opened = False
            for retry_open in range(2):
                for _ in range(10):
                    if should_stop_cb and should_stop_cb():
                        raise RuntimeError("Đã dừng theo yêu cầu người dùng khi mở hộp thoại Create project.")
                    dlg_opened = bool(
                        _cdp_eval_js(
                            self.ws_url,
                            "(() => { const d = document.querySelector('[role=\"dialog\"]'); if (!d) return false; const r = d.getBoundingClientRect(); return r.width > 50 && r.height > 50; })()",
                            await_promise=False,
                            timeout=2.5,
                        )
                    )
                    if dlg_opened:
                        break
                    time.sleep(0.25)
                if dlg_opened or retry_open == 1:
                    break
                _cdp_real_click_target(
                    self.ws_url,
                    js_find_add_project_btn,
                    timeout=4.0,
                    hover_target_js=js_hover_projects_row,
                )

            if not dlg_opened:
                raise RuntimeError(f"[{self.cfg['label']}] Đã bấm '{click_add_res.get('label', 'Add new project')}' nhưng hộp thoại Create project không mở.")

            # 1. Điền tên Project vào input trong [role="dialog"]
            proj_name_js = json.dumps(str(project_name or "New Script Project"))
            js_fill_project_name = f"""
            (() => {{
                const dlg = document.querySelector('[role="dialog"]');
                if (!dlg) return {{ ok: false, error: 'Mất hộp thoại tạo Project.' }};
                const nameInput = dlg.querySelector('input[placeholder*="Project" i], input[placeholder*="Copenhagen" i], input[type="text"], input:not([type]), textarea');
                if (!nameInput) return {{ ok: false, error: 'Không tìm thấy ô nhập tên Project trong hộp thoại.' }};
                nameInput.focus();
                const proto = nameInput.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
                const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                if (setter) setter.call(nameInput, {proj_name_js});
                else nameInput.value = {proj_name_js};
                nameInput.dispatchEvent(new Event('input', {{ bubbles: true }}));
                nameInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
                return {{ ok: true, value: nameInput.value || '' }};
            }})()
            """
            fill_res = _cdp_eval_js(self.ws_url, js_fill_project_name, await_promise=False, timeout=4.0)
            if not isinstance(fill_res, dict) or not fill_res.get("ok"):
                _cdp_press_escape(self.ws_url)
                err = fill_res.get("error") if isinstance(fill_res, dict) else "Không điền được tên Project."
                raise RuntimeError(f"[{self.cfg['label']}] {err}")
            time.sleep(0.2)

            # 2. Kiểm tra xem hộp thoại đã chọn sẵn Project-only hay cần bấm menu Default memory -> Project-only memory
            js_check_memory_state = r"""
            (() => {
                const dlg = document.querySelector('[role="dialog"]');
                if (!dlg) return { dialog_open: false, is_project_only: false };
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 4 && r.height > 4;
                };
                const btns = Array.from(dlg.querySelectorAll('button, [role="combobox"]')).filter(isVisible);
                const btnTexts = btns.map(b => (b.innerText || b.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase());
                const radios = Array.from(dlg.querySelectorAll('[role="radio"], input[type="radio"]')).filter(isVisible);
                const checkedPoRadio = radios.some(r => {
                    const checked = r.getAttribute('aria-checked') === 'true' || r.getAttribute('data-state') === 'checked' || Boolean(r.checked);
                    const labelTxt = (r.closest('label')?.innerText || r.innerText || '').toLowerCase();
                    return checked && (labelTxt.includes('project-only') || labelTxt.includes('project only') || labelTxt.includes('chỉ trong dự án'));
                });
                const hasPoButton = btnTexts.some(t => t.includes('project-only') || t.includes('project only') || t.includes('chỉ trong dự án'));
                const hasDefaultButton = btnTexts.some(t => t.includes('default memory') || t === 'default');
                return {
                    dialog_open: true,
                    is_project_only: Boolean((hasPoButton || checkedPoRadio) && !hasDefaultButton),
                    btn_texts: btnTexts,
                };
            })()
            """

            mem_state = _cdp_eval_js(self.ws_url, js_check_memory_state, await_promise=False, timeout=3.0) or {}
            if not mem_state.get("is_project_only"):
                # Tìm và bấm bằng chuột thật vào nút mở menu Memory ("Default memory" / "More options" / dropdown combobox)
                js_find_memory_trigger = r"""
                (() => {
                    const dlg = document.querySelector('[role="dialog"]');
                    if (!dlg) return { found: false, error: 'Mất hộp thoại tạo Project.' };
                    const isVisible = (el) => {
                        if (!el) return false;
                        const st = window.getComputedStyle(el);
                        if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                        const r = el.getBoundingClientRect();
                        return r.width > 4 && r.height > 4;
                    };
                    const cands = Array.from(dlg.querySelectorAll('button, [role="combobox"], [role="button"]')).filter(isVisible);
                    let trigger = null;
                    for (const b of cands) {
                        const t = (b.innerText || b.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
                        const aria = (b.getAttribute('aria-label') || '').trim().toLowerCase();
                        if (t === 'create project' || t === 'create' || t === 'cancel' || t === 'close' || t === 'tạo dự án' || t === 'hủy' || aria.includes('close')) {
                            continue;
                        }
                        if (
                            t.includes('default memory') || t.includes('memory') || t === 'default' ||
                            t.includes('more option') || t.includes('advanced') ||
                            b.getAttribute('aria-haspopup') === 'menu' || b.getAttribute('aria-haspopup') === 'listbox'
                        ) {
                            trigger = b;
                            break;
                        }
                    }
                    if (!trigger) return { found: false, error: 'Không tìm thấy nút chọn Memory ("Default memory") trong hộp thoại Create project.' };
                    try { trigger.scrollIntoView({ block: 'center', inline: 'center' }); } catch (e) {}
                    const r = trigger.getBoundingClientRect();
                    return {
                        found: true,
                        x: r.left + Math.max(2, r.width / 2),
                        y: r.top + Math.max(2, r.height / 2),
                        label: (trigger.innerText || trigger.getAttribute('aria-label') || 'memory_trigger').trim(),
                    };
                })()
                """
                trig_res = _cdp_real_click_target(self.ws_url, js_find_memory_trigger, timeout=5.0)
                if not (trig_res.get("found") and trig_res.get("clicked")):
                    _cdp_press_escape(self.ws_url)
                    raise RuntimeError(
                        f"[{self.cfg['label']}] {trig_res.get('error') or 'Không bấm được nút chọn Memory trong hộp thoại Create project.'}"
                    )

                # Chờ menu xổ xuống và bấm chuột thật vào "Project-only memory"
                js_find_project_only_item = r"""
                (() => {
                    const isVisible = (el) => {
                        if (!el) return false;
                        const st = window.getComputedStyle(el);
                        if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                        const r = el.getBoundingClientRect();
                        return r.width > 4 && r.height > 4;
                    };
                    const roots = [
                        ...Array.from(document.querySelectorAll('[role="menu"], [role="listbox"], [data-radix-popper-content-wrapper], [role="radiogroup"]')),
                        document.querySelector('[role="dialog"]'),
                    ].filter(Boolean);
                    for (const root of roots) {
                        const items = Array.from(root.querySelectorAll('[role="menuitemradio"], [role="option"], [role="radio"], button, label'));
                        for (const el of items) {
                            if (!isVisible(el)) continue;
                            const txt = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
                            if (txt.includes('project-only') || txt.includes('project only') || txt.includes('chỉ trong dự án')) {
                                try { el.scrollIntoView({ block: 'center', inline: 'center' }); } catch (e) {}
                                const r = el.getBoundingClientRect();
                                return {
                                    found: true,
                                    x: r.left + Math.max(2, r.width / 2),
                                    y: r.top + Math.max(2, r.height / 2),
                                    label: txt.slice(0, 80),
                                };
                            }
                        }
                    }
                    return { found: false, error: 'Không tìm thấy mục "Project-only memory" sau khi mở menu Memory.' };
                })()
                """
                po_click_res: Dict[str, Any] = {"found": False, "clicked": False}
                for _ in range(10):
                    time.sleep(0.25)
                    po_click_res = _cdp_real_click_target(self.ws_url, js_find_project_only_item, timeout=4.0)
                    if po_click_res.get("found") and po_click_res.get("clicked"):
                        break

                if not (po_click_res.get("found") and po_click_res.get("clicked")):
                    _cdp_press_escape(self.ws_url)
                    time.sleep(0.2)
                    _cdp_press_escape(self.ws_url)
                    raise RuntimeError(
                        f"[{self.cfg['label']}] {po_click_res.get('error') or 'Không chọn được Project-only memory -> Hủy để tránh tạo nhầm Default memory.'}"
                    )

            # Xác nhận chắc chắn hộp thoại đã chuyển thành "Project-only" trước khi bấm Create project
            verified_po = False
            last_btn_texts: List[str] = []
            for _ in range(10):
                time.sleep(0.22)
                mem_after = _cdp_eval_js(self.ws_url, js_check_memory_state, await_promise=False, timeout=2.5) or {}
                last_btn_texts = list(mem_after.get("btn_texts") or [])
                if mem_after.get("is_project_only"):
                    verified_po = True
                    break

            if not verified_po:
                _cdp_press_escape(self.ws_url)
                raise RuntimeError(
                    f"[{self.cfg['label']}] Đã bấm Project-only memory nhưng nút trong hộp thoại vẫn chưa chuyển ({last_btn_texts}) -> Hủy để không tạo nhầm Default."
                )

            # 3. Bấm chuột thật vào nút "Create project"
            js_find_create_btn = r"""
            (() => {
                const dlg = document.querySelector('[role="dialog"]');
                if (!dlg) return { found: false, error: 'Mất hộp thoại tạo Project.' };
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 4 && r.height > 4;
                };
                const btns = Array.from(dlg.querySelectorAll('button')).filter(b => isVisible(b) && !b.disabled);
                for (const b of btns) {
                    const t = (b.innerText || b.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
                    if (t === 'create project' || t === 'create' || t === 'tạo dự án' || t === 'tạo') {
                        try { b.scrollIntoView({ block: 'center', inline: 'center' }); } catch (e) {}
                        const r = b.getBoundingClientRect();
                        return {
                            found: true,
                            x: r.left + Math.max(2, r.width / 2),
                            y: r.top + Math.max(2, r.height / 2),
                            label: t,
                        };
                    }
                }
                return { found: false, error: 'Nút "Create project" chưa sẵn sàng hoặc đang bị khóa.' };
            })()
            """
            create_res: Dict[str, Any] = {"found": False, "clicked": False}
            for _ in range(8):
                create_res = _cdp_real_click_target(self.ws_url, js_find_create_btn, timeout=4.0)
                if create_res.get("found") and create_res.get("clicked"):
                    break
                time.sleep(0.25)

            if not (create_res.get("found") and create_res.get("clicked")):
                _cdp_press_escape(self.ws_url)
                raise RuntimeError(
                    f"[{self.cfg['label']}] {create_res.get('error') or 'Không bấm được nút Create project.'}"
                )

            # Chờ điều hướng vào URL /g/g-p-.../project và ô chat sẵn sàng
            for poll_i in range(44):
                if should_stop_cb and should_stop_cb():
                    raise RuntimeError("Đã dừng khi chờ ChatGPT điều hướng vào Project-only mới.")
                time.sleep(0.5)
                probe = _cdp_eval_js(
                    self.ws_url,
                    f"({{ href: window.location.href || '', path: window.location.pathname || '', dlg: Boolean(document.querySelector('[role=\"dialog\"]')), ready: Boolean(document.querySelector('{COMPOSER_SELECTOR}')) }})",
                    await_promise=False,
                    timeout=3.0,
                )
                if isinstance(probe, dict):
                    href = str(probe.get("href") or "")
                    m = re.search(r"/g/(g-p-[A-Za-z0-9_-]+)", href) or re.search(r"/g/([A-Za-z0-9_-]+)/project", href)
                    if m:
                        created_pid = m.group(1)
                        created_url = f"https://chatgpt.com/g/{created_pid}/project"
                        if probe.get("ready"):
                            break
                    elif poll_i == 4 and probe.get("dlg"):
                        # Phòng trường hợp click đầu tiên chỉ blur field tên
                        _cdp_real_click_target(self.ws_url, js_find_create_btn, timeout=3.0)

        if not created_pid or not created_url:
            raise RuntimeError(
                f"[{self.cfg['label']}] Đã bấm Create project nhưng sau 22s chưa thấy URL /g/g-p-.../project."
            )

        self.set_project_url(created_url)
        # Tải lại sạch đúng URL Project vừa tạo để xóa hẳn composer ẩn (0x0) của trang chủ SPA cũ
        _cdp_navigate(self.ws_url, _project_guard_url(created_url), timeout=3.5)
        time.sleep(1.0)
        _install_chatgpt_tab_protection_js(self.ws_url)
        for _w_hyd in range(16):
            if should_stop_cb and should_stop_cb():
                break
            if _cdp_eval_js(self.ws_url, _VISIBLE_COMPOSER_CHECK_JS, await_promise=False, timeout=2.5):
                break
            time.sleep(0.5)
        try:
            self.ensure_thinking_effort_medium()
        except Exception:
            pass
        log_info(
            f"[{self.project_id}] Đã tự động tạo ChatGPT Project-Only '{project_name}': {created_url} ({self.cfg['label']})",
            category="CHROME",
            project_id=self.project_id,
        )
        return {
            "cg_project_id": created_pid,
            "project_url": created_url,
            "name": str(project_name or created_pid),
            "memory_mode": "project-only",
        }


    @staticmethod
    def _prepare_ref_image_signature(
        reference_image_b64: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        if not reference_image_b64 or len(reference_image_b64) < 100:
            return None
        try:
            import base64
            import hashlib
            import io

            import numpy as np
            from PIL import Image

            raw = base64.b64decode(reference_image_b64)
            sha256_hex = hashlib.sha256(raw).hexdigest()
            with Image.open(io.BytesIO(raw)) as im:
                size = im.size
                arr64 = np.asarray(
                    im.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR),
                    dtype=np.float32,
                )
            return {"sha256": sha256_hex, "size": size, "arr64": arr64}
        except Exception:
            return None

    @staticmethod
    def _validate_harvested_image_b64(
        b64_data: str,
        ref_sig: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """
        Kiểm tra ảnh Base64 vừa thu từ ChatGPT Web trước khi chấp nhận:
        1. Phải là ảnh thật hợp lệ (KHÔNG phải ảnh loading placeholder 4 khối xanh nền đen hoặc khung đen trống).
        2. Nếu có ảnh tham chiếu gửi kèm -> tuyệt đối KHÔNG được trùng / thu nhầm chính ảnh tham chiếu vừa upload.
        """
        if not b64_data:
            return False, "EMPTY_B64"
        try:
            import base64
            import hashlib
            import io

            import numpy as np
            from PIL import Image

            from channels.padre_mx.backend.green_plate_utils import is_chatgpt_placeholder_image_bytes

            raw = base64.b64decode(b64_data)
            is_ph, ph_reason = is_chatgpt_placeholder_image_bytes(raw)
            if is_ph:
                return False, ph_reason

            if ref_sig:
                if hashlib.sha256(raw).hexdigest() == ref_sig["sha256"]:
                    return False, "SAME_SHA_AS_REFERENCE_IMAGE"
                with Image.open(io.BytesIO(raw)) as im:
                    cw, ch = im.size
                    rw, rh = ref_sig["size"]
                    cand_ratio = cw / max(1, ch)
                    ref_ratio = rw / max(1, rh)
                    if abs(cand_ratio - ref_ratio) < 0.05:
                        arr64 = np.asarray(
                            im.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR),
                            dtype=np.float32,
                        )
                        mad = float(np.mean(np.abs(arr64 - ref_sig["arr64"])))
                        if mad < 12.0:
                            return (
                                False,
                                f"ECHOED_REFERENCE_IMAGE (mad={mad:.2f}, size={cw}x{ch})",
                            )
            return True, ""
        except Exception as exc:
            return False, f"INVALID_IMAGE ({exc})"

    def generate_image_and_harvest_base64(
        self,
        prompt_text: str,
        step_label: str = "THUMBNAIL_GEN",
        timeout_sec: int = 300,
        progress_cb: Optional[Callable[[str, int], None]] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
        reference_image_b64: Optional[str] = None,
        reference_image_name: str = "character_reference.png",
    ) -> Dict[str, Any]:
        """
        Gửi lệnh tạo ảnh Thumbnail (hoặc kèm ảnh tham chiếu `reference_image_b64`) vào ChatGPT Web,
        chờ công cụ tạo ảnh (GPT-4o / DALL-E) vẽ xong ảnh thực tế và thu hoạch ảnh chất lượng gốc về dưới dạng Base64 PNG
        (ưu tiên Tầng 1 Backend API asset_pointer + fallback Tầng 2 DOM <img> lọc sạch placeholder/SVG/blur).
        """
        if not self.ws_url:
            if not self.open_session_tab(force_new_chat=True):
                raise RuntimeError(
                    f"Không thể kết nối tới khung chat ChatGPT trên {self.cfg['label']}."
                )
        auth_probe = _cdp_eval_js(
            self.ws_url,
            "(async () => { try { const r = await fetch('/api/auth/session', { credentials: 'include' }); if (!r.ok) return { ok: false }; const d = await r.json(); return { ok: Boolean(d && d.user && d.accessToken) }; } catch (e) { return { ok: false }; } })()",
            await_promise=True,
            timeout=5.0,
        )
        if isinstance(auth_probe, dict) and not auth_probe.get("ok"):
            has_box = _cdp_eval_js(self.ws_url, 'Boolean(document.querySelector("#prompt-textarea, div.ProseMirror[contenteditable]"))', await_promise=False, timeout=2.5)
            if not has_box:
                raise AccountNotLoggedInError(
                    self.acc_id,
                    f"Tài khoản {self.cfg['label']} chưa đăng nhập ChatGPT -> Không gửi lệnh vẽ Ảnh Nền Xanh!",
                )
        # Dùng chế độ Fast/Instant khi vẽ ảnh để ChatGPT gọi Image Tool ngay thay vì ngồi Thinking kéo dài hoặc trả lời văn bản.
        try:
            self.ensure_thinking_effort_medium(target_effort="fast")
        except Exception:
            pass

        ref_sig = self._prepare_ref_image_signature(reference_image_b64)
        img_stamp = f"img_seen_{int(time.time() * 1000)}"
        # Đóng dấu toàn bộ ảnh và lượt trả lời cũ + reset danh sách ảnh placeholder/bị loại cho phiên này
        _cdp_eval_js(
            self.ws_url,
            f"""
            (() => {{
                const stamp = {json.dumps(img_stamp)};
                window.__studioRejectedImgSrcs = [];
                window.__studioPreImgSrcs = [];
                document.querySelectorAll('img').forEach(im => {{
                    im.setAttribute('data-studio-img-seen', stamp);
                    const s = im.currentSrc || im.src || '';
                    if (s) window.__studioPreImgSrcs.push(s);
                }});
                document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"], article[data-turn="assistant"], div[data-turn="assistant"]').forEach(n => n.setAttribute('data-studio-turn-seen', stamp));
                return true;
            }})()
            """,
            await_promise=False,
            timeout=4.0,
        )

        escaped_prompt_json = json.dumps(prompt_text, ensure_ascii=True)
        escaped_ref_b64_json = json.dumps(reference_image_b64 or "", ensure_ascii=True)
        escaped_ref_name_json = json.dumps(
            reference_image_name or "character_reference.png", ensure_ascii=True
        )
        inject_js = f"""
        (async () => {{
            const text = {escaped_prompt_json};
            const refB64 = {escaped_ref_b64_json};
            const refName = {escaped_ref_name_json};
            const stamp = {json.dumps(img_stamp)};
            document.querySelectorAll('button[aria-label="Remove pasted text attachment"]').forEach(b => b.click());
            const el = document.querySelector(
                '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [data-composer-markdown], div[role="textbox"][contenteditable="true"], main textarea'
            );
            if (!el) return {{ ok: false, err: 'NO_PROMPT_BOX' }};
            el.focus();

            // Đính kèm ảnh tham chiếu (Reference Image) vào khung chat ChatGPT trước khi gửi lệnh
            if (refB64 && refB64.length > 100) {{
                try {{
                    const byteChars = atob(refB64);
                    const byteNums = new Uint8Array(byteChars.length);
                    for (let i = 0; i < byteChars.length; i++) {{
                        byteNums[i] = byteChars.charCodeAt(i);
                    }}
                    const blob = new Blob([byteNums], {{ type: 'image/png' }});
                    const file = new File([blob], refName, {{ type: 'image/png', lastModified: Date.now() }});
                    const dtImg = new DataTransfer();
                    dtImg.items.add(file);
                    const formEl = el.closest('form') || document.querySelector('main form') || document.body;
                    const countFormAttach = () => formEl.querySelectorAll('img, [data-testid*="attachment"], button[aria-label*="Remove" i]').length;
                    const preAttachCnt = countFormAttach();
                    el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dtImg, bubbles: true, cancelable: true }}));
                    await new Promise(r => setTimeout(r, 850));

                    const hasNewPreview = countFormAttach() > preAttachCnt;
                    if (!hasNewPreview) {{
                        const fileInputs = Array.from(document.querySelectorAll('input[type="file"]'));
                        const targetInput = fileInputs.find(inp => !inp.accept || inp.accept.includes('image') || inp.accept.includes('*')) || fileInputs[0];
                        if (targetInput) {{
                            const dtIn = new DataTransfer();
                            dtIn.items.add(file);
                            targetInput.files = dtIn.files;
                            targetInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
                            targetInput.dispatchEvent(new Event('input', {{ bubbles: true }}));
                        }}
                    }}

                    // Chờ ảnh tham chiếu upload xong lên ChatGPT (tối đa ~12 giây)
                    for (let w = 0; w < 40; w++) {{
                        await new Promise(r => setTimeout(r, 300));
                        const uploading = formEl.querySelector('[role="progressbar"], [aria-busy="true"], svg.animate-spin');
                        const previewNow = countFormAttach() > preAttachCnt;
                        if (previewNow && !uploading && w >= 4) break;
                    }}
                    // Đánh dấu mọi thẻ <img> của ảnh đính kèm để bộ thu hoạch không lấy nhầm ảnh tham chiếu
                    document.querySelectorAll('form img, [data-message-author-role="user"] img, article[data-turn="user"] img, div[data-turn="user"] img, [data-testid*="user"] img').forEach(im => {{
                        im.setAttribute('data-studio-img-seen', stamp);
                        const s = im.currentSrc || im.src || '';
                        if (s && Array.isArray(window.__studioRejectedImgSrcs) && !window.__studioRejectedImgSrcs.includes(s)) {{
                            window.__studioRejectedImgSrcs.push(s);
                        }}
                    }});
                }} catch (eRef) {{}}
            }}

            el.focus();
            if (el.tagName === 'TEXTAREA') {{
                const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
                nativeSetter.call(el, text);
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                await new Promise(r => setTimeout(r, 150));
            }} else {{
                if ((el.innerText || '').trim().length > 0) {{
                    const sel = window.getSelection();
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    sel.removeAllRanges();
                    sel.addRange(range);
                    document.execCommand('delete', false, null);
                    await new Promise(r => setTimeout(r, 80));
                }}
                const dt = new DataTransfer();
                dt.setData('text/plain', text);
                el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }}));
                await new Promise(r => setTimeout(r, 180));
                if ((el.innerText || '').trim().length === 0) {{
                    try {{
                        document.execCommand('insertText', false, text);
                    }} catch (eIns) {{}}
                    await new Promise(r => setTimeout(r, 150));
                }}
                if ((el.innerText || '').trim().length === 0) {{
                    el.textContent = text;
                    el.dispatchEvent(new InputEvent('input', {{ bubbles: true, data: text, inputType: 'insertText' }}));
                    await new Promise(r => setTimeout(r, 150));
                }}
            }}

            const initLenCheck = ((el.tagName === 'TEXTAREA' ? el.value : el.innerText) || '').trim().length;
            let sawTextInBox = initLenCheck > 0;
            if (!sawTextInBox) {{
                return {{ ok: false, err: 'EMPTY_PROMPT_AFTER_PASTE' }};
            }}

            let sentConfirmed = false;
            for (let s = 0; s < 35; s++) {{
                await new Promise(r => setTimeout(r, 180));
                const stopNow = document.querySelector('[data-testid="stop-button"], form button[aria-label*="Stop" i], button[aria-label*="Stop streaming" i]');
                const curBox = document.querySelector('#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [role="textbox"][contenteditable="true"], main textarea');
                const curTextLen = curBox ? ((curBox.tagName === 'TEXTAREA' ? curBox.value : curBox.innerText) || '').trim().length : 0;
                if (curTextLen > 0) sawTextInBox = true;
                if (stopNow || (s > 0 && sawTextInBox && curTextLen === 0)) {{
                    sentConfirmed = true;
                    break;
                }}
                const sendBtn = document.querySelector('button[data-testid="send-button"], button[data-testid="fruitjuice-send-button"], form button[aria-label*="Send" i], button[aria-label*="Send prompt" i], form button[type="submit"]');
                if (sendBtn && !sendBtn.disabled) {{
                    sendBtn.click();
                }} else if (s >= 6) {{
                    el.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }}));
                }}
            }}
            await new Promise(r => setTimeout(r, 300));
            document.querySelectorAll('form img, [data-message-author-role="user"] img, article[data-turn="user"] img, div[data-turn="user"] img, [data-turn="user"] img, [data-testid*="user"] img').forEach(im => {{
                im.setAttribute('data-studio-img-seen', stamp);
                const s = im.currentSrc || im.src || '';
                if (s && Array.isArray(window.__studioRejectedImgSrcs) && !window.__studioRejectedImgSrcs.includes(s)) {{
                    window.__studioRejectedImgSrcs.push(s);
                }}
            }});
            return {{ ok: sentConfirmed }};
        }})()
        """
        inj_res = _cdp_eval_js(self.ws_url, inject_js, await_promise=True, timeout=45.0)
        if not isinstance(inj_res, dict) or not inj_res.get("ok"):
            return {"success": False, "error": f"Không thể gửi lệnh tạo ảnh: {inj_res}"}

        start_t = time.time()
        idle_after_stream_ticks = 0
        retried_text_nudge = False

        _filter_img_js_fn = """
            const userImgSrcs = new Set(Array.from(document.querySelectorAll(
                'form img, [data-message-author-role="user"] img, article[data-turn="user"] img, div[data-turn="user"] img, [data-turn="user"] img, [data-testid*="user"] img'
            )).map(x => x.currentSrc || x.src || '').filter(Boolean));
            const preSrcs = new Set(Array.isArray(window.__studioPreImgSrcs) ? window.__studioPreImgSrcs : []);
            const rejectedSrcs = new Set(Array.isArray(window.__studioRejectedImgSrcs) ? window.__studioRejectedImgSrcs : []);
            const isValidGeneratedDomImg = (im) => {
                if (!im) return false;
                if (im.getAttribute('data-studio-img-seen') === stamp) return false;
                if (im.closest('[data-message-author-role="user"], article[data-turn="user"], div[data-turn="user"], [data-turn="user"], [data-testid*="user"], form, nav, aside, header, footer')) return false;
                const src = im.currentSrc || im.src || '';
                if (!src || src.length < 15) return false;
                if (userImgSrcs.has(src) || preSrcs.has(src) || rejectedSrcs.has(src)) return false;
                // Loại bỏ SVG, icon, UI assets tĩnh trên oaistatic.com (ảnh AI sinh ra luôn ở estuary / oaiusercontent / files / blob / raster dataURL)
                if (/^data:image\\/svg|\\.svg(\\?|#|$)/i.test(src)) return false;
                if (/oaistatic\\.com/i.test(src)) return false;
                const alt = (im.getAttribute('alt') || '').toLowerCase();
                if (alt.includes('user') || alt.includes('profile') || alt.includes('avatar') || alt.includes('uploaded') || alt.includes('tải lên') || alt.includes('logo') || alt.includes('icon')) return false;
                const cs = window.getComputedStyle(im);
                if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') < 0.25) return false;
                // Loại bỏ ảnh loading shimmer/placeholder bị CSS làm mờ blur(...)
                if ((cs.filter || '').toLowerCase().includes('blur')) return false;
                if (im.getAttribute('aria-hidden') === 'true') return false;
                if (im.closest('[aria-hidden="true"], [role="progressbar"], [aria-busy="true"], [class*="placeholder" i], [class*="shimmer" i], [class*="skeleton" i], [data-testid*="placeholder" i], [data-testid*="loading" i]')) return false;
                const boxWrap = im.parentElement && im.parentElement.parentElement ? im.parentElement.parentElement : im.parentElement;
                if (boxWrap && boxWrap.querySelector('[role="progressbar"], [aria-busy="true"], svg.animate-spin')) return false;
                const nw = im.naturalWidth || 0;
                const nh = im.naturalHeight || 0;
                const rect = im.getBoundingClientRect();
                // Tab nền / bị thu nhỏ trên Windows có rect=0x0 -> chỉ loại nếu đang hiển thị quá nhỏ (<60px)
                const sizeOk = (rect.width === 0 && rect.height === 0) || (rect.width >= 60 && rect.height >= 60);
                return Boolean(im.complete && nw >= 256 && nh >= 256 && sizeOk);
            };
        """

        poll_img_js = (
            "(() => {\n"
            + f"const stamp = {json.dumps(img_stamp)};\n"
            + _filter_img_js_fn
            + """
            const turnStates = Array.from(document.querySelectorAll('[data-turn-state], [data-talvt-turn-state]')).map(e => e.getAttribute('data-turn-state') || e.getAttribute('data-talvt-turn-state'));
            const hasIncompleteTurn = turnStates.some(s => s && s !== 'complete');
            const stopBtn = document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .result-streaming');
            const isStreaming = Boolean(stopBtn || hasIncompleteTurn);

            const allImgs = Array.from(document.querySelectorAll('main img, article img, section img, [data-message-author-role="assistant"] img, [data-turn="assistant"] img'));
            const newImgs = allImgs.filter(isValidGeneratedDomImg);

            if (newImgs.length > 0) {
                try { newImgs[newImgs.length - 1].scrollIntoView({ block: 'center' }); } catch (e) {}
            }

            let latestText = '';
            let isCreatingImgText = false;
            const turns = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
            const newTurns = turns.filter(n => n.getAttribute('data-studio-turn-seen') !== stamp);
            if (newTurns.length > 0) {
                latestText = newTurns.map(n => (n.innerText || '').trim()).join('\\n').trim();
                if (newImgs.length === 0) {
                    const lastTurn = newTurns[newTurns.length - 1];
                    const lastLow = (lastTurn.innerText || '').slice(-400).toLowerCase();
                    const hasImgSpinner = Boolean(lastTurn.querySelector('[role="progressbar"], svg.animate-spin, [data-testid*="image-gen"]'));
                    isCreatingImgText = hasImgSpinner || lastLow.includes('creating image') || lastLow.includes('đang tạo hình ảnh') || lastLow.includes('generating image') || lastLow.includes('getting started');
                }
            }
            let alertText = '';
            try {
                const alertNodes = Array.from(document.querySelectorAll('[role="alert"], .toast-root, [data-testid*="limit"], [data-testid*="rate"], [class*="rate-limit"]'));
                if (alertNodes.length > 0) {
                    alertText = alertNodes.map(a => (a.innerText || '').trim()).filter(Boolean).join(' | ').slice(0, 400);
                }
            } catch (e) {}

            return {
                isStreaming: isStreaming,
                isCreatingImgText: isCreatingImgText,
                newImgCount: newImgs.length,
                latestText: latestText,
                alertText: alertText
            };
        })()
        """
        )

        harvest_img_js = (
            "(async () => {\n"
            + f"const stamp = {json.dumps(img_stamp)};\n"
            + _filter_img_js_fn
            + """
            const blobToDataUrl = (blob) => new Promise((resolve) => {
                const reader = new FileReader();
                reader.onloadend = () => resolve(reader.result || '');
                reader.onerror = () => resolve('');
                reader.readAsDataURL(blob);
            });

            // Tầng 1 (ƯU TIÊN CAO NHẤT): Thu hoạch ảnh gốc từ Backend API (/backend-api/conversation/ -> asset_pointer của assistant/tool -> download_url / estuary)
            try {
                const mUrl = window.location.pathname.match(/\\/c\\/([0-9a-fA-F\\-]{16,})/);
                if (mUrl && mUrl[1]) {
                    const convId = mUrl[1];
                    if (!window.__studioAccessToken) {
                        const sr = await fetch('/api/auth/session', { credentials: 'include' });
                        if (sr.ok) {
                            const sd = await sr.json();
                            if (sd && sd.accessToken) window.__studioAccessToken = sd.accessToken;
                        }
                    }
                    if (window.__studioAccessToken) {
                        const cr = await fetch('/backend-api/conversation/' + convId, {
                            credentials: 'include',
                            headers: { 'Authorization': 'Bearer ' + window.__studioAccessToken, 'Accept': 'application/json' }
                        });
                        if (cr.ok) {
                            const conv = await cr.json();
                            const mapping = conv.mapping || {};
                            let cur = conv.current_node;
                            const seen = new Set();
                            const apiCandidates = [];
                            const pushCand = (ptr, wVal, hVal, directUrl) => {
                                if (!ptr && !directUrl) return;
                                const keyPtr = ptr || directUrl;
                                if (rejectedSrcs.has(keyPtr)) return;
                                apiCandidates.push({
                                    ptr: ptr || '',
                                    url: directUrl || '',
                                    w: wVal || 1024,
                                    h: hVal || 1536
                                });
                            };
                            while (cur && !seen.has(cur) && mapping[cur]) {
                                seen.add(cur);
                                const msg = mapping[cur].message;
                                const role = (msg && msg.author && msg.author.role) ? msg.author.role : '';
                                if (role === 'user') {
                                    // Tuyệt đối không quét ngược qua tin nhắn user để không bao giờ lấy nhầm ảnh tham chiếu
                                    break;
                                }
                                if (msg && msg.status !== 'in_progress' && (role === 'assistant' || role === 'tool')) {
                                    if (msg.content && Array.isArray(msg.content.parts)) {
                                        for (const pt of msg.content.parts) {
                                            if (pt && typeof pt === 'object') {
                                                const ptrDirect = pt.asset_pointer || (pt.image_asset_pointer && pt.image_asset_pointer.asset_pointer) || '';
                                                const imgW = pt.width || (pt.image_asset_pointer && pt.image_asset_pointer.width) || 1024;
                                                const imgH = pt.height || (pt.image_asset_pointer && pt.image_asset_pointer.height) || 1536;
                                                if (ptrDirect || pt.url) {
                                                    pushCand(ptrDirect, imgW, imgH, pt.url || '');
                                                }
                                            }
                                        }
                                    }
                                    if (msg.metadata && Array.isArray(msg.metadata.attachments)) {
                                        for (const att of msg.metadata.attachments) {
                                            if (att && (att.id || att.file_id || att.url)) {
                                                const mime = (att.mimeType || att.mime_type || '').toLowerCase();
                                                if (!mime || mime.includes('image')) {
                                                    pushCand(att.id || att.file_id || '', att.width || 1024, att.height || 1536, att.url || '');
                                                }
                                            }
                                        }
                                    }
                                }
                                cur = mapping[cur].parent;
                            }
                            for (const cand of apiCandidates) {
                                const fileId = (cand.ptr || '').replace('sediment://', '').replace('file-service://', '').trim();
                                let downloadedBlob = null;
                                if (cand.url && !rejectedSrcs.has(cand.url)) {
                                    try {
                                        const uResp = await fetch(cand.url, { credentials: 'include' });
                                        if (uResp.ok) {
                                            const bu = await uResp.blob();
                                            if (bu && bu.size > 4000 && !(bu.type || '').includes('svg')) downloadedBlob = bu;
                                        }
                                    } catch (eU) {}
                                }
                                if (!downloadedBlob && fileId) {
                                    try {
                                        const dlResp = await fetch('/backend-api/files/download/' + encodeURIComponent(fileId) + '?inline=false', {
                                            credentials: 'include',
                                            headers: { 'Authorization': 'Bearer ' + window.__studioAccessToken }
                                        });
                                        if (dlResp.ok) {
                                            const dlJson = await dlResp.json();
                                            const dlUrl = dlJson.download_url || '';
                                            if (dlUrl) {
                                                const imgResp = await fetch(dlUrl);
                                                if (imgResp.ok) {
                                                    const b = await imgResp.blob();
                                                    if (b && b.size > 4000 && !(b.type || '').includes('svg')) downloadedBlob = b;
                                                }
                                            }
                                        }
                                    } catch (eDl) {}
                                }
                                if (!downloadedBlob && fileId) {
                                    // Khớp các thẻ <img> estuary/oaiusercontent có sẵn chữ ký (?sig=...) trong DOM
                                    const signedDom = Array.from(document.querySelectorAll('main img, article img, section img, [data-message-author-role="assistant"] img'))
                                        .map(im => im.currentSrc || im.src || '')
                                        .find(s => s && !rejectedSrcs.has(s) && s.includes(fileId));
                                    if (signedDom) {
                                        try {
                                            const sResp = await fetch(signedDom, { credentials: 'include' });
                                            if (sResp.ok) {
                                                const bs = await sResp.blob();
                                                if (bs && bs.size > 4000 && !(bs.type || '').includes('svg')) downloadedBlob = bs;
                                            }
                                        } catch (eSig) {}
                                    }
                                }
                                if (!downloadedBlob && fileId) {
                                    try {
                                        const estResp = await fetch('/backend-api/estuary/content?id=' + encodeURIComponent(fileId), {
                                            credentials: 'include',
                                            headers: { 'Authorization': 'Bearer ' + window.__studioAccessToken }
                                        });
                                        if (estResp.ok) {
                                            const b2 = await estResp.blob();
                                            if (b2 && b2.size > 4000 && !(b2.type || '').includes('svg')) downloadedBlob = b2;
                                        }
                                    } catch (eEst) {}
                                }
                                if (downloadedBlob) {
                                    const dUrl = await blobToDataUrl(downloadedBlob);
                                    if (dUrl && dUrl.includes('base64,')) {
                                        return { ok: true, b64: dUrl.split('base64,')[1], width: cand.w, height: cand.h, source: 'backend_api', img_src: cand.ptr || cand.url };
                                    }
                                }
                            }
                        }
                    }
                }
            } catch (e) {}

            // Tầng 2 (Fallback DOM): Chỉ nhận <img> đã qua lọc sạch SVG / oaistatic / CSS blur / spinner / userImgSrcs
            const allImgs = Array.from(document.querySelectorAll('main img, article img, section img, [data-message-author-role="assistant"] img, [data-turn="assistant"] img'));
            const newImgs = allImgs.filter(isValidGeneratedDomImg);

            if (newImgs.length > 0) {
                const authImgs = newImgs.filter(im => /estuary\\/content|oaiusercontent\\.com|backend-api\\/files/i.test(im.currentSrc || im.src || ''));
                const targetImg = authImgs.length > 0 ? authImgs[authImgs.length - 1] : newImgs[newImgs.length - 1];
                const src = targetImg.currentSrc || targetImg.src || '';
                const nw = targetImg.naturalWidth || 1024;
                const nh = targetImg.naturalHeight || 1536;
                try {
                    const r = await fetch(src, { credentials: 'include' });
                    if (r.ok) {
                        const b = await r.blob();
                        if (b && b.size > 4000 && !(b.type || '').includes('svg')) {
                            const dUrl = await blobToDataUrl(b);
                            if (dUrl && dUrl.includes('base64,')) {
                                return { ok: true, b64: dUrl.split('base64,')[1], width: nw, height: nh, source: 'dom_fetch', img_src: src };
                            }
                        }
                    }
                } catch (e) {}
                try {
                    const canvas = document.createElement('canvas');
                    canvas.width = nw;
                    canvas.height = nh;
                    const ctx = canvas.getContext('2d');
                    ctx.drawImage(targetImg, 0, 0);
                    const dUrl = canvas.toDataURL('image/png');
                    if (dUrl && dUrl.includes('base64,')) {
                        return { ok: true, b64: dUrl.split('base64,')[1], width: nw, height: nh, source: 'dom_canvas', img_src: src };
                    }
                } catch (e) {}
            }

            return { ok: false };
        })()
        """
        )

        def _reject_bad_harv_src(bad_src: str):
            if not bad_src:
                return
            try:
                _cdp_eval_js(
                    self.ws_url,
                    f"(() => {{ window.__studioRejectedImgSrcs = window.__studioRejectedImgSrcs || []; const s = {json.dumps(bad_src)}; if (!window.__studioRejectedImgSrcs.includes(s)) window.__studioRejectedImgSrcs.push(s); return true; }})()",
                    await_promise=False,
                    timeout=3.0,
                )
            except Exception:
                pass

        last_api_probe_t = 0.0
        while time.time() - start_t < timeout_sec:
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng tiến trình theo yêu cầu người dùng.")

            time.sleep(2.0)
            elapsed = int(time.time() - start_t)
            st = _cdp_eval_js(
                self.ws_url, poll_img_js, await_promise=False, timeout=6.0
            )
            if not isinstance(st, dict):
                continue

            is_streaming = bool(st.get("isStreaming"))
            is_creating_img = bool(st.get("isCreatingImgText"))
            new_img_count = int(st.get("newImgCount") or 0)
            latest_text = str(st.get("latestText") or "").strip()
            alert_text = str(st.get("alertText") or "").strip()

            rl_img = _detect_rate_limit_in_text(alert_text, 500) or (
                _detect_rate_limit_in_text(latest_text, 700)
                if (not is_streaming and not is_creating_img)
                else ""
            )
            if rl_img:
                mark_account_rate_limited(
                    self.acc_id,
                    reason=f"Giới hạn tạo ảnh Thumbnail ({step_label}): {rl_img}",
                    cooldown_sec=ACCOUNT_LIMIT_COOLDOWN_SEC,
                )
                return {
                    "success": False,
                    "rate_limited": True,
                    "acc_id": self.acc_id,
                    "error": f"Tài khoản {self.cfg['label']} bị giới hạn (Limit) tạo ảnh: {rl_img}",
                    "assistant_text": latest_text,
                }

            if progress_cb:
                progress_cb(step_label, elapsed)

            # Chủ động thăm dò Backend API & DOM định kỳ từ giây 16 ngay cả khi tab bị che / is_creating_img còn kẹt
            should_probe_now = (new_img_count > 0 and not is_streaming) or (
                elapsed >= 16 and (time.time() - last_api_probe_t) >= 7.5
            )
            if should_probe_now:
                if new_img_count > 0 and not is_streaming:
                    time.sleep(1.0)
                last_api_probe_t = time.time()
                harv = _cdp_eval_js(
                    self.ws_url, harvest_img_js, await_promise=True, timeout=25.0
                )
                if isinstance(harv, dict) and harv.get("ok") and harv.get("b64"):
                    ok_img, reject_reason = self._validate_harvested_image_b64(
                        harv["b64"], ref_sig=ref_sig
                    )
                    if ok_img:
                        return {
                            "success": True,
                            "b64_data": harv["b64"],
                            "width": int(harv.get("width") or 1024),
                            "height": int(harv.get("height") or 1024),
                            "source": harv.get("source", "dom"),
                            "assistant_text": latest_text,
                        }
                    log_warn(
                        "SCRIPT",
                        f"[CHATGPT IMG] Đã chặn ảnh lỗi/placeholder ({reject_reason}, source={harv.get('source')}) -> Tiếp tục chờ ảnh thật...",
                    )
                    _reject_bad_harv_src(str(harv.get("img_src") or ""))
                    continue

            if (
                not is_streaming
                and not is_creating_img
                and new_img_count == 0
                and elapsed > 18
            ):
                idle_after_stream_ticks += 1
                if idle_after_stream_ticks >= 3:
                    harv = _cdp_eval_js(
                        self.ws_url, harvest_img_js, await_promise=True, timeout=25.0
                    )
                    if isinstance(harv, dict) and harv.get("ok") and harv.get("b64"):
                        ok_img, reject_reason = self._validate_harvested_image_b64(
                            harv["b64"], ref_sig=ref_sig
                        )
                        if ok_img:
                            return {
                                "success": True,
                                "b64_data": harv["b64"],
                                "width": int(harv.get("width") or 1024),
                                "height": int(harv.get("height") or 1024),
                                "source": harv.get("source", "api"),
                                "assistant_text": latest_text,
                            }
                        log_warn(
                            "SCRIPT",
                            f"[CHATGPT IMG] API/DOM trả về ảnh placeholder ({reject_reason}) -> Tiếp tục chờ...",
                        )
                        _reject_bad_harv_src(str(harv.get("img_src") or ""))
                        idle_after_stream_ticks = 0
                        continue
                    if (
                        idle_after_stream_ticks >= 5
                        and latest_text
                        and not retried_text_nudge
                    ):
                        retried_text_nudge = True
                        idle_after_stream_ticks = 0
                        _cdp_eval_js(
                            self.ws_url,
                            """
                            (async () => {
                                const el = document.querySelector('#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [role="textbox"][contenteditable="true"], main textarea');
                                if (!el) return false;
                                el.focus();
                                const nudge = 'Generate and output the actual image right now using the image generation tool (do not reply with text only).';
                                if (el.tagName === 'TEXTAREA') {
                                    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
                                    setter.call(el, nudge);
                                    el.dispatchEvent(new Event('input', { bubbles: true }));
                                } else {
                                    const dt = new DataTransfer();
                                    dt.setData('text/plain', nudge);
                                    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
                                }
                                await new Promise(r => setTimeout(r, 150));
                                const btn = document.querySelector('button[data-testid="send-button"], button[data-testid="fruitjuice-send-button"], form button[aria-label*="Send" i], form button[type="submit"]');
                                if (btn && !btn.disabled) btn.click();
                                return true;
                            })()
                            """,
                            await_promise=True,
                            timeout=10.0,
                        )
                        continue
                    if idle_after_stream_ticks >= 9 and latest_text:
                        return {
                            "success": False,
                            "acc_id": self.acc_id,
                            "error": f"ChatGPT trả lời văn bản nhưng chưa xuất ảnh: {latest_text[:150]}",
                            "assistant_text": latest_text,
                        }
            else:
                idle_after_stream_ticks = 0

        return {
            "success": False,
            "acc_id": self.acc_id,
            "timeout": True,
            "error": f"Quá thời gian chờ tạo ảnh ({timeout_sec}s) tại bước {step_label}.",
        }




def create_chatgpt_project_only_sync(
    acc_id: str,
    project_name: str,
    project_id_tag: str = "CREATE_CG_PROJECT",
    should_stop_cb: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Helper tạo nhanh 1 Project chế độ Project-only trên nick `acc_id` rồi trả lại URL chuẩn."""
    session = ChatGPTWebSession(project_id=project_id_tag, acc_id=acc_id)
    try:
        return session.create_project_only_on_chatgpt(project_name=project_name, should_stop_cb=should_stop_cb)
    finally:
        session.close_session_tab(keep_open=False)
