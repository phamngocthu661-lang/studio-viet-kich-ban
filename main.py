r"""
Trình khởi chạy ứng dụng D:\STUDIO_VIET_KICH_BAN (cổng mặc định 8900).
Hợp nhất 2 chế độ Viết Kịch Bản độc lập: [🇯🇵 Nhật Drama] và [🇲🇽 Ông Già Mexico PADRE MX V5.2],
sử dụng Khóa Bảo Mật Key dùng chung với App Render (D:\STUDIO_RENDER_TONG_HOP).
"""

import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

os.environ.pop("HTTP_PROXY", None)
os.environ.pop("HTTPS_PROXY", None)
os.environ.pop("http_proxy", None)
os.environ.pop("https_proxy", None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"


def _ensure_preferred_python_runtime() -> None:
    """Tự chuyển sang Python đã cài đủ fastapi/uvicorn/websockets nếu chạy nhầm Python thiếu gói."""
    if os.environ.get("STUDIO_PYTHON_SWITCHED") == "1":
        return
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    candidates = []
    pf = ROOT_DIR / "python_path.txt"
    if pf.exists():
        try:
            saved = pf.read_text(encoding="utf-8").strip().strip('"')
            if saved and os.path.exists(saved):
                candidates.append(saved)
        except Exception:
            pass
    for std_py in (
        str(ROOT_DIR / ".venv" / "Scripts" / "python.exe"),
        str(ROOT_DIR / "venv" / "Scripts" / "python.exe"),
        os.path.join(local_app, "Programs", "Python", "Python311", "python.exe"),
        os.path.join(local_app, "Programs", "Python", "Python312", "python.exe"),
        r"C:\Program Files\Python311\python.exe",
    ):
        if os.path.exists(std_py) and std_py not in candidates:
            candidates.append(std_py)

    cur_exe = os.path.normcase(os.path.abspath(sys.executable))
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
        return
    except Exception:
        pass

    for cand in candidates:
        if os.path.normcase(os.path.abspath(cand)) == cur_exe:
            return
        try:
            chk = subprocess.run(
                [cand, "-c", "import fastapi, uvicorn"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            if chk.returncode == 0:
                env = os.environ.copy()
                env["STUDIO_PYTHON_SWITCHED"] = "1"
                res = subprocess.run([cand, str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
                raise SystemExit(res.returncode)
        except SystemExit:
            raise
        except Exception:
            continue


_ensure_preferred_python_runtime()

PORT = 8900
URL = f"http://127.0.0.1:{PORT}"
UI_PROFILE_DIR = (
    Path(r"E:\CACHE\Studio_Viet_Kich_Ban_Tong_Hop_UI")
    if Path("E:/").exists()
    else (ROOT_DIR / ".ui_profile")
)


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _http_ready(url: str) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{url}/api/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _find_chromium_app_browser() -> str:
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    for base in (prog_files, prog_x86, local_app):
        if base:
            for rel in (
                r"Google\Chrome\Application\chrome.exe",
                r"Microsoft\Edge\Application\msedge.exe",
            ):
                cand = os.path.join(base, rel)
                if os.path.isfile(cand):
                    return cand
    return ""


def _is_non_default_desktop() -> bool:
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        h_desk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
        buf = ctypes.create_unicode_buffer(256)
        if u32.GetUserObjectInformationW(h_desk, 2, buf, 512, None):
            desk_name = (buf.value or "").strip()
            if desk_name and desk_name.lower() != "default":
                return True
    except Exception:
        pass
    return False


def _close_stale_ui_windows() -> None:
    try:
        ps_cmd = (
            "Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
            "$_.Name -in @('chrome.exe','msedge.exe') -and "
            "($_.CommandLine -like '*--app=http://127.0.0.1:8900*' -or $_.CommandLine -like '*Studio_Viet_Kich_Ban_Tong_Hop_UI*') "
            "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            timeout=4,
            creationflags=0x08000000,
        )
        time.sleep(0.4)
    except Exception:
        pass


def _is_ui_window_alive() -> bool:
    try:
        ps_chk = (
            "$p = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
            "$_.Name -in @('chrome.exe','msedge.exe') -and "
            "($_.CommandLine -like '*--app=http://127.0.0.1:8900*' -or $_.CommandLine -like '*Studio_Viet_Kich_Ban_Tong_Hop_UI*') "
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


def _open_chromium_app_window(url: str):
    cache_url = f"{url}/?v={int(time.time())}"
    browser_exe = _find_chromium_app_browser()
    if not browser_exe:
        return None
    _close_stale_ui_windows()
    UI_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = [
        f"--app={cache_url}",
        f"--user-data-dir={UI_PROFILE_DIR}",
        "--window-size=1480,920",
        "--window-position=50,25",
        "--disk-cache-size=1",
        "--media-cache-size=1",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,CalculateNativeWinOcclusion",
        "--disable-gpu-sandbox",
        "--proxy-bypass-list=<-loopback>",
    ]
    if os.name == "nt" and _is_non_default_desktop():
        bat_path = UI_PROFILE_DIR / "open_ui.bat"
        bat_line = '@echo off\r\nchcp 65001 >nul\r\nstart "" "' + browser_exe + '" ' + " ".join(
            f'"{a}"' for a in args
        ) + "\r\n"
        bat_path.write_text(bat_line, encoding="utf-8")
        subprocess.run(
            ["schtasks", "/Create", "/TN", "StudioVietKichBanTongHopUI", "/TR", f'"{bat_path}"', "/SC", "ONCE", "/ST", "00:00", "/IT", "/F"],
            capture_output=True,
            timeout=5,
            creationflags=0x08000000,
        )
        subprocess.run(["schtasks", "/Run", "/TN", "StudioVietKichBanTongHopUI"], capture_output=True, timeout=5, creationflags=0x08000000)
        time.sleep(1.5)
        return None
    return subprocess.Popen([browser_exe, *args], cwd=str(ROOT_DIR))


def _start_server(port: int) -> None:
    import uvicorn
    from backend.server import create_app

    app = create_app(ROOT_DIR)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main() -> None:
    port = PORT
    if "--port" in sys.argv:
        try:
            idx = sys.argv.index("--port")
            port = int(sys.argv[idx + 1])
        except Exception:
            pass
    target_url = f"http://127.0.0.1:{port}"
    reuse_existing = _port_open(port) and _http_ready(target_url)
    if not reuse_existing:
        print(f"Dang khoi dong Studio Viet Kich Ban Tong Hop tai {target_url} ...")
        threading.Thread(target=_start_server, args=(port,), daemon=True).start()
        for _ in range(80):
            if _http_ready(target_url):
                break
            time.sleep(0.25)

    if not _http_ready(target_url):
        print(f"[LOI] Khong khoi dong duoc Server tai {target_url} sau 20s.")
        return

    print(f"Server da san sang tai {target_url} -> Dang mo cua so giao dien...")
    ui_proc = _open_chromium_app_window(target_url)
    if ui_proc is None and not _is_ui_window_alive():
        try:
            webbrowser.open(f"{target_url}/?v={int(time.time())}")
        except Exception:
            pass

    if reuse_existing:
        return

    print("Studio Viet Kich Ban Tong Hop da mo thanh cong!")
    try:
        while True:
            time.sleep(2.0)
            if ui_proc is not None and ui_proc.poll() is not None and not _is_ui_window_alive():
                break
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
