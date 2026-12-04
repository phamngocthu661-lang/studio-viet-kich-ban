"""
Đánh dấu dự án đã sản xuất xong Video & dọn dẹp file thừa để tiết kiệm bộ nhớ.

- VIDEO_DONE.json (nằm trong Folder Project): bằng chứng VĨNH VIỄN rằng dự án đã render xong MP4 và đã qua kiểm định.
  Dù người dùng chuyển hoặc xóa file MP4, ứng dụng vẫn nhận biết dự án đã sản xuất xong và KHÔNG render lại.
- cleanup_after_script(): sau khi viết xong kịch bản (đã ghép vào script_clean.txt) -> xóa các bản sao trùng.
- cleanup_after_render(): sau khi render MP4 xong -> xóa Voice WAV tạm, file render dở, và các bản sao trùng
  giữa Folder Project và Nơi Chứa Video Cuối.
"""

import json
import re
import shutil
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

VIDEO_DONE_MARKER = "VIDEO_DONE.json"


def _pure_char_count(text: str) -> int:
    norm = unicodedata.normalize("NFC", text or "")
    return sum(1 for ch in norm if unicodedata.category(ch)[0] in {"L", "N"})


def _file_pure_chars(p: Path) -> int:
    try:
        return _pure_char_count(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return 0


def _safe_unlink(p: Path, removed: List[str]) -> int:
    try:
        if p.exists() and p.is_file():
            sz = p.stat().st_size
            p.unlink()
            removed.append(str(p))
            return sz
    except Exception:
        pass
    return 0


def _safe_rmtree(p: Path, removed: List[str]) -> int:
    try:
        if p.exists() and p.is_dir():
            sz = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            shutil.rmtree(p, ignore_errors=True)
            removed.append(str(p))
            return sz
    except Exception:
        pass
    return 0


def _same_dir(a: Optional[Path], b: Optional[Path]) -> bool:
    if a is None or b is None:
        return True
    try:
        return a.resolve() == b.resolve()
    except Exception:
        return str(a) == str(b)


# ----------------------------------------------------------------------------
# DẤU "ĐÃ SẢN XUẤT XONG VIDEO"
# ----------------------------------------------------------------------------
def read_video_done_marker(proj_dir: Path) -> Optional[Dict[str, Any]]:
    f = Path(proj_dir) / VIDEO_DONE_MARKER
    if not f.exists():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"done": True}
    except Exception:
        # File hỏng vẫn coi là đã xong (không bao giờ render lại chỉ vì JSON lỗi)
        return {"done": True}


