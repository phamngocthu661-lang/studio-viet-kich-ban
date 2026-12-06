# -*- coding: utf-8 -*-
"""
Module dùng chung cho tính năng:
1. Gắn Project ChatGPT theo từng tài khoản (per-account Project binding, tránh dùng nhầm Project của nick cũ).
2. Xuất bảng tiêu đề đã lưu ở máy (`BANG_TIEU_DE_DA_LUU.txt`) và tự động tải lên Project mới (2 tầng: Project Files -> Seed Chat fallback), chỉ tải 1 lần mỗi Project.
3. Phát hiện tài khoản hết hạn / đăng xuất / Rate limit / Project không truy cập được (404) để tự động xoay sang tài khoản khác đang đăng nhập, tạo Project mới, nạp bảng tiêu đề đã lưu và chạy tiếp liền mạch.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import inspect
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from shared import shared_chatgpt_profiles as scp

_CG_PROJECT_URL_RE = re.compile(
    r"^https://(?:chatgpt\.com|chat\.openai\.com)/g/(?:g-p-[A-Za-z0-9_-]+(?:/project)?|[A-Za-z0-9_-]+/project)/?$",
    flags=re.IGNORECASE,
)

_EXPIRY_AUTH_PATTERNS = re.compile(
    r"(?:"
    r"auth/login|auth\.openai\.com|auth0\.openai\.com|"
    r"chưa\s*đăng\s*nhập|hết\s*hạn|đăng\s*nhập\s*lại|session\s*expired|token\s*expired|"
    r"please\s+log\s+in|log\s+in\s+to\s+continue|sign\s+in\s+to\s+continue|"
    r"subscription\s+(?:expired|inactive|ended)|your\s+session\s+has\s+expired|"
    r"plus\s+subscription\s+required"
    r")",
    flags=re.IGNORECASE,
)

_PROJECT_INACCESSIBLE_PATTERNS = re.compile(
    r"(?:"
    r"project\s+not\s+found|conversation\s+not\s+found|unable\s+to\s+load\s+(?:project|gizmo)|"
    r"gizmo\s+not\s+found|cannot\s+access\s+project|không\s+truy\s+cập\s+được\s+project|"
    r"project\s+không\s+tồn\s+tại|404\s+not\s+found|this\s+project\s+(?:is\s+)?(?:unavailable|private)"
    r")",
    flags=re.IGNORECASE,
)

_RATE_LIMIT_TEXT_PATTERNS = re.compile(
    r"(?:"
    r"AccountRateLimitError|rate\s+limit|usage\s+cap|message\s+cap|"
    r"reached\s+(?:your|the)(?:\s+\w+){0,3}\s+(?:limit|cap|quota)|"
    r"hit\s+(?:your|the)(?:\s+\w+){0,3}\s+(?:limit|cap|quota)|"
    r"too\s+many\s+requests|đã\s+đạt\s+giới\s+hạn|vượt\s+quá\s+giới\s+hạn|hết\s+quota"
    r")",
    flags=re.IGNORECASE,
)


def normalize_project_url(url: Any) -> str:
    """Chuẩn hóa URL Project ChatGPT Web (cắt query/fragment và dấu `/` cuối)."""
    raw = str(url or "").strip().split("#")[0].split("?")[0].rstrip("/")
    return raw


def is_valid_cg_project_url(url: Any) -> bool:
    """Kiểm tra URL có đúng định dạng ChatGPT Project (`/g/g-p-.../project`) không."""
    u = normalize_project_url(url)
    if not u:
        return False
    return bool(_CG_PROJECT_URL_RE.match(u))


def ensure_title_project_config_fields(
    cfg: Dict[str, Any],
    *,
    default_acc: str = "acc_1",
) -> Dict[str, Any]:
    """Đảm bảo config Title Engine có đủ các trường theo dõi Project theo từng tài khoản."""
    out = dict(cfg or {})
    acc = str(out.get("chatgpt_acc_id") or default_acc).strip() or default_acc
    out["chatgpt_acc_id"] = acc
    out["auto_rotate_account"] = bool(out.get("auto_rotate_account", True))
    out["auto_upload_archive_on_new_project"] = bool(out.get("auto_upload_archive_on_new_project", True))

    raw_map = out.get("title_projects_by_acc")
    proj_map: Dict[str, str] = {}
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            kk = str(k or "").strip()
            vv = normalize_project_url(v)
            if kk and is_valid_cg_project_url(vv):
                proj_map[kk] = vv

    cur_url = normalize_project_url(out.get("title_project_url"))
    owner_acc = str(out.get("title_project_acc_id") or "").strip()

    # Tương thích ngược với config cũ chưa từng lưu title_project_acc_id
    if is_valid_cg_project_url(cur_url):
        if not owner_acc and acc not in proj_map:
            owner_acc = acc
        if owner_acc and owner_acc not in proj_map:
            proj_map[owner_acc] = cur_url
    else:
        cur_url = proj_map.get(acc, "")
        if cur_url:
            owner_acc = acc

    out["title_projects_by_acc"] = proj_map
    out["title_project_acc_id"] = owner_acc
    out["title_project_url"] = cur_url

    raw_id_map = out.get("title_project_identities")
    id_map: Dict[str, Dict[str, str]] = {}
    if isinstance(raw_id_map, dict):
        for k, v in raw_id_map.items():
            kk = str(k or "").strip()
            if kk and isinstance(v, dict):
                id_map[kk] = {
                    "project_url": normalize_project_url(v.get("project_url")),
                    "owner_email": str(v.get("owner_email") or "").strip().lower(),
                    "owner_user_id": str(v.get("owner_user_id") or "").strip(),
                    "owner_identity": str(v.get("owner_identity") or "").strip().lower(),
                }
    out["title_project_identities"] = id_map

    raw_by_id = out.get("title_projects_by_identity")
    by_id_map: Dict[str, str] = {}
    if isinstance(raw_by_id, dict):
        for k, v in raw_by_id.items():
            kk = str(k or "").strip().lower()
            vv = normalize_project_url(v)
            if kk and is_valid_cg_project_url(vv):
                by_id_map[kk] = vv
    out["title_projects_by_identity"] = by_id_map

    raw_synced = out.get("synced_title_projects")
    synced_map: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw_synced, dict):
        for k, v in raw_synced.items():
            nk = normalize_project_url(k)
            if nk and isinstance(v, dict):
                synced_map[nk] = dict(v)
    out["synced_title_projects"] = synced_map
    return out


def resolve_project_url_for_account(
    cfg: Dict[str, Any],
    acc_id: str,
    *,
    current_email: str = "",
    current_user_id: str = "",
    current_identity: str = "",
) -> str:
    """
    Lấy URL Project thuộc đúng `acc_id` VÀ đúng Email/Identity hiện tại của tài khoản đó.
    Nếu cùng slot `acc_id` nhưng đang đăng nhập Email khác với chủ Project cũ -> trả `""` (hoặc URL riêng của Email mới nếu đã từng tạo),
    tuyệt đối KHÔNG dùng lại URL Project của Email cũ!
    """
    norm_cfg = ensure_title_project_config_fields(cfg)
    target = str(acc_id or norm_cfg.get("chatgpt_acc_id") or "acc_1").strip() or "acc_1"
    proj_map = norm_cfg.get("title_projects_by_acc") or {}
    mapped = normalize_project_url(proj_map.get(target))
    cur_url = normalize_project_url(norm_cfg.get("title_project_url"))
    owner = str(norm_cfg.get("title_project_acc_id") or "").strip()

    cand = ""
    if is_valid_cg_project_url(mapped):
        cand = mapped
    elif is_valid_cg_project_url(cur_url) and (not owner or owner == target):
        cand = cur_url

    cur_em = str(current_email or "").strip().lower()
    cur_uid = str(current_user_id or "").strip()
    cur_ident = str(current_identity or "").strip().lower() or scp.build_account_identity_key(cur_em, cur_uid)
    if not (cur_em or cur_uid or cur_ident):
        saved_id = scp.get_account_saved_identity(target)
        cur_em = saved_id.get("user_email", "")
        cur_uid = saved_id.get("user_id", "")
        cur_ident = saved_id.get("identity_key", "")

    if cur_em or cur_uid or cur_ident:
        rec = (norm_cfg.get("title_project_identities") or {}).get(target) or {}
        st_em = str(rec.get("owner_email") or "")
        st_uid = str(rec.get("owner_user_id") or "")
        st_ident = str(rec.get("owner_identity") or "")
        matched, _diff = scp.identities_match(st_em, st_uid, st_ident, cur_em, cur_uid, cur_ident)
        if not matched:
            by_id = norm_cfg.get("title_projects_by_identity") or {}
            alt_url = normalize_project_url(by_id.get(cur_ident) or by_id.get(cur_em) or "")
            return alt_url if is_valid_cg_project_url(alt_url) else ""

    return cand


def bind_project_url_to_account(
    cfg: Dict[str, Any],
    acc_id: str,
    project_url: str,
    *,
    owner_email: str = "",
    owner_user_id: str = "",
    owner_identity: str = "",
) -> Dict[str, Any]:
    """Gắn chặt URL Project mới vào tài khoản `acc_id` VÀ danh tính Email/User thật trong config dict."""
    out = ensure_title_project_config_fields(cfg, default_acc=acc_id)
    target = str(acc_id or "acc_1").strip() or "acc_1"
    nurl = normalize_project_url(project_url)
    out["chatgpt_acc_id"] = target
    if is_valid_cg_project_url(nurl):
        out["title_project_url"] = nurl
        out["title_project_acc_id"] = target
        proj_map = dict(out.get("title_projects_by_acc") or {})
        proj_map[target] = nurl
        out["title_projects_by_acc"] = proj_map

        em = str(owner_email or "").strip().lower()
        uid = str(owner_user_id or "").strip()
        ident = str(owner_identity or "").strip().lower()
        if not (em or uid or ident):
            saved_id = scp.get_account_saved_identity(target)
            em = saved_id.get("user_email", "")
            uid = saved_id.get("user_id", "")
            ident = saved_id.get("identity_key", "")
        if not ident:
            ident = scp.build_account_identity_key(em, uid)
        if em or uid or ident:
            id_map = dict(out.get("title_project_identities") or {})
            id_map[target] = {
                "project_url": nurl,
                "owner_email": em,
                "owner_user_id": uid,
                "owner_identity": ident,
            }
            out["title_project_identities"] = id_map
            if ident:
                by_id = dict(out.get("title_projects_by_identity") or {})
                by_id[ident] = nurl
                out["title_projects_by_identity"] = by_id
    return out


def apply_title_project_config_updates(
    cur_cfg: Dict[str, Any],
    updates: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Áp dụng cập nhật từ UI/API vào config Title Engine sao cho khi đổi tài khoản (`chatgpt_acc_id`),
    Project URL tự động chuyển sang Project của tài khoản mới (hoặc để trống để tạo mới),
    không bao giờ giữ nhầm URL riêng của tài khoản cũ.
    """
    cur = ensure_title_project_config_fields(cur_cfg)
    old_acc = str(cur.get("chatgpt_acc_id") or "acc_1").strip() or "acc_1"
    old_url = normalize_project_url(cur.get("title_project_url"))

    if "auto_rotate_account" in updates:
        cur["auto_rotate_account"] = bool(updates["auto_rotate_account"])
    if "auto_upload_archive_on_new_project" in updates:
        cur["auto_upload_archive_on_new_project"] = bool(updates["auto_upload_archive_on_new_project"])

    if "title_projects_by_acc" in updates and isinstance(updates["title_projects_by_acc"], dict):
        merged_map = dict(cur.get("title_projects_by_acc") or {})
        for k, v in updates["title_projects_by_acc"].items():
            kk = str(k or "").strip()
            vv = normalize_project_url(v)
            if kk:
                if is_valid_cg_project_url(vv):
                    merged_map[kk] = vv
                elif vv == "":
                    merged_map.pop(kk, None)
        cur["title_projects_by_acc"] = merged_map

    new_acc = old_acc
    acc_changed = False
    if "chatgpt_acc_id" in updates:
        cand_acc = str(updates["chatgpt_acc_id"] or "").strip()
        if cand_acc:
            acc_changed = cand_acc != old_acc
            new_acc = cand_acc
            cur["chatgpt_acc_id"] = new_acc

    if "title_project_url" in updates:
        cand_url = normalize_project_url(updates.get("title_project_url"))
        if acc_changed and cand_url == old_url:
            # UI vẫn còn giữ text URL của tài khoản cũ lúc bấm Lưu sau khi đổi Nick -> tự đổi sang URL của Nick mới
            resolved = resolve_project_url_for_account(cur, new_acc)
            cur["title_project_url"] = resolved
            cur["title_project_acc_id"] = new_acc if resolved else ""
        elif cand_url == "":
            cur["title_project_url"] = ""
            if str(cur.get("title_project_acc_id") or "") == new_acc:
                cur["title_project_acc_id"] = ""
            proj_map = dict(cur.get("title_projects_by_acc") or {})
            proj_map.pop(new_acc, None)
            cur["title_projects_by_acc"] = proj_map
        elif is_valid_cg_project_url(cand_url):
            cur = bind_project_url_to_account(cur, new_acc, cand_url)
    elif acc_changed:
        resolved = resolve_project_url_for_account(cur, new_acc)
        cur["title_project_url"] = resolved
        cur["title_project_acc_id"] = new_acc if resolved else ""

    return ensure_title_project_config_fields(cur, default_acc=new_acc)


