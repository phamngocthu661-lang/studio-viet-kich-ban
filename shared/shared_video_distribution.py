# -*- coding: utf-8 -*-
"""
Engine Thống Kê Nhóm/Cụm & Phân Bổ Kịch Bản Sang Nhiều Kênh YouTube (Shared cho cả 2 Kênh).
- Thống kê trực quan từng Cụm trùng (Cụm 1: 34 KB, Cụm 2: 34 KB...), Hạt Giống (<=20%), Trùng Nhẹ
  cho CẢ Check Kho Kịch Bản (latest_report) và Check Trùng Dàn Ý (latest_outline_report).
- Phân bổ kịch bản đã viết xong sang nhiều kênh (Kênh 1, Kênh 2, Kênh 3...) theo thuật toán
  Cluster-Aware Balanced Round-Robin: tự động rải đều từng Cụm sang các kênh khác nhau để
  tránh 1 kênh đăng trùng chủ đề, hỗ trợ xem trước (dry-run), xuất bundle sạch cho Render,
  gỡ phân bổ và đồng bộ badge kênh về Tab 1 (`saved_ideas.json` + `idea_info.json`).
"""

from __future__ import annotations

import csv
import json
import re
import shutil
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


_STATE_LOCK = threading.RLock()

_DEFAULT_CHANNELS: List[Dict[str, Any]] = [
    {"target_id": "kenh_1", "name": "Kênh 1", "output_dir": "", "active": True, "order": 1},
    {"target_id": "kenh_2", "name": "Kênh 2", "output_dir": "", "active": True, "order": 2},
    {"target_id": "kenh_3", "name": "Kênh 3", "output_dir": "", "active": True, "order": 3},
]

_SEED_GROUP_KEY = "__SEED_CLEAN__"
_MILD_GROUP_KEY = "__MILD_OVERLAP__"
_UNCLASSIFIED_GROUP_KEY = "__UNCLASSIFIED__"


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _slug_id(name: str, fallback: str = "kenh") -> str:
    raw = str(name or "").strip().lower()
    tr_map = str.maketrans(
        "áàảãạăắằẳẵặâấầẩẫậéèẻẽẹêếềểễệíìỉĩịóòỏõọôốồổỗộơớờởỡợúùủũụưứừửữựýỳỷỹỵđ",
        "aaaaaaaaaaaaaaaaaeeeeeeeeeeeiiiiiooooooooooooooooouuuuuuuuuuuyyyyyd",
    )
    ascii_s = raw.translate(tr_map)
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_s).strip("_")
    return slug or fallback


def _safe_folder_name(name: str, fallback: str = "KENH") -> str:
    tr_map = str.maketrans(
        "áàảãạăắằẳẵặâấầẩẫậéèẻẽẹêếềểễệíìỉĩịóòỏõọôốồổỗộơớờởỡợúùủũụưứừửữựýỳỷỹỵđ"
        "ÁÀẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬÉÈẺẼẸÊẾỀỂỄỆÍÌỈĨỊÓÒỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÚÙỦŨỤƯỨỪỬỮỰÝỲỶỸỴĐ",
        "aaaaaaaaaaaaaaaaaeeeeeeeeeeeiiiiiooooooooooooooooouuuuuuuuuuuyyyyyd"
        "AAAAAAAAAAAAAAAAAEEEEEEEEEEEIIIIIOOOOOOOOOOOOOOOOOUUUUUUUUUUUYYYYYD",
    )
    cleaned = str(name or "").strip().translate(tr_map)
    cleaned = re.sub(r"[^A-Za-z0-9_\-]+", "_", cleaned).strip("_")
    return cleaned.upper() or fallback


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def get_distribution_state_path(ctx: Dict[str, Any]) -> Path:
    """Lưu state ngay cùng thư mục với `ideas_file` để pytest (`tmp_path`) và 2 kênh cô lập 100%."""
    adas = ctx["adas_engine"]
    ideas_p = Path(adas.ideas_file)
    return ideas_p.parent / "video_distribution_state.json"


def _default_channel_root(ctx: Dict[str, Any]) -> Path:
    cs = ctx["cluster_service"]
    return Path(cs.get_classify_output_dir()) / "PHAN_BO_KENH"


def resolve_channel_output_dir(ctx: Dict[str, Any], channel_cfg: Dict[str, Any]) -> Path:
    """Xác định thư mục xuất cho 1 kênh đích (ưu tiên path tùy chỉnh; rỗng -> PHAN_BO_KENH/<TEN_KENH>)."""
    custom = str(channel_cfg.get("output_dir") or "").strip()
    if custom:
        return Path(custom).resolve()
    name_or_id = str(channel_cfg.get("name") or channel_cfg.get("target_id") or "KENH")
    return (_default_channel_root(ctx) / _safe_folder_name(name_or_id)).resolve()


def _normalize_channels(raw_channels: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_channels, list) or not raw_channels:
        return [dict(c) for c in _DEFAULT_CHANNELS]
    out: List[Dict[str, Any]] = []
    seen_ids = set()
    for idx, ch in enumerate(raw_channels, 1):
        if not isinstance(ch, dict):
            continue
        name = str(ch.get("name") or f"Kênh {idx}").strip() or f"Kênh {idx}"
        tid = str(ch.get("target_id") or "").strip() or _slug_id(name, f"kenh_{idx}")
        base_tid = tid
        suf = 2
        while tid in seen_ids:
            tid = f"{base_tid}_{suf}"
            suf += 1
        seen_ids.add(tid)
        out.append(
            {
                "target_id": tid,
                "name": name,
                "output_dir": str(ch.get("output_dir") or "").strip(),
                "active": bool(ch.get("active", True)),
                "order": int(ch.get("order") or idx),
            }
        )
    if not out:
        return [dict(c) for c in _DEFAULT_CHANNELS]
    out.sort(key=lambda x: (x["order"], x["name"]))
    return out


