# -*- coding: utf-8 -*-
"""
Unified License Manager dùng chung cho CẢ 2 ứng dụng:
1. D:\\STUDIO_VIET_KICH_BAN (App Viết Kịch Bản Nhật Drama + Ông Già Mexico)
2. D:\\STUDIO_RENDER_TONG_HOP (App Render Video GPU Nhật Drama + Ông Già Mexico)

Đặc điểm bảo mật:
- Một Key có thể kích hoạt đồng thời cho CẢ App Viết Kịch Bản lẫn App Render.
- Hỗ trợ 3 loại Key:
  + STUDIO-... (Mở cả 2 kênh: nhat_drama + padre_mx trên cả 2 App)
  + DRAMA-...  (Mở kênh Nhật Drama nhat_drama trên cả 2 App; tương thích Key Nhật cũ)
  + MEXICO-... (Mở kênh Ông Già Mexico padre_mx trên cả 2 App; tương thích Key Mexico cũ)
  + MULTI-/HOMELESS-/MAFIA-... (tương thích Key mở rộng Mexico)
- Chống sửa file license_state.json giả mạo thời gian bằng state_mac (HMAC-SHA256)
  + chống vặn lùi đồng hồ > 6 giờ + khóa HWID (STD- / DNS- / MXG- hoặc ANYPC000).
- Đồng bộ chéo 2 App trên cùng máy qua %LOCALAPPDATA%\\StudioTongHop\\license_state.json.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_UNIFIED_SECRET = b"STUDIO_TONG_HOP_2026_NHAT_MEXICO_MASTER_SECRET_#2026889900"
_NHAT_SECRET = b"DRAMA_NHAT_STUDIO_2026_MASTER_SECRET_KEY_#9988776655_ENISHI_PRO"
_MEXICO_SECRET = b"MEXICO_ONG_GIA_STUDIO_2026_MASTER_SECRET_KEY_#8899001122_PADRE_MX"

PLAN_LABELS: Dict[str, str] = {
    "D07": "Dùng Thử 7 Ngày",
    "M01": "Gói 1 Tháng (30 Ngày)",
    "M03": "Gói 3 Tháng (90 Ngày)",
    "M06": "Gói 6 Tháng (180 Ngày)",
    "Y01": "Gói 1 Năm (365 Ngày)",
    "Y02": "Gói 2 Năm (730 Ngày)",
    "Y99": "Gói Vĩnh Viễn (Trọn Đời)",
    "VIP": "Gói Tùy Chỉnh Thời Hạn",
}

CHANNEL_KEY_METADATA: Dict[str, Dict[str, Any]] = {
    "nhat_drama": {
        "channel_key": "nhat_drama",
        "prefix": "DRAMA",
        "id_code": "JP",
        "label": "🇯🇵 Nhật Drama (Audio Drama Nhật — ja-JP)",
        "short_label": "🇯🇵 Nhật Drama",
        "language": "ja",
        "default_voice_id": "Drama",
        "use_script_green_image": False,
        "layout_config_file": "video_layout_nhat_drama.json",
    },
    "padre_mx": {
        "channel_key": "padre_mx",
        "prefix": "MEXICO",
        "id_code": "MXC",
        "label": "🇲🇽 Ông Già Mexico (PADRE MX V5.2 — es-MX)",
        "short_label": "🇲🇽 Ông Già Mexico",
        "language": "es",
        "default_voice_id": "04_mx_ong_gia_padre_implacable",
        "use_script_green_image": True,
        "layout_config_file": "video_layout_padre_mx.json",
    },
    "homeless": {
        "channel_key": "homeless",
        "prefix": "HOMELESS",
        "id_code": "HL",
        "label": "🏚️ Homeless Story US",
        "short_label": "🏚️ Homeless US",
        "language": "en",
        "default_voice_id": "homeless",
        "use_script_green_image": False,
        "layout_config_file": "video_layout_homeless.json",
    },
    "mafia": {
        "channel_key": "mafia",
        "prefix": "MAFIA",
        "id_code": "MF",
        "label": "🕴️ Mafia × Maid US",
        "short_label": "🕴️ Mafia US",
        "language": "en",
        "default_voice_id": "mafia",
        "use_script_green_image": False,
        "layout_config_file": "video_layout_mafia.json",
    },
}


def normalize_channel_key(raw_key: Optional[str], default: str = "nhat_drama") -> str:
    s = str(raw_key or "").strip().lower()
    if s in ("nhat_drama", "nhat", "japan", "drama", "jp", "drama_nhat", "ja", "ja-jp"):
        return "nhat_drama"
    if s in ("padre_mx", "mexico", "mx", "mxc", "ong_gia_mexico", "es", "es-mx") or "mexico" in s or "padre" in s:
        return "padre_mx"
    if s in ("homeless", "hl") or "homeless" in s:
        return "homeless"
    if s in ("mafia", "mf") or "mafia" in s:
        return "mafia"
    return default if default in CHANNEL_KEY_METADATA else "nhat_drama"


def get_channel_metadata(channel_key: Optional[str] = None) -> Dict[str, Any]:
    ck = normalize_channel_key(channel_key)
    return dict(CHANNEL_KEY_METADATA.get(ck, CHANNEL_KEY_METADATA["nhat_drama"]))


def _get_raw_machine_guid() -> str:
    raw_id = ""
    if os.name == "nt":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            )
            val, _ = winreg.QueryValueEx(key, "MachineGuid")
            winreg.CloseKey(key)
            if val:
                raw_id = str(val).strip()
        except Exception:
            pass
    if not raw_id:
        try:
            raw_id = f"{uuid.getnode()}-{os.environ.get('COMPUTERNAME', 'PC')}"
        except Exception:
            raw_id = "DEFAULT-STUDIO-PC"
    return raw_id


def get_machine_hwids() -> Dict[str, Any]:
    raw_id = _get_raw_machine_guid()
    std_dig = hashlib.sha256((raw_id + "|STUDIO_TONG_HOP_HWID_SALT").encode("utf-8")).hexdigest().upper()[:8]
    dns_dig = hashlib.sha256((raw_id + "|DRAMA_NHAT_HWID_SALT").encode("utf-8")).hexdigest().upper()[:8]
    mxg_dig = hashlib.sha256((raw_id + "|MEXICO_ONG_GIA_HWID_SALT").encode("utf-8")).hexdigest().upper()[:8]
    return {
        "hwid": f"STD-{std_dig[:4]}-{std_dig[4:8]}",
        "hwid_nhat": f"DNS-{dns_dig[:4]}-{dns_dig[4:8]}",
        "hwid_mexico": f"MXG-{mxg_dig[:4]}-{mxg_dig[4:8]}",
        "tags": {std_dig, dns_dig, mxg_dig},
        "std_tag": std_dig,
        "dns_tag": dns_dig,
        "mxg_tag": mxg_dig,
    }


def get_machine_hwid() -> str:
    return str(get_machine_hwids()["hwid"])


def normalize_hwid_tag(hwid_input: Optional[str]) -> str:
    if not hwid_input:
        return "ANYPC000"
    cleaned = re.sub(r"[^0-9A-Za-z]", "", hwid_input.upper())
    if cleaned in ("", "ANY", "ALL", "ANYPC", "ANYPC000", "MULTIPC"):
        return "ANYPC000"
    if (cleaned.startswith("STD") or cleaned.startswith("MXG") or cleaned.startswith("DNS")) and len(cleaned) >= 11:
        cleaned = cleaned[3:]
    if len(cleaned) >= 8:
        return cleaned[:8]
    return cleaned.ljust(8, "0")


def _secret_candidates_for_prefix(key_prefix: str) -> List[bytes]:
    pfx = (key_prefix or "STUDIO").strip().upper()
    if pfx == "DRAMA":
        return [_NHAT_SECRET, _UNIFIED_SECRET]
    if pfx in ("MEXICO", "HOMELESS", "MAFIA", "MULTI"):
        return [_MEXICO_SECRET, _UNIFIED_SECRET]
    return [_UNIFIED_SECRET]


def _compute_signature(
    expiry_ymd: str,
    plan_code: str,
    hwid_tag: str,
    nonce: str,
    key_prefix: str = "STUDIO",
    secret: Optional[bytes] = None,
) -> str:
    pfx = (key_prefix or "STUDIO").strip().upper()
    sec = secret or _secret_candidates_for_prefix(pfx)[0]
    payload = f"{pfx}|{expiry_ymd}|{plan_code}|{hwid_tag}|{nonce}".encode("utf-8")
    return hmac.new(sec, payload, hashlib.sha256).hexdigest().upper()[:12]


def _compute_state_mac(keys_payload: str, last_seen_ts: int) -> str:
    payload = f"STATE_V2|{keys_payload}|{last_seen_ts}".encode("utf-8")
    return hmac.new(_UNIFIED_SECRET, payload, hashlib.sha256).hexdigest().upper()[:16]


def generate_license_key(
    plan_code: str = "M01",
    expiry_date_str: Optional[str] = None,
    days: Optional[int] = None,
    hwid_input: Optional[str] = None,
    nonce: Optional[str] = None,
    key_prefix: str = "STUDIO",
    channel_key: Optional[str] = None,
) -> Dict[str, Any]:
    plan_code = (plan_code or "M01").upper().strip()[:3]
    if plan_code not in PLAN_LABELS:
        plan_code = "VIP"

    if channel_key:
        ck_low = str(channel_key).strip().lower()
        if ck_low in ("nhat_drama", "nhat", "drama", "jp"):
            key_prefix = "DRAMA"
        elif ck_low in ("padre_mx", "mexico", "mx"):
            key_prefix = "MEXICO"
        elif ck_low in ("studio", "all", "both", "multi"):
            key_prefix = "STUDIO"
    pfx = (key_prefix or "STUDIO").strip().upper()
    if pfx not in ("STUDIO", "DRAMA", "MEXICO", "HOMELESS", "MAFIA", "MULTI"):
        pfx = "STUDIO"

    now_dt = datetime.date.today()
    if expiry_date_str:
        clean_ymd = re.sub(r"[^0-9]", "", expiry_date_str)
        if len(clean_ymd) == 8:
            expiry_ymd = clean_ymd
            exp_dt = datetime.date(int(clean_ymd[:4]), int(clean_ymd[4:6]), int(clean_ymd[6:8]))
        else:
            raise ValueError("Ngày hết hạn phải có định dạng YYYY-MM-DD hoặc YYYYMMDD.")
    else:
        plan_days_map = {
            "D07": 7,
            "M01": 30,
            "M03": 90,
            "M06": 180,
            "Y01": 365,
            "Y02": 730,
            "Y99": 36500,
        }
        add_days = days if (days is not None and days > 0) else plan_days_map.get(plan_code, 30)
        exp_dt = now_dt + datetime.timedelta(days=add_days)
        expiry_ymd = exp_dt.strftime("%Y%m%d")

    hwid_tag = normalize_hwid_tag(hwid_input)
    if not nonce:
        nonce = secrets.token_hex(2).upper()
    else:
        nonce = re.sub(r"[^0-9A-F]", "", nonce.upper())[:4].ljust(4, "A")

    sig = _compute_signature(expiry_ymd, plan_code, hwid_tag, nonce, key_prefix=pfx)
    full_key = f"{pfx}-{expiry_ymd}-{plan_code}-{hwid_tag}-{nonce}-{sig}"
    return {
        "key": full_key,
        "key_prefix": pfx,
        "plan_code": plan_code,
        "plan_label": PLAN_LABELS.get(plan_code, "Gói Tùy Chỉnh"),
        "expiry_ymd": expiry_ymd,
        "expiry_formatted": exp_dt.strftime("%d/%m/%Y"),
        "hwid_tag": hwid_tag,
        "hwid_display": "Mọi Máy (Multi-PC)" if hwid_tag == "ANYPC000" else f"STD-{hwid_tag[:4]}-{hwid_tag[4:8]}",
        "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def get_network_timestamp(timeout: float = 2.0) -> Optional[int]:
    import email.utils

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for url in ("https://www.google.com", "https://1.1.1.1"):
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
            with opener.open(req, timeout=timeout) as resp:
                date_hdr = resp.headers.get("Date")
                if date_hdr:
                    return int(email.utils.parsedate_to_datetime(date_hdr).timestamp())
        except Exception:
            continue
    return None


def _channels_for_prefix(key_prefix: str) -> Tuple[str, List[str]]:
    pfx = (key_prefix or "STUDIO").strip().upper()
    if pfx == "STUDIO":
        return "nhat_drama", ["nhat_drama", "padre_mx"]
    if pfx == "DRAMA":
        return "nhat_drama", ["nhat_drama"]
    if pfx == "MEXICO":
        return "padre_mx", ["padre_mx"]
    if pfx == "HOMELESS":
        return "homeless", ["homeless"]
    if pfx == "MAFIA":
        return "mafia", ["mafia"]
    if pfx == "MULTI":
        return "padre_mx", ["padre_mx", "homeless", "mafia"]
    return "nhat_drama", ["nhat_drama"]


class UnifiedLicenseManager:
    """
    Quản lý License dùng chung giữa App Viết Kịch Bản và App Render GPU.
    """

    def __init__(self, root_dir: Optional[Path] = None, app_role: str = "studio"):
        self.root_dir = Path(root_dir) if root_dir else Path(__file__).resolve().parent.parent
        self.app_role = app_role
        lic_dir_override = os.environ.get("STUDIO_LICENSE_DIR", "").strip()
        if lic_dir_override:
            self.license_file = Path(lic_dir_override) / f"license_{app_role}.json"
        else:
            self.license_file = self.root_dir / "config" / "license.json"
        local_appdata = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        self.shared_dir = Path(local_appdata) / "StudioTongHop"
        try:
            self.shared_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self.shared_file = self.shared_dir / "license_state.json"

        hw = get_machine_hwids()
        self.hwid = hw["hwid"]
        self.hwid_nhat = hw["hwid_nhat"]
        self.hwid_mexico = hw["hwid_mexico"]
        self.hwid_tag = hw["std_tag"]
        self.accepted_hwid_tags = {"ANYPC000"} | set(hw["tags"])

    def _storage_candidates(self) -> List[Path]:
        return [self.license_file, self.shared_file]

    def _load_saved_data(self) -> Dict[str, Any]:
        best: Dict[str, Any] = {}
        for fp in self._storage_candidates():
            if not fp.exists():
                continue
            try:
                d = json.loads(fp.read_text(encoding="utf-8-sig"))
                if not isinstance(d, dict):
                    continue
                if not (d.get("license_key") or d.get("keys_by_channel")):
                    continue
                prev_ts = int(best.get("last_seen_ts", 0) or 0)
                cur_ts = int(d.get("last_seen_ts", 0) or 0)
                if not best or cur_ts >= prev_ts:
                    best = dict(d)
                    best["last_seen_ts"] = max(prev_ts, cur_ts)
            except Exception:
                pass
        return best

    def _save_data(self, data: Dict[str, Any]) -> None:
        raw_json = json.dumps(data, ensure_ascii=False, indent=2)
        for fp in self._storage_candidates():
            try:
                fp.parent.mkdir(parents=True, exist_ok=True)
                tmp_fp = fp.with_suffix(".tmp")
                tmp_fp.write_text(raw_json, encoding="utf-8")
                os.replace(tmp_fp, fp)
            except Exception:
                pass

    def verify_key_string(self, key_str: str, check_online_time: bool = True) -> Dict[str, Any]:
        if not key_str or not key_str.strip():
            return {
                "valid": False,
                "status": "missing",
                "hwid": self.hwid,
                "hwid_nhat": self.hwid_nhat,
                "hwid_mexico": self.hwid_mexico,
                "channel_key": "nhat_drama",
                "unlocked_channels": [],
                "message": "Chưa kích hoạt Key bản quyền. Nhập Key STUDIO- (mở cả 2), DRAMA- hoặc MEXICO- để dùng chung cả App Viết Kịch Bản & App Render.",
            }

        clean_key = key_str.strip().upper()
        m = re.match(
            r"^(STUDIO|DRAMA|MEXICO|HOMELESS|MAFIA|MULTI)-(\d{8})-([A-Z0-9]{3})-([A-Z0-9]{8})-([A-Z0-9]{4})-([A-Z0-9]{12})$",
            clean_key,
        )
        if not m:
            return {
                "valid": False,
                "status": "invalid_format",
                "hwid": self.hwid,
                "hwid_nhat": self.hwid_nhat,
                "hwid_mexico": self.hwid_mexico,
                "channel_key": "nhat_drama",
                "unlocked_channels": [],
                "message": "❌ Định dạng Key không hợp lệ! (VD: STUDIO-..., DRAMA-... hoặc MEXICO-...)",
            }

        key_prefix, expiry_ymd, plan_code, key_hwid_tag, nonce, sig = m.groups()
        sig_ok = False
        for sec in _secret_candidates_for_prefix(key_prefix):
            expected_sig = _compute_signature(expiry_ymd, plan_code, key_hwid_tag, nonce, key_prefix=key_prefix, secret=sec)
            if hmac.compare_digest(sig, expected_sig):
                sig_ok = True
                break
        if not sig_ok:
            return {
                "valid": False,
                "status": "invalid_signature",
                "hwid": self.hwid,
                "hwid_nhat": self.hwid_nhat,
                "hwid_mexico": self.hwid_mexico,
                "channel_key": "nhat_drama",
                "unlocked_channels": [],
                "message": "❌ Mã Key không hợp lệ hoặc sai chữ ký bảo mật!",
            }

        if key_hwid_tag not in self.accepted_hwid_tags:
            bound_display = f"STD-{key_hwid_tag[:4]}-{key_hwid_tag[4:8]}"
            return {
                "valid": False,
                "status": "hwid_mismatch",
                "hwid": self.hwid,
                "hwid_nhat": self.hwid_nhat,
                "hwid_mexico": self.hwid_mexico,
                "channel_key": "nhat_drama",
                "unlocked_channels": [],
                "message": f"❌ Key này khóa riêng cho Mã Máy [{bound_display}], không khớp máy hiện tại [{self.hwid}]!",
            }

        try:
            exp_year, exp_month, exp_day = int(expiry_ymd[:4]), int(expiry_ymd[4:6]), int(expiry_ymd[6:8])
            exp_date = datetime.date(exp_year, exp_month, exp_day)
            exp_ts = int(datetime.datetime(exp_year, exp_month, exp_day, 23, 59, 59).timestamp())
        except Exception:
            return {
                "valid": False,
                "status": "invalid_date",
                "hwid": self.hwid,
                "channel_key": "nhat_drama",
                "unlocked_channels": [],
                "message": "❌ Ngày hết hạn trong Key không hợp lệ!",
            }

        sys_ts = int(time.time())
        net_ts = get_network_timestamp(timeout=2.0) if check_online_time else None
        effective_ts = net_ts if net_ts is not None else sys_ts

        saved = self._load_saved_data()
        last_seen_ts = int(saved.get("last_seen_ts", 0) or 0)
        if net_ts is None and last_seen_ts > 0 and sys_ts < (last_seen_ts - 21600):
            return {
                "valid": False,
                "status": "clock_tampered",
                "hwid": self.hwid,
                "channel_key": "nhat_drama",
                "unlocked_channels": [],
                "expiry_formatted": exp_date.strftime("%d/%m/%Y"),
                "message": "⚠️ Phát hiện đồng hồ máy tính bị chỉnh lùi ngày giờ! Vui lòng chỉnh lại đúng ngày giờ thực tế.",
            }

        today_date = datetime.datetime.fromtimestamp(effective_ts).date()
        primary_channel, unlocked_channels = _channels_for_prefix(key_prefix)
        ch_meta = get_channel_metadata(primary_channel)
        plan_label = PLAN_LABELS.get(plan_code, "Gói Bản Quyền")

        if effective_ts > exp_ts or today_date > exp_date:
            return {
                "valid": False,
                "status": "expired",
                "hwid": self.hwid,
                "hwid_nhat": self.hwid_nhat,
                "hwid_mexico": self.hwid_mexico,
                "license_key": clean_key,
                "key_prefix": key_prefix,
                "channel_key": primary_channel,
                "unlocked_channels": [],
                "channel_meta": ch_meta,
                "plan_code": plan_code,
                "plan_label": plan_label,
                "expiry_ymd": expiry_ymd,
                "expiry_formatted": exp_date.strftime("%d/%m/%Y"),
                "days_remaining": 0,
                "message": f"⏰ Key bản quyền đã HẾT HẠN ngày {exp_date.strftime('%d/%m/%Y')}.",
            }

        days_left = (exp_date - today_date).days + 1
        mode_label = "Đa Máy (Multi-PC)" if key_hwid_tag == "ANYPC000" else f"Khóa Máy ({self.hwid})"
        return {
            "valid": True,
            "status": "active",
            "hwid": self.hwid,
            "hwid_nhat": self.hwid_nhat,
            "hwid_mexico": self.hwid_mexico,
            "license_key": clean_key,
            "key_prefix": key_prefix,
            "channel_key": primary_channel,
            "active_channel_key": primary_channel,
            "unlocked_channels": unlocked_channels,
            "channel_meta": ch_meta,
            "channels_catalog": CHANNEL_KEY_METADATA,
            "plan_code": plan_code,
            "plan_label": plan_label,
            "mode_label": mode_label,
            "expiry_ymd": expiry_ymd,
            "expiry_formatted": exp_date.strftime("%d/%m/%Y"),
            "days_remaining": days_left,
            "effective_ts": max(effective_ts, last_seen_ts),
            "message": f"✅ Bản quyền hợp lệ ({plan_label} • Mở cả Viết KB & Render) — Hạn dùng đến {exp_date.strftime('%d/%m/%Y')} (Còn {days_left} ngày).",
        }

    def activate_license(self, key_str: str) -> Dict[str, Any]:
        res = self.verify_key_string(key_str, check_online_time=True)
        if not res.get("valid"):
            return res

        now_ts = int(res.get("effective_ts") or time.time())
        clean_key = res["license_key"]
        saved = self._load_saved_data()
        keys_by_channel: Dict[str, str] = {}
        if isinstance(saved.get("keys_by_channel"), dict):
            for ck, kv in saved["keys_by_channel"].items():
                if ck in CHANNEL_KEY_METADATA and isinstance(kv, str) and kv.strip():
                    keys_by_channel[ck] = kv.strip().upper()

        for ck_unlock in res.get("unlocked_channels") or []:
            keys_by_channel[ck_unlock] = clean_key

        prev_active = saved.get("active_channel_key")
        if prev_active in (res.get("unlocked_channels") or []):
            active_ck = prev_active
        else:
            active_ck = res.get("channel_key", "nhat_drama")

        sorted_keys_repr = json.dumps(keys_by_channel, sort_keys=True)
        save_payload = {
            "license_key": clean_key,
            "active_channel_key": active_ck,
            "keys_by_channel": keys_by_channel,
            "hwid": self.hwid,
            "plan_code": res["plan_code"],
            "plan_label": res["plan_label"],
            "expiry_ymd": res["expiry_ymd"],
            "expiry_formatted": res["expiry_formatted"],
            "activated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "last_seen_ts": now_ts,
            "state_mac": _compute_state_mac(sorted_keys_repr, now_ts),
        }
        self._save_data(save_payload)
        return self.get_license_status(check_online_time=False)

    def set_active_channel_key(self, channel_key: str) -> Dict[str, Any]:
        target_ck = normalize_channel_key(channel_key)
        saved = self._load_saved_data()
        st = self.get_license_status(check_online_time=False)
        unlocked = st.get("unlocked_channels") or []
        if target_ck not in unlocked:
            ch_label = get_channel_metadata(target_ck)["short_label"]
            return {
                **st,
                "switch_ok": False,
                "switch_error": f"Chưa có Key mở khóa [{ch_label}]. Vui lòng nhập Key tương ứng hoặc Key STUDIO- (Cả 2 Key)!",
            }
        saved["active_channel_key"] = target_ck
        keys_map = saved.get("keys_by_channel") or {}
        if isinstance(keys_map, dict) and keys_map.get(target_ck):
            saved["license_key"] = keys_map[target_ck]
        self._save_data(saved)
        new_st = self.get_license_status(check_online_time=False)
        new_st["switch_ok"] = True
        return new_st

    def get_license_status(self, check_online_time: bool = False) -> Dict[str, Any]:
        saved = self._load_saved_data()
        key_str = str(saved.get("license_key") or "").strip().upper()
        keys_by_channel: Dict[str, str] = {}
        if isinstance(saved.get("keys_by_channel"), dict):
            for ck, kv in saved["keys_by_channel"].items():
                if ck in CHANNEL_KEY_METADATA and isinstance(kv, str) and kv.strip():
                    keys_by_channel[ck] = kv.strip().upper()
        if key_str and not keys_by_channel:
            pfx = key_str.split("-")[0]
            _, u_cks = _channels_for_prefix(pfx)
            for u_ck in u_cks:
                keys_by_channel[u_ck] = key_str

        if not key_str and not keys_by_channel:
            return {
                "valid": False,
                "status": "missing",
                "hwid": self.hwid,
                "hwid_nhat": self.hwid_nhat,
                "hwid_mexico": self.hwid_mexico,
                "channel_key": "nhat_drama",
                "active_channel_key": "nhat_drama",
                "unlocked_channels": [],
                "channel_meta": get_channel_metadata("nhat_drama"),
                "channels_catalog": CHANNEL_KEY_METADATA,
                "plan_label": "Chưa kích hoạt",
                "expiry_formatted": "--/--/----",
                "days_remaining": 0,
                "shared_sync": True,
                "message": "Chưa kích hoạt Key bản quyền. Nhập Key STUDIO-, DRAMA- hoặc MEXICO- để mở khóa chung cả 2 App.",
            }

        unlocked_channels: List[str] = []
        valid_results_by_channel: Dict[str, Dict[str, Any]] = {}
        last_invalid_res: Optional[Dict[str, Any]] = None

        seen_keys = set()
        candidates: List[Tuple[str, str]] = []
        for ck_order in ("nhat_drama", "padre_mx", "homeless", "mafia"):
            cand_k = keys_by_channel.get(ck_order)
            if cand_k:
                candidates.append((ck_order, cand_k))
                seen_keys.add(cand_k)
        if key_str and key_str not in seen_keys:
            candidates.append(("nhat_drama", key_str))

        for _, cand_k in candidates:
            v_res = self.verify_key_string(cand_k, check_online_time=check_online_time)
            if v_res.get("valid"):
                for u_ck in v_res.get("unlocked_channels") or []:
                    if u_ck not in unlocked_channels:
                        unlocked_channels.append(u_ck)
                    valid_results_by_channel[u_ck] = v_res
            else:
                last_invalid_res = v_res

        if not unlocked_channels:
            fail_res = dict(last_invalid_res or {
                "valid": False,
                "status": "missing",
                "hwid": self.hwid,
                "message": "Key bản quyền không hợp lệ hoặc đã hết hạn.",
            })
            fail_res.update({
                "hwid": self.hwid,
                "hwid_nhat": self.hwid_nhat,
                "hwid_mexico": self.hwid_mexico,
                "channel_key": "nhat_drama",
                "active_channel_key": "nhat_drama",
                "unlocked_channels": [],
                "channel_meta": get_channel_metadata("nhat_drama"),
                "channels_catalog": CHANNEL_KEY_METADATA,
                "shared_sync": True,
            })
            return fail_res

        preferred_ck = normalize_channel_key(saved.get("active_channel_key"))
        active_ck = preferred_ck if preferred_ck in unlocked_channels else unlocked_channels[0]
        active_res = dict(valid_results_by_channel[active_ck])
        ch_meta = get_channel_metadata(active_ck)

        now_ts = int(active_res.get("effective_ts") or time.time())
        prev_ts = int(saved.get("last_seen_ts", 0) or 0)
        if now_ts > prev_ts or saved.get("active_channel_key") != active_ck:
            saved["last_seen_ts"] = max(now_ts, prev_ts)
            saved["active_channel_key"] = active_ck
            saved["keys_by_channel"] = keys_by_channel
            saved["license_key"] = active_res.get("license_key", key_str)
            saved["state_mac"] = _compute_state_mac(json.dumps(keys_by_channel, sort_keys=True), saved["last_seen_ts"])
            self._save_data(saved)

        unlocked_labels = [get_channel_metadata(c)["short_label"] for c in unlocked_channels if c in CHANNEL_KEY_METADATA]
        active_res.update({
            "hwid": self.hwid,
            "hwid_nhat": self.hwid_nhat,
            "hwid_mexico": self.hwid_mexico,
            "channel_key": active_ck,
            "active_channel_key": active_ck,
            "unlocked_channels": unlocked_channels,
            "unlocked_labels": unlocked_labels,
            "channel_meta": ch_meta,
            "channels_catalog": CHANNEL_KEY_METADATA,
            "keys_by_channel": keys_by_channel,
            "shared_sync": True,
            "message": (
                f"✅ Bản quyền hợp lệ ({active_res.get('plan_label')}) — "
                f"Đã mở {', '.join(unlocked_labels)} • Dùng chung Viết KB & Render • Còn {active_res.get('days_remaining', 0)} ngày."
            ),
        })
        return active_res

    def verify_channel_access(self, channel_key: str) -> Tuple[bool, str, Dict[str, Any]]:
        target_ck = normalize_channel_key(channel_key)
        st = UnifiedLicenseManager.get_license_status(self, check_online_time=False)
        if not st.get("valid"):
            return False, str(st.get("message") or "Chưa kích hoạt Key bản quyền!"), st
        unlocked = st.get("unlocked_channels") or []
        if target_ck not in unlocked:
            ch_label = get_channel_metadata(target_ck)["short_label"]
            cur_labels = ", ".join(st.get("unlocked_labels") or unlocked)
            need_hint = "DRAMA-... (Nhật)" if target_ck == "nhat_drama" else "MEXICO-... (Ông Già Mexico)"
            msg = (
                f"🔒 Bạn đang chọn [{ch_label}], nhưng Key hiện tại chỉ mở khóa [{cur_labels}]. "
                f"Vui lòng nhập thêm Key {need_hint} hoặc Key STUDIO-... (Cả 2 Key)!"
            )
            return False, msg, st
        return True, "", st


def get_license_manager(root_dir: Optional[Path] = None, app_role: str = "studio") -> UnifiedLicenseManager:
    base = Path(root_dir) if root_dir is not None else Path(__file__).resolve().parent.parent
    return UnifiedLicenseManager(base, app_role=app_role)