def is_project_synced(cfg: Dict[str, Any], project_url: str) -> bool:
    """Kiểm tra Project URL hiện tại đã từng được nạp bảng tiêu đề ít nhất 1 lần chưa."""
    norm_url = normalize_project_url(project_url)
    if not norm_url:
        return False
    synced = (cfg or {}).get("synced_title_projects") or {}
    rec = synced.get(norm_url)
    return isinstance(rec, dict) and bool(rec.get("synced_at"))


def record_project_synced(
    cfg: Dict[str, Any],
    project_url: str,
    acc_id: str,
    *,
    count: int,
    sha256: str,
    method: str,
    file_name: str = "BANG_TIEU_DE_DA_LUU.txt",
) -> Dict[str, Any]:
    """Ghi nhận Project URL đã nạp xong bảng tiêu đề để tránh nạp trùng ở các lần sau."""
    out = ensure_title_project_config_fields(cfg, default_acc=acc_id)
    nurl = normalize_project_url(project_url)
    if nurl:
        synced = dict(out.get("synced_title_projects") or {})
        synced[nurl] = {
            "synced_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "acc_id": str(acc_id or ""),
            "count": int(count or 0),
            "sha256": str(sha256 or ""),
            "method": str(method or ""),
            "file_name": str(file_name or "BANG_TIEU_DE_DA_LUU.txt"),
        }
        out["synced_title_projects"] = synced
    return out


def is_account_or_project_expiry_error(err_or_text: Any) -> Tuple[bool, str]:
    """
    Phân loại lỗi liên quan đến tài khoản hết hạn / đăng xuất / Rate Limit hoặc Project 404 không truy cập được.
    Trả về `(True, reason_code)` với `reason_code` thuộc `RATE_LIMIT`, `AUTH_EXPIRED`, `PROJECT_INACCESSIBLE`.
    """
    if err_or_text is None:
        return False, ""
    cls_name = type(err_or_text).__name__
    msg = str(err_or_text or "")
    combined = f"{cls_name} {msg}"
    if cls_name == "AccountRateLimitError" or _RATE_LIMIT_TEXT_PATTERNS.search(combined):
        return True, "RATE_LIMIT"
    if _PROJECT_INACCESSIBLE_PATTERNS.search(combined):
        return True, "PROJECT_INACCESSIBLE"
    if _EXPIRY_AUTH_PATTERNS.search(combined):
        return True, "AUTH_EXPIRED"
    return False, ""


def _pick_item_title(it: Dict[str, Any], prefer_lang: str = "JP") -> str:
    if prefer_lang.upper() == "MX":
        return str(it.get("title_es") or it.get("title_ja") or it.get("title") or "").strip()
    return str(it.get("title_ja") or it.get("title_es") or it.get("title") or "").strip()