def load_distribution_state(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Đọc cấu hình kênh & sổ phân bổ hiện tại; tự khởi tạo Kênh 1..3 nếu chưa có."""
    with _STATE_LOCK:
        st_path = get_distribution_state_path(ctx)
        raw: Dict[str, Any] = {}
        if st_path.exists():
            try:
                loaded = json.loads(st_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}
        channels = _normalize_channels(raw.get("channels"))
        assignments = raw.get("assignments")
        if not isinstance(assignments, dict):
            assignments = {}
        history = raw.get("history")
        if not isinstance(history, list):
            history = []
        state = {
            "channels": channels,
            "assignments": assignments,
            "history": history[:30],
            "updated_at": str(raw.get("updated_at") or _now_str()),
        }
        return state


def save_distribution_state(ctx: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    with _STATE_LOCK:
        st_path = get_distribution_state_path(ctx)
        clean = {
            "channels": _normalize_channels(state.get("channels")),
            "assignments": dict(state.get("assignments") or {}),
            "history": list(state.get("history") or [])[:30],
            "updated_at": _now_str(),
        }
        _atomic_write_json(st_path, clean)
        return clean


def update_distribution_channels(ctx: Dict[str, Any], channels: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Lưu danh sách kênh phân bổ (thêm/sửa/bật-tắt/đổi folder), giữ nguyên các phân bổ đang có."""
    with _STATE_LOCK:
        state = load_distribution_state(ctx)
        normalized = _normalize_channels(channels)
        by_id = {c["target_id"]: c for c in normalized}
        for mid, rec in list((state.get("assignments") or {}).items()):
            if isinstance(rec, dict) and rec.get("target_id") in by_id:
                rec["target_name"] = by_id[rec["target_id"]]["name"]
        state["channels"] = normalized
        return save_distribution_state(ctx, state)


def _find_script_in_dir(proj_dir: Path, ma_id: str) -> Optional[Path]:
    for cand in (
        proj_dir / "script_clean.txt",
        proj_dir / f"{ma_id}_KICH_BAN.txt",
        proj_dir / f"{ma_id}_KB.txt",
        proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt",
        proj_dir / "renders" / f"{ma_id}_KB.txt",
    ):
        if cand.exists() and cand.is_file() and cand.stat().st_size > 20:
            return cand
    renders = proj_dir / "renders"
    if renders.exists() and renders.is_dir():
        txts = sorted(
            [p for p in renders.glob("*.txt") if p.is_file() and p.stat().st_size > 200 and "SEO" not in p.name.upper()],
            key=lambda p: p.stat().st_size,
            reverse=True,
        )
        if txts:
            return txts[0]
    return None


def _find_seo_in_dir(proj_dir: Path, ma_id: str) -> Optional[Path]:
    for cand in (
        proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
        proj_dir / f"{ma_id}_SEO.txt",
        proj_dir / "seo_publish_pack.txt",
        proj_dir / "renders" / f"{ma_id}_SEO.txt",
    ):
        if cand.exists() and cand.is_file() and cand.stat().st_size > 10:
            return cand
    seo_globs = sorted(proj_dir.glob("*_SEO.txt"))
    for cand in seo_globs:
        if cand.is_file() and cand.stat().st_size > 10:
            return cand
    return None


def _find_green_in_dir(proj_dir: Path) -> Optional[Path]:
    for cand in (
        proj_dir / "THUMBNAIL-NENXANH.png",
        proj_dir / "thumbnail-nenxanh.png",
    ):
        if cand.exists() and cand.is_file() and cand.stat().st_size > 10:
            return cand
    return None


def _scan_completed_scripts(ctx: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Quét toàn bộ các mã đã viết xong kịch bản (kết hợp saved_ideas + thư mục dự án trên đĩa)."""
    adas = ctx["adas_engine"]
    proj_root = Path(adas.projects_dir)
    ideas = adas.load_saved_ideas()
    by_id: Dict[str, Dict[str, Any]] = {}

    for it in ideas:
        mid = str(it.get("ma_id") or "").strip()
        if not mid:
            continue
        pdir = Path(it.get("project_dir") or (proj_root / mid))
        sc = _find_script_in_dir(pdir, mid)
        if sc is None and not it.get("has_script"):
            continue
        if sc is None:
            continue
        seo = _find_seo_in_dir(pdir, mid)
        gr = _find_green_in_dir(pdir)
        title = str(
            it.get("locked_title")
            or it.get("draft_title_ja")
            or it.get("title_es")
            or it.get("title_ja")
            or it.get("dich_y_tieu_de_vi")
            or mid
        ).strip()
        pure_chars = int(it.get("pure_char_count") or it.get("pure_chars") or 0)
        if pure_chars <= 0:
            try:
                pure_chars = len(re.sub(r"\s+", "", sc.read_text(encoding="utf-8-sig", errors="ignore")))
            except Exception:
                pure_chars = 0
        by_id[mid] = {
            "ma_id": mid,
            "dir": str(pdir.resolve()),
            "script_path": str(sc.resolve()),
            "seo_path": str(seo.resolve()) if seo else "",
            "green_path": str(gr.resolve()) if gr else "",
            "has_script": True,
            "has_seo": bool(seo or it.get("has_seo")),
            "has_green": bool(gr or it.get("has_green")),
            "title": title,
            "pure_chars": pure_chars,
        }

    if proj_root.exists():
        for d in sorted(proj_root.iterdir(), key=lambda p: p.name.lower()):
            if not d.is_dir() or d.name.startswith((".", "_")) or (d / ".deleted_by_user").exists():
                continue
            mid = d.name
            if mid in by_id:
                continue
            sc = _find_script_in_dir(d, mid)
            if sc is None:
                continue
            info: Dict[str, Any] = {}
            info_p = d / "idea_info.json"
            if info_p.exists():
                try:
                    info = json.loads(info_p.read_text(encoding="utf-8-sig"))
                except Exception:
                    info = {}
            seo = _find_seo_in_dir(d, mid)
            gr = _find_green_in_dir(d)
            title = str(
                info.get("locked_title")
                or info.get("draft_title_ja")
                or info.get("title_es")
                or info.get("title_ja")
                or mid
            ).strip()
            try:
                pure_chars = int(info.get("pure_char_count") or info.get("pure_chars") or 0)
            except Exception:
                pure_chars = 0
            if pure_chars <= 0:
                try:
                    pure_chars = len(re.sub(r"\s+", "", sc.read_text(encoding="utf-8-sig", errors="ignore")))
                except Exception:
                    pure_chars = 0
            by_id[mid] = {
                "ma_id": mid,
                "dir": str(d.resolve()),
                "script_path": str(sc.resolve()),
                "seo_path": str(seo.resolve()) if seo else "",
                "green_path": str(gr.resolve()) if gr else "",
                "has_script": True,
                "has_seo": bool(seo),
                "has_green": bool(gr),
                "title": title,
                "pure_chars": pure_chars,
            }
    return by_id


def _extract_group_catalog(
    latest_report: Optional[Dict[str, Any]],
    completed_map: Dict[str, Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Chuẩn hóa danh sách nhóm từ `latest_report` + ánh xạ `ma_id -> group_meta`."""
    rep = latest_report if isinstance(latest_report, dict) else {}
    groups = rep.get("groups") if isinstance(rep.get("groups"), list) else []

    seed_members: List[str] = []
    seed_max_pct = 0.0
    seed_folder = ""
    mild_members: List[str] = []
    mild_max_pct = 0.0
    mild_folder = ""
    clusters: List[Dict[str, Any]] = []

    for g in groups:
        if not isinstance(g, dict):
            continue
        tier = str(g.get("tier") or "")
        gtype = str(g.get("type") or "")
        members = [str(m).strip() for m in (g.get("members") or []) if str(m).strip()]
        max_pct = float(g.get("max_pct") or 0.0)
        folder = str(g.get("folder") or "").strip()
        if gtype == "cluster" or tier == "03_CUM_TRUNG":
            clusters.append(g)
        elif tier == "02_TRUNG_NHE" or gtype == "mild_overlap":
            mild_members.extend(members)
            mild_max_pct = max(mild_max_pct, max_pct)
            if folder and not mild_folder:
                mild_folder = str(Path(folder).parent)
        else:
            seed_members.extend(members)
            seed_max_pct = max(seed_max_pct, max_pct)
            if folder and not seed_folder:
                seed_folder = str(Path(folder).parent)

    catalog: List[Dict[str, Any]] = []
    item_group: Dict[str, Dict[str, Any]] = {}

    if seed_members:
        seed_dedup = list(dict.fromkeys(seed_members))
        meta_seed = {
            "group_id": _SEED_GROUP_KEY,
            "short_label": "🟢 Hạt Giống Độc Lập",
            "tier": "01_HAT_GIONG_DOC_LAP",
            "group_type": "seed_clean",
            "cluster_rank": 0,
            "members": seed_dedup,
            "best_pick": seed_dedup[0],
            "max_pct": round(seed_max_pct, 1),
            "raw_count": len(seed_dedup),
            "trimmed_count": 0,
            "folder": seed_folder,
        }
        catalog.append(meta_seed)
        for m in seed_dedup:
            item_group[m] = meta_seed

    if mild_members:
        mild_dedup = list(dict.fromkeys(mild_members))
        meta_mild = {
            "group_id": _MILD_GROUP_KEY,
            "short_label": "🟡 Trùng Nhẹ",
            "tier": "02_TRUNG_NHE",
            "group_type": "mild_overlap",
            "cluster_rank": 0,
            "members": mild_dedup,
            "best_pick": mild_dedup[0],
            "max_pct": round(mild_max_pct, 1),
            "raw_count": len(mild_dedup),
            "trimmed_count": 0,
            "folder": mild_folder,
        }
        catalog.append(meta_mild)
        for m in mild_dedup:
            item_group[m] = meta_mild

    for idx, cl in enumerate(clusters, 1):
        members = list(dict.fromkeys(str(m).strip() for m in (cl.get("members") or []) if str(m).strip()))
        if not members:
            continue
        gid = str(cl.get("group_id") or f"CUM_{idx:03d}")
        m_num = re.search(r"CUM_(\d+)", gid)
        cl_num = int(m_num.group(1)) if m_num else idx
        best_pick = str(cl.get("best_pick") or members[0]).strip() or members[0]
        ordered = [best_pick] + [m for m in members if m != best_pick]
        meta_cl = {
            "group_id": gid,
            "short_label": f"🔴 Cụm {cl_num} (CUM_{cl_num:03d})",
            "tier": "03_CUM_TRUNG",
            "group_type": "cluster",
            "cluster_rank": cl_num,
            "members": ordered,
            "best_pick": best_pick,
            "max_pct": round(float(cl.get("max_pct") or 0.0), 1),
            "raw_count": int(cl.get("raw_count") or len(ordered)),
            "trimmed_count": len(cl.get("trimmed_ids") or []),
            "folder": str(cl.get("folder") or "").strip(),
        }
        catalog.append(meta_cl)
        for m in ordered:
            item_group[m] = meta_cl

    unclassified = sorted([mid for mid in completed_map if mid not in item_group])
    if unclassified:
        meta_unc = {
            "group_id": _UNCLASSIFIED_GROUP_KEY,
            "short_label": "⚪ Chưa Check Phân Cụm",
            "tier": "00_CHUA_PHAN_LOAI",
            "group_type": "unclassified",
            "cluster_rank": 9999,
            "members": unclassified,
            "best_pick": unclassified[0],
            "max_pct": 0.0,
            "raw_count": len(unclassified),
            "trimmed_count": 0,
            "folder": "",
        }
        catalog.append(meta_unc)
        for m in unclassified:
            item_group[m] = meta_unc

    return catalog, item_group


def _channel_breakdown_for_members(
    members: Iterable[str],
    assignments: Dict[str, Any],
    completed_map: Dict[str, Any],
) -> Tuple[int, int, int, Dict[str, int]]:
    ready_cnt = 0
    assigned_cnt = 0
    unassigned_cnt = 0
    per_ch: Dict[str, int] = defaultdict(int)
    for mid in members:
        if mid in completed_map:
            ready_cnt += 1
        rec = assignments.get(mid)
        if isinstance(rec, dict) and rec.get("target_id"):
            assigned_cnt += 1
            ch_label = str(rec.get("target_name") or rec.get("target_id") or "")
            if ch_label:
                per_ch[ch_label] += 1
        elif mid in completed_map:
            unassigned_cnt += 1
    return ready_cnt, assigned_cnt, unassigned_cnt, dict(per_ch)


def build_group_stats_summary(
    ctx: Dict[str, Any],
    latest_report: Optional[Dict[str, Any]] = None,
    latest_outline_report: Optional[Dict[str, Any]] = None,
    dist_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Tổng hợp bảng thống kê nhóm/cụm dễ quản lý cho CẢ 2 màn:
    - `script_groups`: Cụm 1 (34 KB), Cụm 2 (34 KB)..., Hạt Giống (<=20%), Trùng Nhẹ, Chưa phân cụm
      + thống kê đã phân bổ / chưa phân bổ từng kênh.
    - `outline_groups`: Dàn Ý Đạt (<=30%), Cụm 1..N (check dàn ý), Trùng khác.
    """
    state = dist_state if dist_state is not None else load_distribution_state(ctx)
    assignments = state.get("assignments") or {}
    completed_map = _scan_completed_scripts(ctx)
    catalog, _ = _extract_group_catalog(latest_report, completed_map)

    script_rows: List[Dict[str, Any]] = []
    for meta in catalog:
        members = meta["members"]
        ready_cnt, assigned_cnt, unassigned_cnt, per_ch = _channel_breakdown_for_members(
            members, assignments, completed_map
        )
        script_rows.append(
            {
                "group_id": meta["group_id"],
                "short_label": meta["short_label"],
                "tier": meta["tier"],
                "group_type": meta["group_type"],
                "cluster_rank": meta["cluster_rank"],
                "count": len(members),
                "ready_script_count": ready_cnt,
                "assigned_count": assigned_cnt,
                "unassigned_count": unassigned_cnt,
                "channel_breakdown": per_ch,
                "max_pct": meta["max_pct"],
                "best_pick": meta["best_pick"],
                "members": members,
                "trimmed_count": meta["trimmed_count"],
                "folder": meta["folder"],
            }
        )

    out_rep = latest_outline_report if isinstance(latest_outline_report, dict) else {}
    outline_rows: List[Dict[str, Any]] = []
    if out_rep:
        items_ol = out_rep.get("chi_tiet_bai") or out_rep.get("items") or []
        pass_members = [
            str(it.get("ma_id") or "").strip()
            for it in items_ol
            if isinstance(it, dict)
            and (it.get("outline_pass") if "outline_pass" in it else it.get("pass"))
            and not it.get("deleted_overflow")
        ]
        pass_max = max(
            [
                float(it.get("max_pct") or 0.0)
                for it in items_ol
                if isinstance(it, dict) and (it.get("outline_pass") if "outline_pass" in it else it.get("pass"))
            ]
            or [0.0]
        )
        if pass_members or out_rep.get("so_dan_y_dat"):
            outline_rows.append(
                {
                    "group_id": "__OUTLINE_PASS__",
                    "short_label": f"🟢 Dàn Ý Đạt (≤ {out_rep.get('cluster_threshold_pct', out_rep.get('threshold_pct', 30))}%)",
                    "group_type": "outline_pass",
                    "count": len(pass_members) if items_ol else int(out_rep.get("so_dan_y_dat") or 0),
                    "max_pct": round(pass_max, 1),
                    "keep_id": pass_members[0] if pass_members else "",
                    "anchor": "",
                    "members": pass_members,
                    "refs": [],
                    "overflow_deleted_count": 0,
                    "folder": "",
                }
            )
        cl_members_seen = set(pass_members)
        for idx, cl in enumerate(out_rep.get("clusters_summary") or [], 1):
            if not isinstance(cl, dict):
                continue
            cname = str(cl.get("cluster_name") or f"CUM_{idx:03d}")
            mems = [str(m).strip() for m in (cl.get("members") or []) if str(m).strip()]
            refs = [str(r).strip() for r in (cl.get("refs") or []) if str(r).strip()]
            new_only = [m for m in mems if m not in refs]
            for m in new_only:
                cl_members_seen.add(m)
            outline_rows.append(
                {
                    "group_id": cname,
                    "short_label": f"🔴 Cụm {idx} ({cname})",
                    "group_type": "outline_cluster",
                    "count": int(cl.get("count") or len(mems)),
                    "new_count": len(new_only),
                    "ref_count": len(refs),
                    "max_pct": round(float(cl.get("max_pct") or 0.0), 1),
                    "keep_id": str(cl.get("keep_id") or ""),
                    "anchor": str(cl.get("anchor") or ""),
                    "members": mems,
                    "refs": refs,
                    "overflow_deleted_count": int(cl.get("overflow_deleted_count") or 0),
                    "folder": str(cl.get("folder") or ""),
                }
            )
        other_dup = [
            it
            for it in items_ol
            if isinstance(it, dict)
            and str(it.get("ma_id") or "").strip() not in cl_members_seen
            and not it.get("deleted_overflow")
        ]
        if other_dup:
            mems_od = [str(it.get("ma_id") or "").strip() for it in other_dup]
            max_od = max([float(it.get("max_pct") or 0.0) for it in other_dup] or [0.0])
            outline_rows.append(
                {
                    "group_id": "__OUTLINE_OTHER_DUP__",
                    "short_label": "🟡 Dàn Ý Trùng Đơn Lẻ / Khóa Lõi",
                    "group_type": "outline_other_dup",
                    "count": len(mems_od),
                    "max_pct": round(max_od, 1),
                    "keep_id": "",
                    "anchor": "",
                    "members": mems_od,
                    "refs": [],
                    "overflow_deleted_count": 0,
                    "folder": "",
                }
            )

    cluster_only = [r for r in script_rows if r["group_type"] == "cluster"]
    seed_row = next((r for r in script_rows if r["group_type"] == "seed_clean"), None)
    mild_row = next((r for r in script_rows if r["group_type"] == "mild_overlap"), None)
    uncls_row = next((r for r in script_rows if r["group_type"] == "unclassified"), None)

    total_completed = len(completed_map)
    total_assigned = sum(1 for mid in completed_map if isinstance(assignments.get(mid), dict) and assignments[mid].get("target_id"))

    return {
        "has_script_report": bool(latest_report),
        "has_outline_report": bool(latest_outline_report),
        "total_completed_scripts": total_completed,
        "total_assigned_scripts": total_assigned,
        "total_unassigned_scripts": max(0, total_completed - total_assigned),
        "kpis": {
            "total_in_report": int((latest_report or {}).get("tong_kich_ban") or 0),
            "seed_count": seed_row["count"] if seed_row else 0,
            "mild_count": mild_row["count"] if mild_row else 0,
            "cluster_count": len(cluster_only),
            "cluster_scripts_count": sum(r["count"] for r in cluster_only),
            "unclassified_count": uncls_row["count"] if uncls_row else 0,
            "outline_pass_count": int(out_rep.get("so_dan_y_dat") or 0),
            "outline_dup_count": int(out_rep.get("so_dan_y_trung") or 0),
            "outline_cluster_count": int(out_rep.get("so_cum_trung") or len(out_rep.get("clusters_summary") or [])),
        },
        "script_groups": script_rows,
        "outline_groups": outline_rows,
    }


def _copy_clean_render_bundle(ctx: Dict[str, Any], src_info: Dict[str, Any], dst_dir: Path) -> bool:
    """Copy bộ file sạch chuẩn Render (`THUMBNAIL-NENXANH.png`, `00_TIEU_DE_VA_SEO_YOUTUBE.txt`, `script_clean.txt`, `idea_info.json`, fingerprints)."""
    ck = ctx["channel_key"]
    ma_id = src_info["ma_id"]
    src_dir = Path(src_info["dir"])
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied = False

    keep = (
        "script_clean.txt",
        "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
        "idea_info.json",
        "dau_van_tay_noi_dung.json",
        "dau_van_tay_dan_y.json",
    )
    for fn in keep:
        sf = src_dir / fn
        if sf.exists() and sf.is_file():
            shutil.copy2(sf, dst_dir / fn)
            copied = True

    if not (dst_dir / "script_clean.txt").exists() and src_info.get("script_path"):
        sp = Path(src_info["script_path"])
        if sp.exists():
            shutil.copy2(sp, dst_dir / "script_clean.txt")
            copied = True

    if not (dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").exists() and src_info.get("seo_path"):
        seop = Path(src_info["seo_path"])
        if seop.exists():
            shutil.copy2(seop, dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt")
            copied = True

    if ck == "padre_mx" and src_info.get("green_path"):
        gp = Path(src_info["green_path"])
        if gp.exists():
            shutil.copy2(gp, dst_dir / "THUMBNAIL-NENXANH.png")
            copied = True

    return copied


def _refresh_channel_manifests(
    ctx: Dict[str, Any],
    channel_cfg: Dict[str, Any],
    assignments: Dict[str, Any],
    completed_map: Dict[str, Dict[str, Any]],
) -> Path:
    """Ghi file tổng hợp `_DANH_SACH_PHAN_BO.csv` và `.txt` trong folder kênh đích để Render/Đăng video theo đúng thứ tự chống trùng."""
    tid = channel_cfg["target_id"]
    out_root = resolve_channel_output_dir(ctx, channel_cfg)
    items = [
        dict(v)
        for v in assignments.values()
        if isinstance(v, dict) and v.get("target_id") == tid
    ]
    items.sort(key=lambda x: (int(x.get("seq_in_channel") or 999999), str(x.get("assigned_at") or ""), str(x.get("ma_id") or "")))
    if not items and not out_root.exists():
        return out_root
    out_root.mkdir(parents=True, exist_ok=True)

    csv_path = out_root / "_DANH_SACH_PHAN_BO.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["STT", "Ma_ID", "Nhom_Cum", "Loai_Nhom", "Tieu_De", "So_Ky_Tu", "Co_SEO", "Co_Nen_Xanh", "Ngay_Phan_Bo", "Thu_Muc_Bai"])
        for idx, rec in enumerate(items, 1):
            mid = str(rec.get("ma_id") or "")
            info = completed_map.get(mid) or {}
            w.writerow([
                idx,
                mid,
                rec.get("group_label") or rec.get("group_id") or "",
                rec.get("group_type") or "",
                info.get("title") or rec.get("title") or mid,
                info.get("pure_chars") or 0,
                "CO" if info.get("has_seo") else "CHUA",
                "CO" if info.get("has_green") else "KHONG",
                rec.get("assigned_at") or "",
                str(out_root / mid),
            ])

    txt_lines = [
        f"DANH SÁCH KỊCH BẢN PHÂN BỔ CHO {channel_cfg['name'].upper()} ({len(items)} BÀI)",
        f"Thư mục: {out_root}",
        f"Cập nhật: {_now_str()}",
        "=" * 78,
        "Ghi chú: Đã sắp xếp xen kẽ các Cụm để các video đăng liên tiếp không trùng chủ đề.",
        "",
    ]
    for idx, rec in enumerate(items, 1):
        mid = str(rec.get("ma_id") or "")
        info = completed_map.get(mid) or {}
        txt_lines.append(
            f"{idx:03d}. [{mid}] | {rec.get('group_label') or rec.get('group_id')} | {info.get('pure_chars', 0)} ký tự | {info.get('title') or rec.get('title') or mid}"
        )
    (out_root / "_DANH_SACH_PHAN_BO.txt").write_text("\n".join(txt_lines), encoding="utf-8")
    return out_root


def _sync_idea_assignment_fields(
    ctx: Dict[str, Any],
    ma_id: str,
    target_id: str = "",
    target_name: str = "",
    group_id: str = "",
    group_label: str = "",
    assigned_at: str = "",
) -> None:
    adas = ctx["adas_engine"]
    try:
        adas._update_idea_record(
            ma_id,
            assigned_channel_id=target_id,
            assigned_channel_name=target_name,
            assigned_group_id=group_id,
            assigned_group_label=group_label,
            assigned_at=assigned_at,
        )
    except Exception:
        pass


def get_distribution_overview(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Trả toàn bộ trạng thái phân bổ: kênh đích, thống kê từng kênh theo từng Cụm, bảng thống kê nhóm & danh sách KB sẵn sàng."""
    state = load_distribution_state(ctx)
    cs = ctx["cluster_service"]
    latest_rep = cs.get_latest_report()
    latest_ol_rep = cs.get_latest_outline_report()
    completed_map = _scan_completed_scripts(ctx)
    assignments = state.get("assignments") or {}

    group_stats = build_group_stats_summary(ctx, latest_rep, latest_ol_rep, dist_state=state)

    channel_cards: List[Dict[str, Any]] = []
    for ch in state["channels"]:
        tid = ch["target_id"]
        out_dir = resolve_channel_output_dir(ctx, ch)
        ch_items = [
            dict(v)
            for v in assignments.values()
            if isinstance(v, dict) and v.get("target_id") == tid and str(v.get("ma_id") or "") in completed_map
        ]
        ch_items.sort(key=lambda x: (int(x.get("seq_in_channel") or 999999), str(x.get("ma_id") or "")))
        by_group: Dict[str, int] = defaultdict(int)
        for rec in ch_items:
            g_lbl = str(rec.get("group_label") or rec.get("group_id") or "Khác")
            by_group[g_lbl] += 1
        channel_cards.append(
            {
                **ch,
                "resolved_output_dir": str(out_dir),
                "assigned_count": len(ch_items),
                "group_breakdown": dict(by_group),
                "assigned_ids": [str(r.get("ma_id") or "") for r in ch_items],
                "items": ch_items[:120],
            }
        )

    return {
        "channel": ctx["channel_key"],
        "channels": channel_cards,
        "group_stats": group_stats,
        "assignments_count": len(assignments),
        "history": state.get("history") or [],
        "updated_at": state.get("updated_at") or "",
    }


def plan_distribution(
    ctx: Dict[str, Any],
    *,
    target_ids: Optional[List[str]] = None,
    source_mode: str = "all_classified",
    group_ids: Optional[List[str]] = None,
    ma_ids: Optional[List[str]] = None,
    only_unassigned: bool = True,
    pick_strategy: str = "split_all",
    limit_per_channel: int = 0,
) -> Dict[str, Any]:
    """
    Lập kế hoạch phân bổ (Dry-Run hoặc đầu vào cho Execute):
    - Chia đều từng Cụm sang các kênh đang chọn để mỗi kênh có số lượng đồng đều từ mỗi Cụm,
      không dồn 1 chủ đề vào 1 kênh.
    - Xếp thứ tự xen kẽ giữa các Cụm (Hạt giống + Cụm 1 + Cụm 2 + ...).
    """
    state = load_distribution_state(ctx)
    all_channels = state["channels"]
    wanted_tids = [str(t).strip() for t in (target_ids or []) if str(t).strip()]
    if wanted_tids:
        target_channels = [c for c in all_channels if c["target_id"] in wanted_tids]
    else:
        target_channels = [c for c in all_channels if c.get("active", True)]
    if not target_channels:
        raise ValueError("Chưa có kênh đích nào được bật để phân bổ.")

    cs = ctx["cluster_service"]
    latest_rep = cs.get_latest_report()
    completed_map = _scan_completed_scripts(ctx)
    if not completed_map:
        return {
            "ok": True,
            "planned_count": 0,
            "skipped_assigned_count": 0,
            "plan": [],
            "by_channel": [],
            "by_group": [],
            "message": "Kho chưa có kịch bản nào viết xong để phân bổ.",
        }

    catalog, item_group = _extract_group_catalog(latest_rep, completed_map)
    assignments = state.get("assignments") or {}
    wanted_gids = {str(g).strip() for g in (group_ids or []) if str(g).strip()}
    wanted_mids = {str(m).strip() for m in (ma_ids or []) if str(m).strip()}

    eligible_by_group: Dict[str, List[str]] = defaultdict(list)
    skipped_assigned = 0

    for meta in catalog:
        gid = meta["group_id"]
        if source_mode == "specific_groups" and wanted_gids and gid not in wanted_gids:
            continue
        candidates = list(meta["members"])
        if pick_strategy == "best_pick_only" and meta["group_type"] == "cluster":
            bp = str(meta.get("best_pick") or "")
            candidates = [bp] if bp else candidates[:1]
        for mid in candidates:
            if mid not in completed_map:
                continue
            if source_mode == "selected_ids":
                if not wanted_mids or mid not in wanted_mids:
                    continue
            if only_unassigned and isinstance(assignments.get(mid), dict) and assignments[mid].get("target_id"):
                skipped_assigned += 1
                continue
            eligible_by_group[gid].append(mid)

    # Nếu chọn selected_ids nhưng có mã không nằm trong catalog (hoặc thứ tự người chọn), đảm bảo vẫn gom đủ
    if source_mode == "selected_ids" and wanted_mids:
        seen_e = {m for ms in eligible_by_group.values() for m in ms}
        for mid in sorted(wanted_mids):
            if mid in seen_e or mid not in completed_map:
                continue
            if only_unassigned and isinstance(assignments.get(mid), dict) and assignments[mid].get("target_id"):
                skipped_assigned += 1
                continue
            gmeta = item_group.get(mid) or {
                "group_id": _UNCLASSIFIED_GROUP_KEY,
                "short_label": "⚪ Chưa Check Phân Cụm",
                "group_type": "unclassified",
                "cluster_rank": 9999,
            }
            eligible_by_group[gmeta["group_id"]].append(mid)

    # Tính tải hiện tại trên mỗi kênh (để chia thêm vẫn cân tuyệt đối theo từng cụm & tổng kênh)
    ch_total_load: Dict[str, int] = {c["target_id"]: 0 for c in target_channels}
    ch_group_load: Dict[Tuple[str, str], int] = defaultdict(int)
    ch_max_seq: Dict[str, int] = {c["target_id"]: 0 for c in target_channels}
    for mid, rec in assignments.items():
        if not isinstance(rec, dict) or mid not in completed_map:
            continue
        if not only_unassigned and any(mid in ms for ms in eligible_by_group.values()):
            continue
        tid = str(rec.get("target_id") or "")
        if tid in ch_total_load:
            ch_total_load[tid] += 1
            gid_old = str(rec.get("group_id") or "")
            ch_group_load[(tid, gid_old)] += 1
            ch_max_seq[tid] = max(ch_max_seq[tid], int(rec.get("seq_in_channel") or 0))

    ch_new_added: Dict[str, int] = {c["target_id"]: 0 for c in target_channels}
    planned_by_channel_bucket: Dict[str, List[Dict[str, Any]]] = {c["target_id"]: [] for c in target_channels}
    group_meta_map = {m["group_id"]: m for m in catalog}
    num_ch = len(target_channels)

    # Phân phối từng Cụm đều sang các kênh có tải thấp nhất trong chính Cụm đó
    for g_idx, meta in enumerate(catalog):
        gid = meta["group_id"]
        mems = eligible_by_group.get(gid) or []
        if not mems:
            continue
        rot = g_idx % num_ch
        rotated_indices = {target_channels[(rot + k) % num_ch]["target_id"]: k for k in range(num_ch)}
        for mid in mems:
            avail_chs = [
                c for c in target_channels
                if limit_per_channel <= 0 or ch_new_added[c["target_id"]] < limit_per_channel
            ]
            if not avail_chs:
                break
            chosen = min(
                avail_chs,
                key=lambda c: (
                    ch_group_load[(c["target_id"], gid)],
                    ch_total_load[c["target_id"]],
                    rotated_indices.get(c["target_id"], 0),
                    c["order"],
                ),
            )
            tid = chosen["target_id"]
            ch_group_load[(tid, gid)] += 1
            ch_total_load[tid] += 1
            ch_new_added[tid] += 1
            info = completed_map[mid]
            planned_by_channel_bucket[tid].append(
                {
                    "ma_id": mid,
                    "title": info["title"],
                    "pure_chars": info["pure_chars"],
                    "has_seo": info["has_seo"],
                    "has_green": info["has_green"],
                    "target_id": tid,
                    "target_name": chosen["name"],
                    "target_output_dir": str(resolve_channel_output_dir(ctx, chosen)),
                    "group_id": gid,
                    "group_label": meta["short_label"],
                    "group_type": meta["group_type"],
                    "cluster_rank": meta["cluster_rank"],
                }
            )

    # Xếp lịch đăng xen kẽ các Cụm trên mỗi kênh để tránh 2 video cùng Cụm sát nhau
    plan_items: List[Dict[str, Any]] = []
    by_channel_summary: List[Dict[str, Any]] = []
    by_group_matrix: Dict[str, Dict[str, Any]] = {}

    for ch in target_channels:
        tid = ch["target_id"]
        raw_bucket = planned_by_channel_bucket[tid]
        per_g_queues: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for p in raw_bucket:
            per_g_queues[p["group_id"]].append(p)
        ordered_gids = sorted(
            per_g_queues.keys(),
            key=lambda g: (-len(per_g_queues[g]), group_meta_map.get(g, {}).get("cluster_rank", 999), g),
        )
        interleaved: List[Dict[str, Any]] = []
        while any(per_g_queues[g] for g in ordered_gids):
            for g in ordered_gids:
                if per_g_queues[g]:
                    interleaved.append(per_g_queues[g].pop(0))

        base_seq = ch_max_seq[tid]
        ch_group_counts: Dict[str, int] = defaultdict(int)
        for off, item in enumerate(interleaved, 1):
            item["seq_in_channel"] = base_seq + off
            plan_items.append(item)
            ch_group_counts[item["group_label"]] += 1

            gid = item["group_id"]
            if gid not in by_group_matrix:
                by_group_matrix[gid] = {
                    "group_id": gid,
                    "group_label": item["group_label"],
                    "total_planned": 0,
                    "channels": defaultdict(int),
                }
            by_group_matrix[gid]["total_planned"] += 1
            by_group_matrix[gid]["channels"][ch["name"]] += 1

        by_channel_summary.append(
            {
                "target_id": tid,
                "name": ch["name"],
                "resolved_output_dir": str(resolve_channel_output_dir(ctx, ch)),
                "planned_count": len(interleaved),
                "total_after": ch_total_load[tid],
                "group_breakdown": dict(ch_group_counts),
                "sample_ids": [x["ma_id"] for x in interleaved[:15]],
            }
        )

    matrix_list = [
        {
            "group_id": v["group_id"],
            "group_label": v["group_label"],
            "total_planned": v["total_planned"],
            "channels": dict(v["channels"]),
        }
        for v in by_group_matrix.values()
    ]

    return {
        "ok": True,
        "planned_count": len(plan_items),
        "skipped_assigned_count": skipped_assigned,
        "plan": plan_items,
        "by_channel": by_channel_summary,
        "by_group": matrix_list,
        "message": f"Dự kiến phân bổ {len(plan_items)} kịch bản vào {len(target_channels)} kênh.",
    }


def execute_distribution(
    ctx: Dict[str, Any],
    *,
    target_ids: Optional[List[str]] = None,
    source_mode: str = "all_classified",
    group_ids: Optional[List[str]] = None,
    ma_ids: Optional[List[str]] = None,
    only_unassigned: bool = True,
    pick_strategy: str = "split_all",
    limit_per_channel: int = 0,
    copy_to_folders: bool = True,
) -> Dict[str, Any]:
    """Thực thi phân bổ: ghi sổ `video_distribution_state.json`, copy bundle sạch vào folder từng kênh & cập nhật badge Tab 1."""
    with _STATE_LOCK:
        preview = plan_distribution(
            ctx,
            target_ids=target_ids,
            source_mode=source_mode,
            group_ids=group_ids,
            ma_ids=ma_ids,
            only_unassigned=only_unassigned,
            pick_strategy=pick_strategy,
            limit_per_channel=limit_per_channel,
        )
        plan_items = preview["plan"]
        if not plan_items:
            return {**preview, "executed_count": 0, "copied_count": 0}

        state = load_distribution_state(ctx)
        assignments = state.setdefault("assignments", {})
        ch_by_id = {c["target_id"]: c for c in state["channels"]}
        completed_map = _scan_completed_scripts(ctx)
        ts = _now_str()
        copied_count = 0
        touched_tids = set()

        for item in plan_items:
            mid = item["ma_id"]
            tid = item["target_id"]
            ch_cfg = ch_by_id.get(tid)
            if not ch_cfg:
                continue
            touched_tids.add(tid)
            old_rec = assignments.get(mid)
            if isinstance(old_rec, dict) and old_rec.get("target_id") and old_rec["target_id"] != tid:
                touched_tids.add(str(old_rec["target_id"]))
                old_exp = Path(str(old_rec.get("exported_dir") or ""))
                if old_exp.exists() and old_exp.name == mid:
                    shutil.rmtree(old_exp, ignore_errors=True)

            out_root = resolve_channel_output_dir(ctx, ch_cfg)
            dst_dir = out_root / mid
            if copy_to_folders and mid in completed_map:
                if _copy_clean_render_bundle(ctx, completed_map[mid], dst_dir):
                    copied_count += 1

            assignments[mid] = {
                "ma_id": mid,
                "title": item["title"],
                "target_id": tid,
                "target_name": ch_cfg["name"],
                "group_id": item["group_id"],
                "group_label": item["group_label"],
                "group_type": item["group_type"],
                "cluster_rank": item["cluster_rank"],
                "seq_in_channel": item["seq_in_channel"],
                "output_dir": str(out_root),
                "exported_dir": str(dst_dir),
                "assigned_at": ts,
            }
            _sync_idea_assignment_fields(
                ctx,
                mid,
                target_id=tid,
                target_name=ch_cfg["name"],
                group_id=item["group_id"],
                group_label=item["group_label"],
                assigned_at=ts,
            )

        if copy_to_folders:
            for tid in touched_tids:
                if tid in ch_by_id:
                    _refresh_channel_manifests(ctx, ch_by_id[tid], assignments, completed_map)

        history_entry = {
            "at": ts,
            "source_mode": source_mode,
            "pick_strategy": pick_strategy,
            "executed_count": len(plan_items),
            "copied_count": copied_count,
            "channels": {c["name"]: c["planned_count"] for c in preview["by_channel"]},
        }
        state.setdefault("history", []).insert(0, history_entry)
        save_distribution_state(ctx, state)
        overview = get_distribution_overview(ctx)
        return {
            **preview,
            "executed_count": len(plan_items),
            "copied_count": copied_count,
            "overview": overview,
            "message": f"Đã phân bổ thành công {len(plan_items)} kịch bản sang {len(touched_tids)} kênh (đã xuất {copied_count} thư mục sạch).",
        }


def unassign_scripts(
    ctx: Dict[str, Any],
    *,
    ma_ids: Optional[List[str]] = None,
    target_id: Optional[str] = None,
    delete_copied_files: bool = True,
) -> Dict[str, Any]:
    """Gỡ phân bổ theo danh sách mã ID hoặc toàn bộ một kênh đích."""
    with _STATE_LOCK:
        state = load_distribution_state(ctx)
        assignments = state.setdefault("assignments", {})
        ch_by_id = {c["target_id"]: c for c in state["channels"]}
        completed_map = _scan_completed_scripts(ctx)

        to_remove: List[str] = []
        wanted_mids = {str(m).strip() for m in (ma_ids or []) if str(m).strip()}
        wanted_tid = str(target_id or "").strip()

        for mid, rec in list(assignments.items()):
            if not isinstance(rec, dict):
                continue
            if wanted_mids and mid in wanted_mids:
                to_remove.append(mid)
            elif wanted_tid and not wanted_mids and str(rec.get("target_id") or "") == wanted_tid:
                to_remove.append(mid)

        touched_tids = set()
        for mid in to_remove:
            rec = assignments.pop(mid, {})
            tid = str(rec.get("target_id") or "")
            if tid:
                touched_tids.add(tid)
            if delete_copied_files:
                exp_str = str(rec.get("exported_dir") or "").strip()
                if exp_str:
                    exp_p = Path(exp_str)
                    if exp_p.exists() and exp_p.is_dir() and exp_p.name == mid:
                        shutil.rmtree(exp_p, ignore_errors=True)
            _sync_idea_assignment_fields(ctx, mid)

        for tid in touched_tids:
            if tid in ch_by_id:
                _refresh_channel_manifests(ctx, ch_by_id[tid], assignments, completed_map)

        save_distribution_state(ctx, state)
        return {
            "ok": True,
            "removed_count": len(to_remove),
            "removed_ids": to_remove,
            "overview": get_distribution_overview(ctx),
        }