def write_video_done_marker(proj_dir: Path, ma_id: str, mp4_path: Optional[Path] = None, **extra: Any) -> None:
    proj_dir = Path(proj_dir)
    if not proj_dir.exists():
        return
    data = read_video_done_marker(proj_dir) or {}
    data.update({
        "ma_id": ma_id,
        "done": True,
        "completed_at": data.get("completed_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    if mp4_path is not None:
        data["video_mp4_path"] = str(mp4_path)
        try:
            data["video_size_bytes"] = Path(mp4_path).stat().st_size
        except Exception:
            pass
    for k, v in extra.items():
        if v is not None:
            data[k] = v
    try:
        (proj_dir / VIDEO_DONE_MARKER).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def has_legacy_video_done_evidence(proj_dir: Path, ma_id: str) -> bool:
    """Dự án render xong từ trước khi có VIDEO_DONE.json: pipeline chỉ ghi 2 file này SAU KHI MP4 đã qua kiểm định."""
    proj_dir = Path(proj_dir)
    return (proj_dir / f"{ma_id}_seo.md").exists() or (proj_dir / "renders" / "video_location.json").exists()


def clear_video_done_marker(proj_dir: Path, ma_id: str) -> None:
    """Gỡ dấu đã xong (khi người dùng chủ động Viết Lại hoặc Render Lại)."""
    proj_dir = Path(proj_dir)
    removed: List[str] = []
    for p in (
        proj_dir / VIDEO_DONE_MARKER,
        proj_dir / f"{ma_id}_seo.md",
        proj_dir / "renders" / "video_location.json",
    ):
        _safe_unlink(p, removed)


# ----------------------------------------------------------------------------
# DỌN DẸP
# ----------------------------------------------------------------------------
def cleanup_empty_renders_dir(proj_dir: Path) -> Tuple[int, List[str]]:
    """Xóa thư mục `renders/` nếu trống (không chứa file nào)."""
    r_dir = Path(proj_dir) / "renders"
    removed: List[str] = []
    if not r_dir.exists() or not r_dir.is_dir():
        return 0, removed
    try:
        has_files = any(p.is_file() for p in r_dir.rglob("*"))
        if not has_files:
            sz = _safe_rmtree(r_dir, removed)
            return sz, removed
    except Exception:
        pass
    return 0, removed


def cleanup_after_script(
    proj_dir: Path,
    ma_id: str,
    min_pure_chars: int,
    remove_outline_files: bool = True,
) -> Tuple[int, List[str]]:
    """
    Sau khi kịch bản đã ghép xong vào `script_clean.txt` (đủ độ dài) và có SEO chính thức:
    chỉ giữ lại 4 nhóm file cần dùng:
      1) `script_clean.txt`
      2) `00_TIEU_DE_VA_SEO_YOUTUBE.txt`
      3) `idea_info.json`
      4) `dau_van_tay_noi_dung.json` / `dau_van_tay_dan_y.json` (và `VIDEO_DONE.json` nếu có)
    Xóa toàn bộ file nháp/trung gian (`part_a/b/c.txt`, `seo_publish_pack.txt`, `step2/3/5`,
    `title_handoff_22_fields.txt`, các file kiểm tra JSON tạm, bản sao trong `renders/`, và folder `renders/` trống).
    """
    proj_dir = Path(proj_dir)
    removed: List[str] = []
    sc = proj_dir / "script_clean.txt"
    if not sc.exists():
        return 0, removed
    sc_chars = _file_pure_chars(sc)
    if sc_chars < int(min_pure_chars):
        return 0, removed

    part_files = [proj_dir / f"part_{x}.txt" for x in ("a", "b", "c")]
    parts_total = sum(_file_pure_chars(p) for p in part_files if p.exists())
    freed = 0
    # Chỉ xóa Part khi script_clean.txt đã chứa đủ nội dung của cả 3 Part (cho phép lệch nhỏ do lọc metadata)
    if parts_total == 0 or sc_chars >= int(parts_total * 0.97):
        for p in part_files:
            freed += _safe_unlink(p, removed)
    for p in proj_dir.glob("part_*.short_backup.txt"):
        freed += _safe_unlink(p, removed)

    kb = proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt"
    if kb.exists() and _file_pure_chars(kb) <= sc_chars:
        freed += _safe_unlink(kb, removed)
    kb_outer = proj_dir / f"{ma_id}_KICH_BAN.txt"
    if kb_outer.exists() and _file_pure_chars(kb_outer) <= sc_chars:
        freed += _safe_unlink(kb_outer, removed)

    # Bảo đảm 00_TIEU_DE_VA_SEO_YOUTUBE.txt tồn tại trước khi xóa các file SEO/Step phụ
    master_seo = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
    if not (master_seo.exists() and master_seo.stat().st_size > 80):
        for seo_src in (
            proj_dir / "renders" / f"{ma_id}_SEO.txt",
            proj_dir / f"{ma_id}_SEO.txt",
            proj_dir / "seo_publish_pack.txt",
            proj_dir / "step6_seo_pack.txt",
        ):
            if seo_src.exists() and seo_src.is_file() and seo_src.stat().st_size > 80:
                try:
                    shutil.copy2(seo_src, master_seo)
                    break
                except Exception:
                    pass

    has_master_seo = master_seo.exists() and master_seo.stat().st_size > 80
    if has_master_seo:
        redundant_files = [
            proj_dir / "seo_publish_pack.txt",
            proj_dir / "step2_title_thumbnail.txt",
            proj_dir / "step2_prompt_ready.txt",
            proj_dir / "step5_audit_report.txt",
            proj_dir / "step6_seo_pack.txt",
            proj_dir / "title_handoff_22_fields.txt",
            proj_dir / f"{ma_id}_SEO.txt",
            proj_dir / "renders" / f"{ma_id}_SEO.txt",
            proj_dir / "kiem_tra_the.json",
            proj_dir / "kiem_tra_dan_y.json",
            proj_dir / "kiem_tra_loi_viet.json",
            proj_dir / "card_check.json",
            proj_dir / "blueprint_check.json",
            proj_dir / "script_style_selected.json",
            proj_dir / "script_length_check.json",
        ]
        if remove_outline_files:
            redundant_files.append(proj_dir / "step3_architecture.txt")
            redundant_files.extend(proj_dir.glob("step3_bi_loai_lan*.txt"))
        for rf in redundant_files:
            freed += _safe_unlink(rf, removed)

    freed_r, rem_r = cleanup_empty_renders_dir(proj_dir)
    freed += freed_r
    removed.extend(rem_r)
    return freed, removed


_SRT_TIMECODE_LINE_RE = re.compile(
    r"^\s*(\d{1,2}:\d{2}:\d{2})[,\.]\d{1,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3}"
)
_FALLBACK_JA_CHAPTER_LABELS = (
    "【序章】静かな日常の始まり",
    "【第1章】違和感が芽生えた瞬間",
    "【第2章】家族のすれ違いと葛藤",
    "【第3章】隠されていた真実の影",
    "【第4章】運命を動かす決定的な出来事",
    "【第5章】すべてが明らかになる時",
    "【第6章】それぞれの選択と後悔",
    "【終章】家族の絆と新たな歩み",
)


def _format_srt_hms_for_yt(hms: str) -> str:
    parts = hms.strip().split(":")
    if len(parts) != 3:
        return "00:00"
    try:
        hh, mm, ss = int(parts[0]), int(parts[1]), int(parts[2])
    except Exception:
        return "00:00"
    if hh > 0:
        return f"{hh}:{mm:02d}:{ss:02d}"
    return f"{mm:02d}:{ss:02d}"


def _build_minimal_timestamps_from_srt(srt_path: Path) -> str:
    try:
        raw = Path(srt_path).read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:
        return ""
    starts: List[str] = []
    for line in raw.splitlines():
        m = _SRT_TIMECODE_LINE_RE.match(line)
        if m:
            starts.append(m.group(1))
    if not starts:
        return ""
    num_ch = min(len(_FALLBACK_JA_CHAPTER_LABELS), max(3, len(starts) // 40 or 4), len(starts))
    chapters: List[Tuple[str, str]] = []
    for idx in range(num_ch):
        pos = 0 if idx == 0 else min(int((idx * len(starts)) / num_ch), len(starts) - 1)
        ts_str = "00:00" if idx == 0 else _format_srt_hms_for_yt(starts[pos])
        lbl = (
            _FALLBACK_JA_CHAPTER_LABELS[idx]
            if idx < len(_FALLBACK_JA_CHAPTER_LABELS)
            else f"【第{idx}章】物語の展開"
        )
        if not chapters or chapters[-1][0] != ts_str:
            chapters.append((ts_str, lbl))
    return "\n".join(f"{ts} {lbl}" for ts, lbl in chapters).strip() + "\n"


def _sync_file_if_changed(src: Path, dst: Path) -> bool:
    """Sao chép `src` -> `dst` nếu chưa tồn tại hoặc nội dung/kích thước khác nhau."""
    try:
        if not src.exists() or not src.is_file():
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if src.resolve() == dst.resolve():
                return False
        except Exception:
            pass
        if not dst.exists():
            shutil.copy2(src, dst)
            return True
        src_st = src.stat()
        dst_st = dst.stat()
        if (
            src.suffix.lower() in (".srt", ".txt")
            and src_st.st_size <= 2_000_000
            and dst_st.st_size <= 2_000_000
        ):
            if src.read_bytes() != dst.read_bytes():
                shutil.copy2(src, dst)
                return True
            return False
        if src_st.st_size != dst_st.st_size or src_st.st_mtime_ns > dst_st.st_mtime_ns:
            shutil.copy2(src, dst)
            return True
    except Exception:
        return False
    return False


def sync_youtube_publish_bundle_to_dirs(
    proj_dir: Path,
    ma_id: str,
    target_render_dirs: Iterable[Path],
    srt_path: Optional[Path] = None,
    timestamps_path: Optional[Path] = None,
    final_proj_dir: Optional[Path] = None,
    include_seo_and_thumbs: bool = False,
) -> List[str]:
    """
    Đồng bộ đầy đủ bộ file xuất YouTube (`subtitles.srt`, `TIMESTAMPS.txt`,
    và tùy chọn `{ma_id}_SEO.txt`, `{ma_id}_THUMBNAIL_*.png`) sang các thư mục `renders`
    (bao gồm Folder Project lẫn Nơi Chứa Video Cuối `final_video_dir`).
    Trả về danh sách đường dẫn file đã tạo/cập nhật.
    """
    proj_dir = Path(proj_dir)
    f_proj = Path(final_proj_dir) if final_proj_dir is not None else None
    unique_targets: List[Path] = []
    seen_keys = set()
    for raw_t in target_render_dirs:
        if raw_t is None:
            continue
        p_t = Path(raw_t)
        try:
            key = str(p_t.resolve()).lower()
        except Exception:
            key = str(p_t).lower()
        if key not in seen_keys:
            seen_keys.add(key)
            unique_targets.append(p_t)

    if not unique_targets:
        return []

    srt_candidates: List[Optional[Path]] = [
        srt_path,
        proj_dir / "assets" / "subtitles.srt",
        proj_dir / "renders" / "subtitles.srt",
        proj_dir / "subtitles.srt",
        proj_dir / f"{ma_id}.srt",
        proj_dir / "renders" / f"{ma_id}.srt",
    ]
    if f_proj is not None:
        srt_candidates.extend([
            f_proj / "assets" / "subtitles.srt",
            f_proj / "renders" / "subtitles.srt",
            f_proj / "renders" / f"{ma_id}.srt",
            f_proj / "subtitles.srt",
        ])
    for t_dir in unique_targets:
        srt_candidates.extend([t_dir / "subtitles.srt", t_dir / f"{ma_id}.srt"])

    src_srt: Optional[Path] = None
    for cand in srt_candidates:
        if cand is None:
            continue
        try:
            if cand.exists() and cand.is_file() and cand.stat().st_size > 20:
                src_srt = cand
                break
        except Exception:
            continue

    ts_candidates: List[Optional[Path]] = [
        timestamps_path,
        proj_dir / "assets" / "TIMESTAMPS.txt",
        proj_dir / "renders" / "TIMESTAMPS.txt",
        proj_dir / "TIMESTAMPS.txt",
    ]
    if f_proj is not None:
        ts_candidates.extend([
            f_proj / "assets" / "TIMESTAMPS.txt",
            f_proj / "renders" / "TIMESTAMPS.txt",
            f_proj / "TIMESTAMPS.txt",
        ])
    for t_dir in unique_targets:
        ts_candidates.append(t_dir / "TIMESTAMPS.txt")

    src_ts: Optional[Path] = None
    for cand in ts_candidates:
        if cand is None:
            continue
        try:
            if cand.exists() and cand.is_file() and cand.stat().st_size > 5:
                src_ts = cand
                break
        except Exception:
            continue

    generated_ts_text = ""
    if src_ts is None and src_srt is not None:
        generated_ts_text = _build_minimal_timestamps_from_srt(src_srt)
        if generated_ts_text and proj_dir.exists():
            try:
                assets_ts = proj_dir / "assets" / "TIMESTAMPS.txt"
                assets_ts.parent.mkdir(parents=True, exist_ok=True)
                assets_ts.write_text(generated_ts_text, encoding="utf-8")
                src_ts = assets_ts
            except Exception:
                pass

    written: List[str] = []

    # Bảo toàn bản gốc trong proj_dir/assets nếu nguồn đang nằm tạm bên thư mục cuối trước khi dọn dẹp
    if proj_dir.exists():
        assets_dir = proj_dir / "assets"
        if src_srt is not None and _sync_file_if_changed(src_srt, assets_dir / "subtitles.srt"):
            written.append(str(assets_dir / "subtitles.srt"))
        if src_ts is not None and _sync_file_if_changed(src_ts, assets_dir / "TIMESTAMPS.txt"):
            written.append(str(assets_dir / "TIMESTAMPS.txt"))

    for t_dir in unique_targets:
        if src_srt is not None:
            dst_srt = t_dir / "subtitles.srt"
            if _sync_file_if_changed(src_srt, dst_srt):
                written.append(str(dst_srt))
        if src_ts is not None:
            dst_ts = t_dir / "TIMESTAMPS.txt"
            if _sync_file_if_changed(src_ts, dst_ts):
                written.append(str(dst_ts))
        elif generated_ts_text:
            try:
                t_dir.mkdir(parents=True, exist_ok=True)
                dst_ts = t_dir / "TIMESTAMPS.txt"
                if (not dst_ts.exists()) or dst_ts.read_text(encoding="utf-8", errors="ignore") != generated_ts_text:
                    dst_ts.write_text(generated_ts_text, encoding="utf-8")
                    written.append(str(dst_ts))
            except Exception:
                pass

    if include_seo_and_thumbs:
        seo_candidates: List[Path] = [
            *(t / f"{ma_id}_SEO.txt" for t in unique_targets),
            proj_dir / "renders" / f"{ma_id}_SEO.txt",
        ]
        if f_proj is not None:
            seo_candidates.append(f_proj / "renders" / f"{ma_id}_SEO.txt")
        seo_candidates.extend([
            proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
            proj_dir / "seo_publish_pack.txt",
        ])
        src_seo: Optional[Path] = None
        for cand in seo_candidates:
            try:
                if cand.exists() and cand.is_file() and cand.stat().st_size > 20:
                    src_seo = cand
                    break
            except Exception:
                continue

        thumb_map: Dict[str, Path] = {}
        thumb_search_dirs = [proj_dir / "renders", *unique_targets]
        if f_proj is not None:
            thumb_search_dirs.append(f_proj / "renders")
        for s_dir in thumb_search_dirs:
            if not s_dir.exists() or not s_dir.is_dir():
                continue
            try:
                for th_f in s_dir.glob(f"{ma_id}_THUMBNAIL_*.png"):
                    if th_f.is_file() and th_f.stat().st_size > 1000 and th_f.name not in thumb_map:
                        thumb_map[th_f.name] = th_f
            except Exception:
                continue

        for t_dir in unique_targets:
            if src_seo is not None:
                dst_seo = t_dir / f"{ma_id}_SEO.txt"
                if _sync_file_if_changed(src_seo, dst_seo):
                    written.append(str(dst_seo))
            for th_name, src_th in thumb_map.items():
                dst_th = t_dir / th_name
                if _sync_file_if_changed(src_th, dst_th):
                    written.append(str(dst_th))

    return written


def cleanup_after_render(
    proj_dir: Path,
    ma_id: str,
    min_pure_chars: int,
    final_proj_dir: Optional[Path] = None,
) -> Tuple[int, List[str]]:
    """
    Sau khi Video MP4 đã render xong & qua kiểm định. Giữ lại:
      Folder Project: script_clean.txt, idea_info.json, step2/step3/step5, SEO, Thumbnail, subtitles.srt, TIMESTAMPS.txt, VIDEO_DONE.json
      Nơi Chứa Video Cuối: {ID}_master.mp4, subtitles.srt, TIMESTAMPS.txt, {ID}_SEO.txt, {ID}_THUMBNAIL_*.png (đủ bộ 5 file để đăng YouTube)
    Xóa: Voice WAV (master_voice.wav + từng câu), file render dở / checkpoint, script.txt, các bản sao kịch bản/metadata trùng.
    """
    proj_dir = Path(proj_dir)
    removed: List[str] = []
    freed = 0

    freed_s, rem_s = cleanup_after_script(proj_dir, ma_id, min_pure_chars)
    freed += freed_s
    removed.extend(rem_s)

    assets = proj_dir / "assets"
    freed += _safe_unlink(assets / "master_voice.wav", removed)
    freed += _safe_rmtree(assets / "sentences", removed)
    if assets.exists():
        for wav in assets.glob("*.wav"):
            freed += _safe_unlink(wav, removed)

    has_clean_script = (proj_dir / "script_clean.txt").exists()
    if has_clean_script:
        freed += _safe_unlink(proj_dir / "script.txt", removed)

    render_dirs = [proj_dir / "renders"]
    separate_final = final_proj_dir is not None and not _same_dir(proj_dir, final_proj_dir)
    if separate_final:
        render_dirs.append(Path(final_proj_dir) / "renders")
    for r_dir in render_dirs:
        if not r_dir.exists():
            continue
        for tmp in r_dir.glob("*_rendering_tmp.mp4"):
            freed += _safe_unlink(tmp, removed)
        for cache_dir in r_dir.glob("_*_resume_cache"):
            freed += _safe_rmtree(cache_dir, removed)

    # Bảo toàn & đồng bộ đầy đủ SRT + Timestamps + SEO + Thumbnail sang thư mục renders trước khi dọn assets trùng bên final_proj_dir
    sync_youtube_publish_bundle_to_dirs(
        proj_dir=proj_dir,
        ma_id=ma_id,
        target_render_dirs=render_dirs,
        final_proj_dir=final_proj_dir,
        include_seo_and_thumbs=separate_final,
    )

    if separate_final:
        fp = Path(final_proj_dir)
        # Các file chỉ là BẢN SAO của Folder Project -> xóa ở Nơi Chứa Video Cuối (Folder Project vẫn giữ bản gốc)
        for fn, src in (
            ("script_clean.txt", proj_dir / "script_clean.txt"),
            ("idea_info.json", proj_dir / "idea_info.json"),
            ("00_TIEU_DE_VA_SEO_YOUTUBE.txt", proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"),
        ):
            if src.exists():
                freed += _safe_unlink(fp / fn, removed)
        if has_clean_script:
            freed += _safe_unlink(fp / "renders" / f"{ma_id}_KICH_BAN.txt", removed)
            freed += _safe_unlink(fp / f"{ma_id}_KICH_BAN.txt", removed)
        freed += _safe_rmtree(fp / "assets", removed)
    return freed, removed