def build_saved_titles_table_content(
    archive_items: Iterable[Dict[str, Any]],
    *,
    channel_label: str,
    lang_label: str = "JP",
    max_items: int = 4000,
) -> Tuple[str, int, str]:
    """
    Tạo nội dung chuẩn Bảng Tiêu Đề Đã Lưu ở máy để upload vào Project ChatGPT mới.
    Gồm đầy đủ tiêu đề gốc, bản dịch tiếng Việt, nhánh/pillar, motif/style, điểm và trạng thái.
    """
    items_list = [it for it in (archive_items or []) if isinstance(it, dict)]
    # Sắp xếp mới nhất / mã lớn lên trước để phần đầu file chứa dữ liệu gần đây nhất
    items_list.sort(
        key=lambda x: (str(x.get("created_at") or ""), str(x.get("story_id") or "")),
        reverse=True,
    )

    seen_norms: Set[str] = set()
    rows: List[str] = []
    for it in items_list:
        title = _pick_item_title(it, prefer_lang=lang_label)
        if not title:
            continue
        tnorm = re.sub(r"\s+", " ", str(it.get("title_norm") or title)).strip().lower()
        if not tnorm or tnorm in seen_norms:
            continue
        seen_norms.add(tnorm)

        sid = str(it.get("story_id") or it.get("title_id") or f"T{len(rows)+1:04d}").strip()
        status = str(it.get("status") or "SAVED").strip().upper()
        pillar = str(it.get("pillar") or it.get("branch") or "-").strip()
        style = str(it.get("style_id") or "").strip()
        motif = str(it.get("motif_code") or "").strip()
        score = it.get("score_total") or it.get("score") or ""
        vi = re.sub(r"\s+", " ", str(it.get("title_vi") or it.get("premise_vi") or "")).strip()
        if len(vi) > 120:
            vi = vi[:117] + "..."
        fp = it.get("fingerprint") if isinstance(it.get("fingerprint"), dict) else {}
        roles = re.sub(r"\s+", " ", str(fp.get("character_roles") or "")).strip()[:80]

        meta_parts = [sid, status]
        if score != "":
            meta_parts.append(f"Score:{score}")
        if pillar and pillar != "-":
            meta_parts.append(f"Pillar:{pillar}")
        if style:
            meta_parts.append(f"Style:{style}")
        if motif:
            meta_parts.append(f"Motif:{motif}")

        line = f"#{len(rows)+1:04d} | {' | '.join(meta_parts)} | Title: {title}"
        if vi:
            line += f" | VI: {vi}"
        if roles:
            line += f" | Cast: {roles}"
        rows.append(line)
        if len(rows) >= max_items:
            break

    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    header = [
        f"=== BANG TIEU DE DA LUU O MAY — {channel_label} ({lang_label}) ===",
        f"Ngay xuat: {now_str}",
        f"Tong so tieu de duy nhat: {len(rows)}",
        "QUY TAC BAT BUOC CHO PROJECT CHATGPT:",
        "1. Day la toan bo danh sach tieu de va mo-tip da tao/da luu trong may tinh.",
        "2. Khi nhan lenh tao tieu de moi trong Project nay, TUYET DOI KHONG lap lai tieu de, nhan vat trung khung, vat chung trung hop, hay mo-tip cot truyen giong bat ky dong nao duoi day.",
        "3. Luon uu tien bien the moi (khac khung canh, khac nghe nghiep, khac vat chung, khac cau truc loi thoai) so voi toan bo danh sach nay.",
        "=" * 72,
        "",
    ]
    if not rows:
        header.append("(Hien tai kho tieu de tren may chua co ban ghi nao; hay tao tieu de moi hoan toan.)")

    full_text = "\n".join(header + rows) + "\n"
    sha256_hex = hashlib.sha256(full_text.encode("utf-8")).hexdigest()
    return full_text, len(rows), sha256_hex


