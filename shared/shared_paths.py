# -*- coding: utf-8 -*-
"""Shared portable path resolution and cross-app Writer directory discovery helpers."""

from __future__ import annotations

import json
import os
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple


def is_temp_or_test_path(p: Any) -> bool:
    """Detect pytest or ephemeral temporary paths that should never persist to config."""
    try:
        s = os.path.normcase(str(Path(p).resolve()))
    except Exception:
        s = os.path.normcase(str(p or ""))
    if not s:
        return False
    tmp_root = os.path.normcase(str(Path(tempfile.gettempdir()).resolve()))
    if tmp_root and s.startswith(tmp_root):
        return True
    markers = ("\\pytest-", "/pytest-", "\\e:\\cache\\temp\\", "\\temp\\tmp", "/tmp/tmp")
    return any(tok in s for tok in markers)


def _drive_available(cand: Path) -> bool:
    drv = cand.drive
    if not drv or drv.startswith("\\\\"):
        return True
    drive_root = drv + "\\"
    return os.path.exists(drive_root)


def resolve_portable_dir(
    raw_str: str,
    default_dir: Path,
    packaged_markers: Tuple[str, ...] = (
        "studio_viet_kich_ban",
        "studio_render_tong_hop",
        "key nh",
        "mexico ",
        "users\\hungp",
    ),
) -> Path:
    """Resolve a persisted directory safely on any customer machine or moved folder."""
    clean = str(raw_str or "").strip()
    if not clean:
        return default_dir
    try:
        cand = Path(clean)
        if is_temp_or_test_path(cand):
            return default_dir
        if not _drive_available(cand):
            return default_dir
        resolved = cand.resolve()
        low = os.path.normcase(str(resolved))
        if not resolved.exists() and any(m in low for m in packaged_markers):
            return default_dir
        return resolved
    except Exception:
        return default_dir


def find_sibling_writer_channel_dirs(
    channel_root: Path,
    channel_key: str,
    collect_projects_fn: Optional[Callable[[Path], List[Path]]] = None,
) -> Dict[str, Any]:
    """Discover output folders from sibling STUDIO_VIET_KICH_BAN (or running :8900 server)."""
    root = Path(channel_root).resolve()
    app_root = root.parent.parent if root.parent.name.lower() == "channels" else root.parent
    cands: List[Tuple[str, str, Path]] = []

    writer_roots: List[Path] = []
    for candidate in (
        app_root.parent / "STUDIO_VIET_KICH_BAN",
        Path(r"D:\STUDIO_VIET_KICH_BAN"),
    ):
        try:
            r = candidate.resolve()
            if r.exists() and r not in writer_roots:
                writer_roots.append(r)
        except Exception:
            continue

    # Query running Writer host (:8900) if reachable to support arbitrary install paths
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:8900/api/health", timeout=0.6) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8"))
                ch_info = (payload.get("channels") or {}).get(channel_key) or {}
                live_proj = str(ch_info.get("projects_dir") or "").strip()
                live_cls = str(ch_info.get("classify_output_dir") or "").strip()
                if live_proj:
                    cands.append(("projects_kho", f"STUDIO_VIET_KICH_BAN ({channel_key}/projects_kho)", Path(live_proj)))
                if live_cls:
                    sub_cls = (
                        Path(live_cls) / "DAN_Y_CHIA_FOLDER" / "03_DA_DUA_DI_TAO_KICH_BAN"
                        if channel_key == "padre_mx"
                        else Path(live_cls) / "DAN_Y_CHIA_FOLDER" / "01_DAN_Y_DAT_DUOI_30"
                    )
                    lbl = "Kho Đã Viết KB + Nền Xanh (03_DA_DUA_DI)" if channel_key == "padre_mx" else "Kho Dàn Ý/KB Đạt <=30%"
                    cands.append(("dan_y_chia" if channel_key != "padre_mx" else "da_dua_di", lbl, sub_cls))
    except Exception:
        pass

    for wr in writer_roots:
        ch_dir = wr / "channels" / channel_key
        if channel_key == "padre_mx":
            cands.append(("projects_kho", "STUDIO_VIET_KICH_BAN (padre_mx/projects_kho)", ch_dir / "projects_kho"))
            cands.append(("da_dua_di", "Kho Đã Viết KB + Nền Xanh (03_DA_DUA_DI)", ch_dir / "KHO_PHAN_LOAI" / "DAN_Y_CHIA_FOLDER" / "03_DA_DUA_DI_TAO_KICH_BAN"))
        else:
            cands.append(("projects_kho", "STUDIO_VIET_KICH_BAN (nhat_drama/projects_kho)", ch_dir / "projects_kho"))
            cands.append(("dan_y_chia", "Kho Dàn Ý/KB Đạt <=30% (DAN_Y_CHIA_FOLDER)", ch_dir / "KHO_PHAN_LOAI" / "DAN_Y_CHIA_FOLDER" / "01_DAN_Y_DAT_DUOI_30"))

    # Backward-compatible fallbacks for legacy standalone folder layouts
    for base in (app_root.parent, root.parent):
        if channel_key == "padre_mx":
            cands.append(("legacy_mx", "APP_VIET_KICH_BAN_MEXICO (projects_kho)", base / "APP_VIET_KICH_BAN_MEXICO" / "projects_kho"))
        else:
            cands.append(("legacy_jp", "APP_VIET_KICH_BAN (projects_kho)", base / "APP_VIET_KICH_BAN" / "projects_kho"))

    found: List[Dict[str, Any]] = []
    seen_paths: Set[str] = set()
    for key, label, p in cands:
        try:
            if p.exists() and p.is_dir():
                rp = os.path.normcase(str(p.resolve()))
                if rp in seen_paths:
                    continue
                seen_paths.add(rp)
                cnt = len(collect_projects_fn(p)) if collect_projects_fn else len([d for d in p.iterdir() if d.is_dir()])
                found.append({
                    "key": key,
                    "label": label,
                    "path": str(p.resolve()),
                    "detected_projects": cnt,
                })
        except Exception:
            continue
    return {"ok": True, "dirs": found}