def export_saved_titles_table_file(
    output_path: Path,
    archive_items: Iterable[Dict[str, Any]],
    *,
    channel_label: str,
    lang_label: str = "JP",
) -> Dict[str, Any]:
    """Xuất file `BANG_TIEU_DE_DA_LUU.txt` (atomic write) từ toàn bộ Archive đã lưu trên máy."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text_content, count, sha256_hex = build_saved_titles_table_content(
        archive_items,
        channel_label=channel_label,
        lang_label=lang_label,
    )
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    raw_bytes = text_content.encode("utf-8")
    with open(tmp_path, "wb") as f:
        f.write(raw_bytes)
    os.replace(str(tmp_path), str(target))
    return {
        "path": str(target),
        "file_name": target.name,
        "count": count,
        "sha256": sha256_hex,
        "bytes": len(raw_bytes),
    }


def _get_ordered_account_ids(cgweb_module: Any, preferred_acc_id: str, exclude_accs: Set[str]) -> List[str]:
    cfg_dict = getattr(cgweb_module, "ACCOUNTS_CONFIG", None)
    all_ids: List[str] = list(cfg_dict.keys()) if isinstance(cfg_dict, dict) and cfg_dict else [f"acc_{i}" for i in range(1, 6)]
    ordered: List[str] = []
    if preferred_acc_id and preferred_acc_id in all_ids and preferred_acc_id not in exclude_accs:
        ordered.append(preferred_acc_id)
    for aid in all_ids:
        if aid not in exclude_accs and aid not in ordered:
            ordered.append(aid)
    return ordered


def find_next_logged_in_account(
    cgweb_module: Any,
    preferred_acc_id: str,
    *,
    exclude_accs: Optional[Set[str]] = None,
    force_refresh_status: bool = True,
) -> Tuple[Optional[str], Dict[str, Dict[str, Any]]]:
    """
    Tìm tài khoản ChatGPT khả dụng tiếp theo (ưu tiên `preferred_acc_id` nếu còn sống & đã đăng nhập,
    ngược lại tự động xoay sang tài khoản khác đã mở/đã đăng nhập và không bị Cooldown).
    Trả về `(acc_id_or_None, status_map)`.
    """
    excl = set(exclude_accs or set())
    ordered = _get_ordered_account_ids(cgweb_module, str(preferred_acc_id or "").strip(), excl)
    if not ordered:
        return None, {}

    is_cd_fn = getattr(cgweb_module, "is_account_in_cooldown", None)
    ready_no_cd: List[str] = []
    for aid in ordered:
        if callable(is_cd_fn):
            try:
                in_cd, _, _ = is_cd_fn(aid)
                if in_cd:
                    continue
            except Exception:
                pass
        ready_no_cd.append(aid)

    candidates = ready_no_cd or ordered
    status_map: Dict[str, Dict[str, Any]] = {}
    check_all_fn = getattr(cgweb_module, "check_all_web_accounts_status", None)
    if callable(check_all_fn):
        try:
            res = check_all_fn(force_refresh=force_refresh_status)
            if isinstance(res, dict) and isinstance(res.get("accounts"), dict):
                status_map = dict(res.get("accounts") or {})
        except Exception:
            status_map = {}

    if status_map:
        # Ưu tiên nick đã logged_in=True; loại ngay nick bị báo rõ logged_in=False (khi status_map có thông tin cho nick đó)
        logged_in_cands = [
            aid for aid in candidates
            if status_map.get(aid, {}).get("logged_in") is True
        ]
        if logged_in_cands:
            return logged_in_cands[0], status_map
        # Nếu Chrome đang đóng hết: chỉ bật tối đa 1 nick dự phòng cho Title Engine (không mở hàng loạt Chrome)
        if hasattr(cgweb_module, "ensure_all_saved_chatgpt_accounts_open"):
            try:
                opened = list(
                    scp.call_ensure_chatgpt_accounts_for_jobs(
                        cgweb_module,
                        max_accounts=1,
                        run_hidden=False,
                    )
                    or []
                )
                for aid in candidates:
                    if aid in opened:
                        return aid, status_map
            except Exception:
                pass
        # Loại bỏ các nick chắc chắn đang mở Chrome nhưng chưa đăng nhập ChatGPT
        explicit_logged_out = {
            aid for aid in candidates
            if status_map.get(aid, {}).get("browser_open") and status_map.get(aid, {}).get("logged_in") is False
        }
        remaining = [aid for aid in candidates if aid not in explicit_logged_out]
        return (remaining[0] if remaining else None), status_map

    return candidates[0], status_map


def upload_file_to_project_or_seed_chat(
    session: Any,
    file_path: str,
    project_url: str,
    *,
    channel_label: str = "STUDIO",
    total_count: int = 0,
    step_label: str = "SYNC_TITLE_ARCHIVE",
    should_stop_cb: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """
    Tải file bảng tiêu đề lên Project ChatGPT mới theo cơ chế 2 tầng:
    - Tầng 1: Nạp thẳng vào Project Files / Sources của Project (`/g/g-p-.../project`).
    - Tầng 2 (Fallback): Đính kèm file vào 1 chat mồi đầu tiên trong chính Project đó và yêu cầu Project ghi nhớ.
    """
    fpath = str(file_path or "").strip()
    nurl = normalize_project_url(project_url)
    if not fpath or not os.path.exists(fpath):
        return {"ok": False, "method": "missing_file", "error": f"Không tìm thấy file bảng tiêu đề: {fpath}"}
    if not is_valid_cg_project_url(nurl):
        return {"ok": False, "method": "invalid_project", "error": f"URL Project không hợp lệ: {project_url}"}

    if hasattr(session, "set_project_url"):
        session.set_project_url(nurl)
    if not getattr(session, "ws_url", None) or not getattr(session, "tab_id", None):
        if hasattr(session, "open_session_tab"):
            opened = session.open_session_tab(force_new_chat=True, lock_thinking_medium=False)
            if not opened:
                return {"ok": False, "method": "open_tab_failed", "error": f"Không mở được tab ChatGPT cho {getattr(session, 'acc_id', '')}."}

    # Tầng 1: Project Files / Sources
    attach_sources_fn = getattr(session, "attach_file_to_project_sources", None)
    if callable(attach_sources_fn):
        try:
            t1_res = attach_sources_fn(fpath, project_url=nurl, should_stop_cb=should_stop_cb)
            if isinstance(t1_res, dict) and t1_res.get("ok"):
                return {
                    "ok": True,
                    "method": str(t1_res.get("method") or "project_files"),
                    "project_url": nurl,
                    "acc_id": str(getattr(session, "acc_id", "")),
                    "count": int(total_count or 0),
                }
            if isinstance(t1_res, dict) and (t1_res.get("auth_expired") or t1_res.get("not_found")):
                raise RuntimeError(f"Project hoặc tài khoản không truy cập được ({t1_res.get('error') or ''})")
        except Exception as exc:
            err_hit, _ = is_account_or_project_expiry_error(exc)
            if err_hit:
                raise

    # Tầng 2 Fallback: Đính kèm file vào chat mồi đầu tiên bên trong Project
    if hasattr(session, "start_fresh_chat"):
        _call_start_fresh_chat(session, step_name=step_label, lock_thinking_medium=False)

    seed_prompt = (
        f"Tôi đính kèm file `{Path(fpath).name}` chứa toàn bộ {int(total_count or 0)} tiêu đề đã lưu ở máy "
        f"của kênh {channel_label}. Hãy đọc và lưu làm danh sách tham chiếu loại trừ trùng lặp cho mọi lần "
        "tạo tiêu đề sau trong Project này. Trả lời ngắn gọn đúng 1 dòng: DA_TIEP_NHAN_BANG_TIEU_DE"
    )
    send_fn = getattr(session, "send_prompt_and_wait", None)
    if not callable(send_fn):
        return {"ok": False, "method": "no_send_fn", "error": "Session không hỗ trợ send_prompt_and_wait."}

    kw: Dict[str, Any] = {
        "step_label": step_label,
        "timeout_sec": 240,
        "should_stop_cb": should_stop_cb,
        "lock_thinking_medium": False,
    }
    try:
        sig = inspect.signature(send_fn)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if "attachment_path" in sig.parameters or has_varkw:
            kw["attachment_path"] = fpath
    except Exception:
        pass

    reply = send_fn(seed_prompt, **kw)
    if reply is None:
        return {"ok": False, "method": "seed_chat_empty", "error": "Không nhận được phản hồi khi nạp bảng tiêu đề ở chat mồi."}
    return {
        "ok": True,
        "method": "seed_chat_attachment" if "attachment_path" in kw else "seed_chat_prompt",
        "project_url": nurl,
        "acc_id": str(getattr(session, "acc_id", "")),
        "count": int(total_count or 0),
    }


def cdp_check_project_url_accessible(
    ws_url: str,
    project_url: str,
    *,
    eval_js_fn: Callable[..., Any],
    navigate_fn: Optional[Callable[..., Any]] = None,
    guard_url_fn: Optional[Callable[[str], str]] = None,
    navigate_first: bool = True,
    wait_sec: float = 12.0,
) -> Dict[str, Any]:
    """
    Kiểm tra Project URL trên tab Chrome đang mở có còn truy cập được không
    (hay đã bị đẩy ra trang Login/Hết hạn/404 Project not found).
    """
    nurl = normalize_project_url(project_url)
    if not ws_url or not nurl:
        return {"accessible": False, "auth_expired": False, "not_found": False, "reason": "MISSING_WS_OR_URL", "href": ""}
    if navigate_first and callable(navigate_fn):
        target_u = guard_url_fn(nurl) if callable(guard_url_fn) else nurl
        try:
            navigate_fn(ws_url, target_u, timeout=3.5)
        except Exception:
            pass
        time.sleep(0.9)

    probe_js = r"""
    (() => {
        const href = String(window.location.href || '');
        const bodyTxt = String((document.body && document.body.innerText) || '').slice(0, 1500);
        const ready = document.readyState === 'complete';
        const hasComposer = Boolean(document.querySelector(
            '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [data-composer-markdown], div[role="textbox"][contenteditable="true"], main textarea'
        ));
        const hasLoginBtn = Array.from(document.querySelectorAll('a, button')).some(el => {
            const t = (el.innerText || '').trim().toLowerCase();
            return t === 'log in' || t === 'sign in' || t.includes('log in with openai');
        });
        return { href, bodyTxt, ready, hasComposer, hasLoginBtn };
    })()
    """
    deadline = time.time() + max(3.0, float(wait_sec))
    last_probe: Dict[str, Any] = {}
    m_tok = re.search(r"/g/(g-p-[A-Za-z0-9_-]+)", nurl)
    expected_tok = m_tok.group(1) if m_tok else ""
    t_start = time.time()
    while time.time() < deadline:
        res = eval_js_fn(ws_url, probe_js, await_promise=False, timeout=3.5)
        if isinstance(res, dict):
            last_probe = res
            href = str(res.get("href") or "")
            base_href = href.split("#")[0].split("?")[0]
            body = str(res.get("bodyTxt") or "")
            if "/auth/login" in base_href or "auth.openai.com" in base_href or "auth0.openai.com" in base_href:
                return {"accessible": False, "auth_expired": True, "not_found": False, "reason": f"AUTH_REDIRECT:{base_href}", "href": href}
            if res.get("hasLoginBtn") and not res.get("hasComposer"):
                return {"accessible": False, "auth_expired": True, "not_found": False, "reason": "LOGIN_WALL_DETECTED", "href": href}
            matched, rcode = is_account_or_project_expiry_error(body)
            if matched:
                return {
                    "accessible": False,
                    "auth_expired": rcode == "AUTH_EXPIRED",
                    "not_found": rcode == "PROJECT_INACCESSIBLE",
                    "reason": rcode,
                    "href": href,
                }
            if res.get("ready") and expected_tok and expected_tok not in base_href and base_href.startswith("https://chatgpt.com") and (time.time() - t_start >= 1.6):
                return {
                    "accessible": False,
                    "auth_expired": False,
                    "not_found": True,
                    "reason": f"PROJECT_REDIRECTED_AWAY:{base_href}",
                    "href": href,
                }
            if res.get("ready") and (res.get("hasComposer") or "/g/" in base_href):
                if not expected_tok or expected_tok in base_href:
                    return {"accessible": True, "auth_expired": False, "not_found": False, "reason": "OK", "href": href}
        time.sleep(0.5)

    href = str(last_probe.get("href") or "")
    return {
        "accessible": bool(last_probe.get("hasComposer")),
        "auth_expired": False,
        "not_found": False,
        "reason": "TIMEOUT_OR_READY" if not last_probe.get("hasComposer") else "OK",
        "href": href,
    }


def cdp_attach_local_file(
    ws_url: str,
    file_path: str,
    *,
    ws_connect_fn: Callable[..., Any],
    send_cmd_fn: Callable[..., Dict[str, Any]],
    eval_js_fn: Callable[..., Any],
    ws_lock: Any,
    real_click_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    prefer_dialog_only: bool = False,
    timeout_sec: float = 25.0,
) -> Dict[str, Any]:
    """
    Đính kèm 1 file bất kỳ từ máy local vào ChatGPT qua CDP `DOM.setFileInputFiles`.
    Hỗ trợ chờ React hoàn tất upload file và xác nhận chip file đã xuất hiện.
    """
    abs_path = os.path.abspath(str(file_path or "").strip())
    if not ws_url:
        return {"ok": False, "error": "MISSING_WS_URL"}
    if not abs_path or not os.path.exists(abs_path):
        return {"ok": False, "error": f"FILE_NOT_FOUND:{abs_path}"}
    fname = os.path.basename(abs_path)
    ext = os.path.splitext(fname)[1].lower()

    # Kiểm tra trước xem đã có input[type="file"] trong DOM chưa; nếu chưa thì thử bấm nút Attach / Add files
    js_count_inputs = (
        "document.querySelectorAll('[role=\"dialog\"] input[type=\"file\"]').length"
        if prefer_dialog_only
        else "document.querySelectorAll('input[type=\"file\"]').length"
    )
    cnt = eval_js_fn(ws_url, js_count_inputs, await_promise=False, timeout=2.5)
    if not cnt and not prefer_dialog_only and callable(real_click_fn):
        js_find_attach = r"""
        (() => {
            const sels = [
                'button[data-testid="composer-attach-button"]',
                'button[aria-label*="Attach" i]',
                'button[aria-label*="Upload" i]',
                'button[aria-label*="Add files" i]',
                'button[aria-label*="Đính kèm" i]'
            ];
            for (const s of sels) {
                const btn = document.querySelector(s);
                if (btn) {
                    const r = btn.getBoundingClientRect();
                    if (r.width > 4 && r.height > 4) {
                        return { found: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: s };
                    }
                }
            }
            return { found: false };
        })()
        """
        try:
            real_click_fn(ws_url, js_find_attach, timeout=3.0)
            time.sleep(0.4)
        except Exception:
            pass

    node_set_ok = False
    chosen_node_id = None
    last_err = ""
    selector = '[role="dialog"] input[type="file"]' if prefer_dialog_only else 'input[type="file"]'

    with ws_lock:
        try:
            with ws_connect_fn(ws_url, open_timeout=4.0, close_timeout=2.0, max_size=16 * 1024 * 1024) as ws:
                base_id = int(time.time() * 1000) % 800000 + 500
                send_cmd_fn(ws, base_id, "DOM.enable", {}, timeout=3.0)
                doc_resp = send_cmd_fn(ws, base_id + 1, "DOM.getDocument", {"depth": -1, "pierce": True}, timeout=5.0)
                root_id = int(((doc_resp.get("result") or {}).get("root") or {}).get("nodeId") or 0)
                if not root_id:
                    return {"ok": False, "error": "DOM_ROOT_MISSING"}

                q_resp = send_cmd_fn(
                    ws,
                    base_id + 2,
                    "DOM.querySelectorAll",
                    {"nodeId": root_id, "selector": selector},
                    timeout=4.0,
                )
                node_ids = list((q_resp.get("result") or {}).get("nodeIds") or [])
                if not node_ids and prefer_dialog_only:
                    return {"ok": False, "error": "NO_DIALOG_FILE_INPUT"}
                if not node_ids:
                    return {"ok": False, "error": "NO_FILE_INPUT_IN_DOM"}

                # Ưu tiên input không bị khóa accept="image/*" khi upload file .txt/.csv/.json
                best_nid = node_ids[0]
                for idx_n, nid in enumerate(node_ids):
                    attrs_resp = send_cmd_fn(ws, base_id + 10 + idx_n, "DOM.getAttributes", {"nodeId": nid}, timeout=2.5)
                    attrs_raw = list((attrs_resp.get("result") or {}).get("attributes") or [])
                    attrs = {attrs_raw[i]: attrs_raw[i + 1] for i in range(0, len(attrs_raw) - 1, 2)}
                    acc_attr = str(attrs.get("accept") or "").lower()
                    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                        if not acc_attr or "text" in acc_attr or ".txt" in acc_attr or "*" in acc_attr or "image" not in acc_attr:
                            best_nid = nid
                            break
                    else:
                        if not acc_attr or "image" in acc_attr or "*" in acc_attr:
                            best_nid = nid
                            break

                set_resp = send_cmd_fn(
                    ws,
                    base_id + 100,
                    "DOM.setFileInputFiles",
                    {"nodeId": int(best_nid), "files": [abs_path]},
                    timeout=6.0,
                )
                if "error" in set_resp:
                    last_err = str(set_resp["error"])
                else:
                    chosen_node_id = int(best_nid)
                    node_set_ok = True
        except Exception as exc:
            last_err = str(exc)

    if not node_set_ok:
        return {"ok": False, "error": last_err or "SET_FILE_INPUT_FAILED"}

    # Đảm bảo React bắt được change/input event nếu DOM.setFileInputFiles chưa tự kích
    eval_js_fn(
        ws_url,
        f"""
        (() => {{
            const inputs = Array.from(document.querySelectorAll({json.dumps(selector)}));
            for (const inp of inputs) {{
                if (inp.files && inp.files.length > 0) {{
                    inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    inp.dispatchEvent(new Event('change', {{ bubbles: true }}));
                }}
            }}
            return inputs.length;
        }})()
        """,
        await_promise=False,
        timeout=2.5,
    )

    # Chờ ChatGPT upload file xong (hết spinner / progressbar và thấy tên file hoặc attachment badge)
    scope_expr = (
        """document.querySelector('[role="dialog"]') || document.body"""
        if prefer_dialog_only
        else """document.querySelector('form') || document.body"""
    )
    js_wait_upload = f"""
    (() => {{
        const scope = {scope_expr};
        const busy = Boolean(scope.querySelector('[role="progressbar"], [aria-busy="true"], svg.animate-spin'));
        const txt = String(scope.innerText || '');
        const hasName = txt.includes({json.dumps(fname)}) || Boolean(scope.querySelector('button[aria-label*="Remove" i], [data-testid*="attachment"]'));
        return {{ busy, hasName }};
    }})()
    """
    deadline = time.time() + max(5.0, float(timeout_sec))
    saw_chip = False
    while time.time() < deadline:
        time.sleep(0.45)
        st = eval_js_fn(ws_url, js_wait_upload, await_promise=False, timeout=2.5)
        if isinstance(st, dict):
            if st.get("hasName"):
                saw_chip = True
            if saw_chip and not st.get("busy"):
                return {"ok": True, "file_name": fname, "node_id": chosen_node_id, "method": "cdp_setFileInputFiles"}
            if not st.get("busy") and (time.time() - (deadline - float(timeout_sec))) >= 2.2:
                # Một số UI không hiển thị tên file đầy đủ ở scope, kiểm tra thêm document.body
                body_has = eval_js_fn(
                    ws_url,
                    f"(document.body && document.body.innerText || '').includes({json.dumps(fname)})",
                    await_promise=False,
                    timeout=2.0,
                )
                if body_has:
                    return {"ok": True, "file_name": fname, "node_id": chosen_node_id, "method": "cdp_setFileInputFiles"}
    return {
        "ok": bool(saw_chip),
        "file_name": fname,
        "node_id": chosen_node_id,
        "method": "cdp_setFileInputFiles_timeout" if not saw_chip else "cdp_setFileInputFiles",
        "error": "" if saw_chip else "UPLOAD_CHIP_NOT_CONFIRMED",
    }


def cdp_attach_file_to_project_sources(
    ws_url: str,
    file_path: str,
    project_url: str,
    *,
    ws_connect_fn: Callable[..., Any],
    send_cmd_fn: Callable[..., Dict[str, Any]],
    eval_js_fn: Callable[..., Any],
    navigate_fn: Callable[..., Any],
    guard_url_fn: Callable[[str], str],
    real_click_fn: Callable[..., Dict[str, Any]],
    ws_lock: Any,
    should_stop_cb: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """
    Tầng 1: Thử nạp file bảng tiêu đề trực tiếp vào mục Project Files / Sources trên trang Project (`/g/g-p-.../project`).
    Nếu UI ChatGPT không lộ bảng Sources trên trang này, trả về `ok=False` để rơi mượt sang Tầng 2 (Chat mồi).
    """
    acc_chk = cdp_check_project_url_accessible(
        ws_url,
        project_url,
        eval_js_fn=eval_js_fn,
        navigate_fn=navigate_fn,
        guard_url_fn=guard_url_fn,
        navigate_first=True,
    )
    if not acc_chk.get("accessible"):
        return {
            "ok": False,
            "method": "project_inaccessible",
            "auth_expired": bool(acc_chk.get("auth_expired")),
            "not_found": bool(acc_chk.get("not_found")),
            "error": str(acc_chk.get("reason") or "PROJECT_NOT_ACCESSIBLE"),
        }
    if should_stop_cb and should_stop_cb():
        return {"ok": False, "method": "stopped", "error": "STOPPED"}

    # Tìm nút "Files" / "Project files" / "Add files" / "Sources" bên ngoài form chat
    js_find_proj_files_btn = r"""
    (() => {
        const isVisible = (el) => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            return r.width > 6 && r.height > 6;
        };
        const candidates = Array.from(document.querySelectorAll('button, [role="button"]'));
        for (const b of candidates) {
            if (!isVisible(b) || b.closest('form')) continue;
            const txt = (b.innerText || b.getAttribute('aria-label') || '').trim().toLowerCase();
            if (!txt) continue;
            if (
                txt === 'files' ||
                txt === 'sources' ||
                txt.includes('project files') ||
                txt.includes('add files') ||
                txt.includes('upload files') ||
                txt.includes('tệp dự án') ||
                txt.includes('thêm tệp')
            ) {
                const r = b.getBoundingClientRect();
                return { found: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: txt.slice(0, 60) };
            }
        }
        return { found: false };
    })()
    """
    click_res = real_click_fn(ws_url, js_find_proj_files_btn, timeout=4.0)
    if not (isinstance(click_res, dict) and click_res.get("clicked")):
        return {"ok": False, "method": "project_files_unavailable", "error": "NO_PROJECT_FILES_BUTTON"}

    time.sleep(0.8)
    # Bên trong modal Files có thể có thêm nút "Add files"
    real_click_fn(ws_url, js_find_proj_files_btn, timeout=2.5)
    time.sleep(0.5)

    up_res = cdp_attach_local_file(
        ws_url,
        file_path,
        ws_connect_fn=ws_connect_fn,
        send_cmd_fn=send_cmd_fn,
        eval_js_fn=eval_js_fn,
        ws_lock=ws_lock,
        real_click_fn=real_click_fn,
        prefer_dialog_only=True,
        timeout_sec=25.0,
    )
    if not up_res.get("ok"):
        # Đóng dialog nếu mở dở
        try:
            eval_js_fn(
                ws_url,
                "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, bubbles: true }))",
                await_promise=False,
                timeout=1.5,
            )
        except Exception:
            pass
        return {"ok": False, "method": "project_files_upload_failed", "error": str(up_res.get("error") or "")}

    # Bấm Save / Done / Close nếu modal có nút lưu
    js_find_done = r"""
    (() => {
        const dlg = document.querySelector('[role="dialog"]');
        if (!dlg) return { found: false };
        const btns = Array.from(dlg.querySelectorAll('button'));
        for (const b of btns) {
            const t = (b.innerText || '').trim().toLowerCase();
            if (t === 'save' || t === 'done' || t === 'xong' || t === 'lưu' || b.getAttribute('aria-label') === 'Close') {
                const r = b.getBoundingClientRect();
                if (r.width > 4 && r.height > 4) {
                    return { found: true, x: r.left + r.width / 2, y: r.top + r.height / 2, label: t || 'close' };
                }
            }
        }
        return { found: false };
    })()
    """
    real_click_fn(ws_url, js_find_done, timeout=2.5)
    time.sleep(0.5)
    return {"ok": True, "method": "project_files", "file_name": up_res.get("file_name")}


def _call_start_fresh_chat(
    session: Any,
    *,
    step_name: str = "",
    lock_thinking_medium: bool = True,
) -> bool:
    """Gọi `session.start_fresh_chat(...)` an toàn với cả chữ ký đầy đủ lẫn mock đơn giản."""
    fn = getattr(session, "start_fresh_chat", None)
    if not callable(fn):
        return True
    try:
        sig = inspect.signature(fn)
        kw: Dict[str, Any] = {}
        if "step_name" in sig.parameters:
            kw["step_name"] = step_name
        if "lock_thinking_medium" in sig.parameters:
            kw["lock_thinking_medium"] = lock_thinking_medium
        res = fn(**kw)
        return True if res is None else bool(res)
    except Exception:
        return bool(fn())


def _switch_session_account_inplace(
    session: Any,
    cgweb_module: Any,
    new_acc: str,
    new_project_url: str = "",
) -> None:
    """Chuyển đổi session ChatGPT Web hiện có sang tài khoản `new_acc` tại chỗ để giữ liền mạch luồng chạy."""
    if session is None:
        return
    old_acc = str(getattr(session, "acc_id", "") or "")
    if old_acc and old_acc != new_acc:
        try:
            if hasattr(session, "close_session_tab"):
                session.close_session_tab(keep_open=False)
        except Exception:
            pass
        if hasattr(session, "excluded_accs") and isinstance(session.excluded_accs, set):
            session.excluded_accs.add(old_acc)
        session.tab_id = None
        session.ws_url = None
        session.resumed_existing_chat = False

    acc_cfg = getattr(cgweb_module, "ACCOUNTS_CONFIG", {}).get(new_acc, {})
    session.acc_id = new_acc
    if acc_cfg:
        session.cfg = acc_cfg
        session.port = acc_cfg.get("port", getattr(session, "port", 9222))
    if new_project_url and hasattr(session, "set_project_url"):
        session.set_project_url(normalize_project_url(new_project_url))
    elif old_acc != new_acc and hasattr(session, "set_project_url"):
        session.set_project_url("")


def _maybe_mark_account_unavailable(cgweb_module: Any, acc_id: str, reason: str, cooldown_sec: int = 1800) -> None:
    fn = getattr(cgweb_module, "mark_account_rate_limited", None)
    if callable(fn) and acc_id:
        try:
            fn(acc_id, reason=reason, cooldown_sec=cooldown_sec)
        except Exception:
            pass


def export_and_upload_saved_titles_for_service(
    service: Any,
    session: Any,
    project_url: str,
    *,
    acc_id: str,
    channel_label: str,
    lang_label: str = "JP",
    sync_kho_first: bool = True,
) -> Dict[str, Any]:
    """Xuất bảng tiêu đề hiện có từ `archive` (+ kho local nếu yêu cầu) rồi tải lên Project `project_url`."""
    if sync_kho_first and hasattr(service, "sync_existing_projects_and_kho"):
        try:
            service.sync_existing_projects_and_kho()
        except Exception:
            pass

    items: List[Dict[str, Any]] = []
    lock = getattr(service, "_lock", None)
    if lock is not None:
        with lock:
            items = [dict(v) for v in (getattr(service, "_archive", {}).get("items") or {}).values() if isinstance(v, dict)]
    else:
        items = [dict(v) for v in (getattr(service, "_archive", {}).get("items") or {}).values() if isinstance(v, dict)]

    out_dir = Path(getattr(service, "history_dir", Path(".")))
    export_res = export_saved_titles_table_file(
        out_dir / "BANG_TIEU_DE_DA_LUU.txt",
        items,
        channel_label=channel_label,
        lang_label=lang_label,
    )
    up_res = upload_file_to_project_or_seed_chat(
        session,
        export_res["path"],
        project_url,
        channel_label=channel_label,
        total_count=int(export_res["count"]),
        should_stop_cb=lambda: bool(getattr(service, "_should_stop", False)),
    )
    if up_res.get("ok"):
        cfg_now = ensure_title_project_config_fields(service.get_config(), default_acc=acc_id)
        updated_cfg = record_project_synced(
            cfg_now,
            project_url,
            acc_id,
            count=int(export_res["count"]),
            sha256=str(export_res["sha256"]),
            method=str(up_res.get("method") or "uploaded"),
            file_name=str(export_res["file_name"]),
        )
        service.save_config(
            {
                "chatgpt_acc_id": acc_id,
                "title_project_acc_id": acc_id,
                "title_project_url": normalize_project_url(project_url),
                "title_projects_by_acc": updated_cfg.get("title_projects_by_acc"),
                "synced_title_projects": updated_cfg.get("synced_title_projects"),
            }
        )
    return {
        **export_res,
        "upload_ok": bool(up_res.get("ok")),
        "sync_method": str(up_res.get("method") or ""),
        "sync_error": str(up_res.get("error") or ""),
    }


def ensure_title_project_for_service(
    service: Any,
    cgweb_module: Any,
    *,
    acc_id: Optional[str] = None,
    project_name: Optional[str] = None,
    force_new: bool = False,
    existing_session: Optional[Any] = None,
    sync_archive: Optional[bool] = None,
    force_sync_archive: bool = False,
    auto_rotate: Optional[bool] = None,
    channel_label: str = "STUDIO",
    lang_label: str = "JP",
    default_project_name: str = "TITLE_PROJECT",
) -> Dict[str, Any]:
    """
    Điều phối khởi tạo/kết nối Project ChatGPT riêng cho Title Engine trên cả 2 kênh:
    1. Tách riêng Project URL cho từng tài khoản (đổi Nick không dùng nhầm URL riêng của Nick cũ).
    2. Nếu Nick đang chọn hết hạn / đăng xuất / lỗi / Rate Limit và bật `auto_rotate_account`:
       tự động xoay sang Nick tiếp theo còn đăng nhập trên Chrome.
    3. Khi vừa tạo Project mới (hoặc Project mới đổi Nick chưa đồng bộ), tự động xuất bảng tiêu đề
       đã lưu ở máy (`BANG_TIEU_DE_DA_LUU.txt`) và tải lên Project đó (Tầng 1 Project Files / Tầng 2 Seed Chat).
    """
    cfg = ensure_title_project_config_fields(service.get_config())
    requested_acc = str(acc_id or cfg.get("chatgpt_acc_id") or "acc_1").strip() or "acc_1"
    proj_name = str(project_name or cfg.get("title_project_name") or default_project_name).strip()[:80] or default_project_name
    do_rotate = bool(cfg.get("auto_rotate_account", True)) if auto_rotate is None else bool(auto_rotate)
    do_sync = bool(cfg.get("auto_upload_archive_on_new_project", True)) if sync_archive is None else bool(sync_archive)

    excluded_accs: Set[str] = set()
    if existing_session is not None and isinstance(getattr(existing_session, "excluded_accs", None), set):
        excluded_accs.update(existing_session.excluded_accs)

    first_acc: Optional[str] = requested_acc
    status_map: Dict[str, Dict[str, Any]] = {}
    if do_rotate:
        picked_acc, status_map = find_next_logged_in_account(
            cgweb_module,
            requested_acc,
            exclude_accs=excluded_accs,
            force_refresh_status=False,
        )
        if picked_acc:
            first_acc = picked_acc
    if not status_map:
        check_all_fn_pre = getattr(cgweb_module, "check_all_web_accounts_status", None)
        if callable(check_all_fn_pre):
            try:
                res_pre = check_all_fn_pre(force_refresh=False)
                if isinstance(res_pre, dict) and isinstance(res_pre.get("accounts"), dict):
                    status_map = dict(res_pre.get("accounts") or {})
            except Exception:
                status_map = {}

    candidate_accs: List[str] = []
    if first_acc:
        candidate_accs.append(first_acc)
    if do_rotate:
        for extra in _get_ordered_account_ids(cgweb_module, first_acc or requested_acc, excluded_accs):
            if extra not in candidate_accs:
                # Bỏ qua các acc chắc chắn đã đăng xuất nếu Chrome đang mở và báo logged_in=False
                st_extra = status_map.get(extra) or {}
                if st_extra.get("browser_open") and st_extra.get("logged_in") is False:
                    continue
                candidate_accs.append(extra)
    if not candidate_accs:
        candidate_accs = [requested_acc]

    last_error: Optional[Exception] = None
    auto_rotated = False

    for target_acc in candidate_accs:
        if getattr(service, "_should_stop", False):
            raise RuntimeError("Đã dừng theo yêu cầu người dùng.")

        rotated_here = target_acc != requested_acc
        live_id_now = scp.extract_status_identity(status_map.get(target_acc))
        if not (live_id_now["user_email"] or live_id_now["identity_key"]):
            live_id_now = scp.get_account_saved_identity(target_acc)
        saved_url = (
            ""
            if force_new
            else resolve_project_url_for_account(
                cfg,
                target_acc,
                current_email=live_id_now["user_email"],
                current_user_id=live_id_now["user_id"],
                current_identity=live_id_now["identity_key"],
            )
        )

        # Kiểm tra nếu nick này đã có Project URL hợp lệ CÙNG EMAIL VÀ đã sync xong (trừ khi force_sync_archive)
        if saved_url and is_valid_cg_project_url(saved_url):
            need_sync = (force_sync_archive or (do_sync and not is_project_synced(cfg, saved_url)))
            if not need_sync and not rotated_here:
                if existing_session is not None:
                    _switch_session_account_inplace(existing_session, cgweb_module, target_acc, saved_url)
                if rotated_here or target_acc != cfg.get("chatgpt_acc_id"):
                    service.save_config(
                        bind_project_url_to_account(
                            cfg,
                            target_acc,
                            saved_url,
                            owner_email=live_id_now["user_email"],
                            owner_user_id=live_id_now["user_id"],
                            owner_identity=live_id_now["identity_key"],
                        )
                    )
                return {
                    "ok": True,
                    "created": False,
                    "auto_rotated": rotated_here,
                    "from_acc_id": requested_acc if rotated_here else target_acc,
                    "acc_id": target_acc,
                    "project_url": saved_url,
                    "project_name": proj_name,
                    "memory_mode": "project-only",
                    "synced": is_project_synced(cfg, saved_url),
                }

        owns_session = existing_session is None
        if existing_session is not None:
            sess = existing_session
            _switch_session_account_inplace(sess, cgweb_module, target_acc, saved_url)
        else:
            sess = cgweb_module.ChatGPTWebSession(
                project_id="TITLE_RESEARCH",
                acc_id=target_acc,
                cg_project_url=saved_url or None,
            )

        try:
            if rotated_here and hasattr(service, "_set_state"):
                service._set_state(
                    message=f"🔁 Tài khoản {requested_acc} hết hạn/không khả dụng → Tự động chuyển sang {target_acc}..."
                )
            elif hasattr(service, "_set_state"):
                service._set_state(
                    message=f"Đang kiểm tra Chrome ({target_acc}) & kết nối Project-only '{proj_name}'..."
                )

            ensure_open_fn = getattr(cgweb_module, "ensure_chrome_debug_browser_open", None)
            if callable(ensure_open_fn):
                try:
                    ensure_open_fn(
                        open_chatgpt_home=True,
                        force_bring_to_front=False,
                        acc_id=target_acc,
                        fast_if_already_open=True,
                        verify_logged_in=True,
                        close_if_logged_out=True,
                    )
                except TypeError:
                    ensure_open_fn(
                        open_chatgpt_home=True,
                        force_bring_to_front=False,
                        acc_id=target_acc,
                        fast_if_already_open=True,
                    )

            close_chrome_fn = getattr(cgweb_module, "close_account_chrome", None)
            check_all_fn = getattr(cgweb_module, "check_all_web_accounts_status", None)
            fresh_id_info = live_id_now
            if callable(check_all_fn):
                st_fresh = (check_all_fn(force_refresh=True) or {}).get("accounts", {})
                acc_st = st_fresh.get(target_acc)
                if isinstance(acc_st, dict) and acc_st.get("logged_in") is False:
                    lbl = acc_st.get("label") or target_acc
                    if callable(close_chrome_fn) and acc_st.get("browser_open"):
                        try:
                            close_chrome_fn(target_acc, reason="Title Engine kiểm tra phát hiện chưa đăng nhập")
                        except Exception:
                            pass
                    raise RuntimeError(
                        f"Tài khoản ChatGPT {lbl} chưa mở hoặc đã hết hạn đăng nhập trên Chrome."
                    )
                if isinstance(acc_st, dict) and acc_st.get("logged_in") is True:
                    ext_f = scp.extract_status_identity(acc_st)
                    if ext_f["user_email"] or ext_f["identity_key"]:
                        fresh_id_info = ext_f
                        # Kiểm tra lại saved_url bằng Email live mới phát hiện
                        if saved_url:
                            re_resolved = resolve_project_url_for_account(
                                cfg,
                                target_acc,
                                current_email=fresh_id_info["user_email"],
                                current_user_id=fresh_id_info["user_id"],
                                current_identity=fresh_id_info["identity_key"],
                            )
                            if re_resolved != saved_url:
                                if hasattr(service, "_set_state"):
                                    service._set_state(
                                        message=(
                                            f"🔄 Phát hiện {target_acc} đã đổi sang Email mới "
                                            f"({fresh_id_info['user_email'] or fresh_id_info['identity_key']}) "
                                            "→ Tự tạo Project Tìm Tiêu Đề mới & nạp lại Bảng tiêu đề!"
                                        )
                                    )
                                saved_url = re_resolved

            created_now = False
            cg_pid = ""
            # Nếu nick này đã có saved_url -> xác nhận Project URL còn mở được (không phải 404/auth_expired)
            if saved_url and is_valid_cg_project_url(saved_url):
                acc_chk_fn = getattr(sess, "check_project_url_accessible", None)
                if callable(acc_chk_fn):
                    chk = acc_chk_fn(saved_url)
                    if isinstance(chk, dict) and not chk.get("accessible"):
                        if chk.get("auth_expired"):
                            if callable(close_chrome_fn):
                                try:
                                    close_chrome_fn(target_acc, reason=str(chk.get("reason") or "Project auth expired"))
                                except Exception:
                                    pass
                            raise RuntimeError(f"Tài khoản {target_acc} hết hạn đăng nhập ({chk.get('reason')}).")
                        if chk.get("not_found"):
                            # Project cũ đã bị xóa trên ChatGPT -> tự tạo Project mới ngay trên nick này!
                            saved_url = ""

            if not saved_url or not is_valid_cg_project_url(saved_url):
                created = sess.create_project_only_on_chatgpt(
                    project_name=proj_name,
                    should_stop_cb=lambda: bool(getattr(service, "_should_stop", False)),
                )
                saved_url = normalize_project_url(created.get("project_url"))
                cg_pid = str(created.get("cg_project_id") or "")
                if not is_valid_cg_project_url(saved_url):
                    raise RuntimeError(f"URL Project ChatGPT tạo ra không hợp lệ: {saved_url}")
                created_now = True

            # Lưu binding acc_id + Email thật -> project_url
            bound_cfg = bind_project_url_to_account(
                service.get_config(),
                target_acc,
                saved_url,
                owner_email=fresh_id_info["user_email"],
                owner_user_id=fresh_id_info["user_id"],
                owner_identity=fresh_id_info["identity_key"],
            )
            bound_cfg["title_project_name"] = proj_name
            service.save_config(bound_cfg)
            if hasattr(sess, "set_project_url"):
                sess.set_project_url(saved_url)

            # Tự động xuất & nạp bảng tiêu đề đã lưu ở máy nếu vừa tạo mới / chưa từng nạp / force sync
            sync_info: Dict[str, Any] = {}
            should_upload = force_sync_archive or (do_sync and (created_now or not is_project_synced(bound_cfg, saved_url)))
            if should_upload:
                if hasattr(service, "_set_state"):
                    service._set_state(
                        message=f"📤 Đang xuất & nạp Bảng Tiêu Đề Đã Lưu lên Project mới của {target_acc}..."
                    )
                sync_info = export_and_upload_saved_titles_for_service(
                    service,
                    sess,
                    saved_url,
                    acc_id=target_acc,
                    channel_label=channel_label,
                    lang_label=lang_label,
                    sync_kho_first=True,
                )

            return {
                "ok": True,
                "created": created_now,
                "auto_rotated": rotated_here,
                "from_acc_id": requested_acc if rotated_here else target_acc,
                "acc_id": target_acc,
                "project_url": saved_url,
                "project_name": proj_name,
                "cg_project_id": cg_pid,
                "memory_mode": "project-only",
                "synced": bool(sync_info.get("upload_ok")) or is_project_synced(service.get_config(), saved_url),
                "sync_method": str(sync_info.get("sync_method") or ""),
                "synced_count": int(sync_info.get("count") or 0),
                "archive_file": str(sync_info.get("path") or ""),
            }
        except Exception as exc:
            last_error = exc
            excluded_accs.add(target_acc)
            hit_expiry, reason_code = is_account_or_project_expiry_error(exc)
            if do_rotate and (hit_expiry or rotated_here or target_acc != candidate_accs[-1]):
                _maybe_mark_account_unavailable(cgweb_module, target_acc, str(exc)[:180], cooldown_sec=1800)
                auto_rotated = True
                if owns_session:
                    try:
                        sess.close_session_tab(keep_open=False)
                    except Exception:
                        pass
                continue
            if owns_session:
                try:
                    sess.close_session_tab(keep_open=False)
                except Exception:
                    pass
            raise
        finally:
            if owns_session:
                try:
                    sess.close_session_tab(keep_open=False)
                except Exception:
                    pass

    if last_error is not None:
        raise last_error
    raise RuntimeError(
        f"Không tìm thấy tài khoản ChatGPT khả dụng (đã thử: {', '.join(candidate_accs)}). Vui lòng mở Chrome & đăng nhập ít nhất 1 tài khoản."
    )


def ask_title_ai_with_auto_failover(
    service: Any,
    cgweb_module: Any,
    nr_module: Any,
    prompt: str,
    *,
    step_label: str = "TITLE_ENGINE",
    cg_session: Optional[Any] = None,
    use_chatgpt_web: Optional[bool] = None,
    acc_id: Optional[str] = None,
    timeout_sec: int = 600,
    temperature: float = 0.45,
    channel_label: str = "STUDIO",
    lang_label: str = "JP",
    default_project_name: str = "TITLE_PROJECT",
) -> str:
    """
    Gửi prompt tạo/nghiên cứu tiêu đề qua ChatGPT Web Project hoặc 9router.
    Nếu đang chạy ChatGPT Web mà tài khoản hiện tại hết hạn / Rate Limit / Project lỗi 404:
    tự động xoay sang tài khoản khác đang đăng nhập, tạo Project mới, tải bảng tiêu đề đã lưu lên
    và thực hiện lại lệnh ngay trong phiên chạy để người dùng không bị gián đoạn.
    """
    cfg = ensure_title_project_config_fields(service.get_config())
    use_cg = bool(cfg.get("use_chatgpt_web", True)) if use_chatgpt_web is None else bool(use_chatgpt_web)
    if not use_cg:
        nr_cfg = nr_module.load_nine_router_config(service.root_dir)
        nr_cfg["timeout_sec"] = max(240, int(nr_cfg.get("timeout_sec") or 180))
        return nr_module.chat_completion(
            prompt,
            root_dir=service.root_dir,
            config=nr_cfg,
            temperature=temperature,
            max_retries=3,
            should_stop_cb=lambda: bool(getattr(service, "_should_stop", False)),
        )

    # Nếu `cg_session` đã từng xoay sang nick mới thì ưu tiên nick đang sống trên session đó
    sess_acc = str(getattr(cg_session, "acc_id", "") or "").strip() if cg_session is not None else ""
    target_acc = sess_acc or str(acc_id or cfg.get("chatgpt_acc_id") or "acc_1").strip() or "acc_1"
    do_rotate = bool(cfg.get("auto_rotate_account", True))

    owns_session = cg_session is None
    init_url = resolve_project_url_for_account(cfg, target_acc)
    sess = cg_session or cgweb_module.ChatGPTWebSession(
        project_id="TITLE_RESEARCH",
        acc_id=target_acc,
        cg_project_url=init_url or None,
    )

    max_attempts = max(1, len(getattr(cgweb_module, "ACCOUNTS_CONFIG", {}) or {"acc_1": 1})) if do_rotate else 1
    force_new_proj = False
    tried_accs: Set[str] = set()

    try:
        for attempt in range(max_attempts):
            if getattr(service, "_should_stop", False):
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")

            proj_info = ensure_title_project_for_service(
                service,
                cgweb_module,
                acc_id=target_acc,
                project_name=cfg.get("title_project_name"),
                force_new=force_new_proj,
                existing_session=sess,
                sync_archive=bool(cfg.get("auto_upload_archive_on_new_project", True)),
                auto_rotate=do_rotate,
                channel_label=channel_label,
                lang_label=lang_label,
                default_project_name=default_project_name,
            )
            active_acc = str(proj_info.get("acc_id") or getattr(sess, "acc_id", target_acc))
            proj_url = str(proj_info.get("project_url") or "")
            tried_accs.add(active_acc)

            if hasattr(sess, "set_project_url") and proj_url:
                sess.set_project_url(proj_url)

            try:
                if not _call_start_fresh_chat(sess, step_name=step_label, lock_thinking_medium=True):
                    raise RuntimeError(
                        f"Không mở được đoạn chat mới trong Project ChatGPT '{proj_url}' ({step_label})."
                    )
                return sess.send_prompt_and_wait(
                    prompt,
                    step_label=step_label,
                    timeout_sec=timeout_sec,
                    progress_cb=lambda msg, _pct: service._set_state(message=f"[{step_label}] {msg}") if hasattr(service, "_set_state") else None,
                    should_stop_cb=lambda: bool(getattr(service, "_should_stop", False)),
                    lock_thinking_medium=True,
                )
            except Exception as exc:
                hit_expiry, reason_code = is_account_or_project_expiry_error(exc)
                if not do_rotate or not hit_expiry or attempt >= max_attempts - 1:
                    raise

                # Nếu Project cũ hỏng (404) trên chính nick này -> ép tạo Project mới; nếu Limit/Hết hạn -> xoay sang nick khác
                if reason_code == "PROJECT_INACCESSIBLE":
                    force_new_proj = True
                    # Xóa URL hỏng khỏi map
                    cur_c = ensure_title_project_config_fields(service.get_config(), default_acc=active_acc)
                    pm = dict(cur_c.get("title_projects_by_acc") or {})
                    pm.pop(active_acc, None)
                    service.save_config({"title_project_url": "", "title_projects_by_acc": pm})
                    target_acc = active_acc
                    if hasattr(service, "_set_state"):
                        service._set_state(
                            message=f"⚠️ Project của {active_acc} lỗi/không truy cập được → Đang tự tạo Project mới & nạp lại bảng tiêu đề..."
                        )
                    continue

                # Tài khoản hết hạn / đăng xuất / Rate Limit -> đánh dấu & chuyển sang nick khác
                _maybe_mark_account_unavailable(cgweb_module, active_acc, str(exc)[:180], cooldown_sec=1800)
                if hasattr(sess, "excluded_accs") and isinstance(sess.excluded_accs, set):
                    sess.excluded_accs.update(tried_accs)
                next_acc, _ = find_next_logged_in_account(
                    cgweb_module,
                    "",
                    exclude_accs=tried_accs,
                    force_refresh_status=True,
                )
                if not next_acc:
                    raise RuntimeError(
                        f"Tài khoản {active_acc} hết hạn/giới hạn ({exc}) và không còn tài khoản ChatGPT nào khả dụng để xoay."
                    ) from exc

                if hasattr(service, "_set_state"):
                    service._set_state(
                        message=f"🔁 Tài khoản {active_acc} hết hạn/giới hạn → Đang đổi sang {next_acc}, tạo Project mới & tải bảng tiêu đề đã lưu..."
                    )
                force_new_proj = False
                target_acc = next_acc
                _switch_session_account_inplace(sess, cgweb_module, next_acc, "")
                cfg = ensure_title_project_config_fields(service.get_config(), default_acc=next_acc)
                continue

        raise RuntimeError(f"Không thể hoàn tất bước {step_label} trên các tài khoản ChatGPT khả dụng.")
    finally:
        if owns_session:
            try:
                sess.close_session_tab(keep_open=False)
            except Exception:
                pass


def sync_archive_to_title_project_for_service(
    service: Any,
    cgweb_module: Any,
    *,
    acc_id: Optional[str] = None,
    project_name: Optional[str] = None,
    force_new_project: bool = False,
    channel_label: str = "STUDIO",
    lang_label: str = "JP",
    default_project_name: str = "TITLE_PROJECT",
) -> Dict[str, Any]:
    """
    Hành động đồng bộ / tải Bảng Tiêu Đề Đã Lưu ở máy (`BANG_TIEU_DE_DA_LUU.txt`)
    lên Project ChatGPT hiện tại (hoặc tự tạo Project mới / xoay tài khoản nếu Nick cũ hết hạn).
    """
    return ensure_title_project_for_service(
        service,
        cgweb_module,
        acc_id=acc_id,
        project_name=project_name,
        force_new=force_new_project,
        sync_archive=True,
        force_sync_archive=True,
        channel_label=channel_label,
        lang_label=lang_label,
        default_project_name=default_project_name,
    )
