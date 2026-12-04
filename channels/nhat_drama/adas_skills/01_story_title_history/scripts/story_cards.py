# -*- coding: utf-8 -*-
"""
LÕI CHỐNG TRÙNG: CẤP THẺ TRUYỆN + LỊCH SỬ + KIỂM TRA TRÙNG (chỉ dùng thư viện chuẩn của Python).

Cách cấp thẻ: mã Reed-Solomon trên trường GF(41), đa thức bậc <= 2, 18 nhóm yếu tố.
  -> Hai mã thẻ khác nhau BẤT KỲ chỉ có thể trùng tối đa 2/18 yếu tố (tối đa 23% trọng số).
  -> Cấp được 41^3 = 68.921 thẻ. Bộ ba bất kỳ (VD: động cơ + bí mật + kết cục) không bao giờ lặp lại.
  -> Người viết kịch bản KHÔNG cần biết người khác viết gì, chỉ cần viết ĐÚNG THẺ.

Giới hạn 40%: mỗi kịch bản được lệch thẻ tối đa 8% trọng số:
  23% (trùng tối đa theo thẻ) + 8% (bài 1 lệch) + 8% (bài 2 lệch) = 39% < 40%.
Đây là mức trùng tính trên thang 18 yếu tố của thẻ; trùng câu chữ được kiểm soát riêng ở skill viết.

Dùng dòng lệnh:
  python story_cards.py the 1 2 3             # xem thẻ của mã 1, 2, 3
  python story_cards.py chung-minh [10000]    # kiểm tra mức trùng tối đa trên toàn bộ cặp thẻ
  python story_cards.py giu-cho 20            # giữ chỗ 20 mã thẻ mới (lưu lịch sử)
  python story_cards.py kiem-tra ket_qua.json # kiểm tra và lưu tiêu đề + tóm tắt
  python story_cards.py lich-su               # thống kê lịch sử
  python story_cards.py xuat lich_su.csv      # xuất toàn bộ lịch sử
  python story_cards.py dat-khoang 1 5000     # chia khoảng mã cho từng máy tạo tiêu đề
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

DATA_DIR = Path(__file__).resolve().parent.parent / "data_v2"
LEGACY_V1_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
KNOWN_V1_VERSIONS = frozenset({"3feaf930cd71"})
POOL_FILES = ("kho_yeu_to_1.txt", "kho_yeu_to_2.txt")
NAME_FILE = "kho_ten.txt"

Q = 41
N_AXES = 18
MAX_CARD_ID = Q ** 3
MAX_OVERLAP_PCT = 40.0
MAX_SYNOPSIS_OVERLAP_PCT = 35.0
MAX_CARD_DEVIATION_PCT = 8.0
MIN_CARD_ADHERENCE_PCT = 100.0 - MAX_CARD_DEVIATION_PCT

# Yếu tố phụ (tổng trọng số 4%): được điều chỉnh nhẹ cho hợp lý; các yếu tố còn lại phải giữ đúng.
SOFT_AXES = ("A15", "A16", "A17", "A18")

# 17 kiểu tiêu đề xoay vòng theo mã thẻ (không tính vào trọng số cốt truyện).
TITLE_STYLES = (
    "Mở bằng hành động gây sốc, kết bằng hậu quả bất ngờ nhưng không lộ lời giải",
    "Một câu thoại tàn nhẫn rồi đến phản ứng ngoài dự đoán của người bị hại",
    "Đối lập hai thời điểm trong đời (năm ấy và hôm nay)",
    "Lời thú nhận ngôi 1 của người có lỗi",
    "Nêu một con số cụ thể về thời gian hoặc tuổi, rồi phá vỡ điều khán giả tin",
    "Câu hỏi trực tiếp khán giả phải tự trả lời",
    "Tả điều kỳ lạ mọi người cùng nhìn thấy, không dùng câu thoại",
    "Lời hứa ở đầu câu, cái giá của lời hứa ở cuối câu",
    "Hai người đối đầu, mỗi người một nửa câu",
    "Bắt đầu từ kết quả, giấu nguyên nhân",
    "Một lựa chọn bất khả thi giữa hai người hoặc hai điều",
    "Một hành động tử tế dẫn tới hậu quả đáng sợ",
    "Kẻ tự tin ở nửa đầu, đổi vị thế ở nửa sau",
    "Một vật hoặc tín hiệu lạ là trung tâm của câu",
    "Một câu nói của đứa trẻ hoặc người ít nói nhất làm mọi người chết lặng",
    "Kể như tin đồn trong xóm, cuối câu cho thấy tin đồn có thể sai",
    "Câu kể trọn vẹn, giàu cảm xúc, kết thúc dứt khoát bằng 。",
)

# Từ khóa của khuôn cũ "điều tra giấy tờ": không được xuất hiện trong tiêu đề mới.
OLD_TITLE_WORDS = (
    "記録", "履歴", "控え", "伝票", "台帳", "名簿", "点検票", "申請", "書類", "明細",
    "日誌", "通帳", "領収", "家計簿", "連絡票", "受付票", "確認", "確かめ",
)

# Thang đo trùng nội dung, dùng chung cho tóm tắt và cho kịch bản hoàn chỉnh. Tổng = 100.
CONTENT_DIMS: Tuple[Tuple[str, str, int], ...] = (
    ("D1", "Động cơ và tình huống trung tâm", 15),
    ("D2", "Bí mật hoặc sự thật cốt lõi", 15),
    ("D3", "Chuỗi diễn biến chính (trình tự nguyên nhân - hậu quả)", 15),
    ("D4", "Kết cục của các nhân vật chính", 12),
    ("D5", "Tình huống cao trào", 10),
    ("D6", "Kiểu quan hệ trung tâm", 8),
    ("D7", "Sai lầm lớn và người chịu trách nhiệm", 7),
    ("D8", "Thông điệp đọng lại", 8),
    ("D9", "Bối cảnh và nghề nghiệp", 5),
    ("D10", "Vật hoặc tín hiệu xuyên suốt", 5),
)


# ------------------------------------------------------------------ KHO YẾU TỐ
def _read_norm(path: Path) -> str:
    """Đọc file và chuẩn hóa xuống dòng để Windows/Git đổi CRLF không làm đổi phiên bản kho."""
    return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


class Pool:
    def __init__(self, data_dir: Path = DATA_DIR):
        self.axes: List[Dict[str, Any]] = []
        raw_all = ""
        for fn in POOL_FILES:
            txt = _read_norm(data_dir / fn)
            raw_all += txt
            for ln in txt.split("\n"):
                ln = ln.strip()
                if ln.startswith("## "):
                    code, name, weight = ln[3:].split("|")
                    self.axes.append({"code": code, "name": name, "weight": int(weight), "values": []})
                elif ln.startswith("- "):
                    self.axes[-1]["values"].append(ln[2:].strip())
        name_txt = _read_norm(data_dir / NAME_FILE)
        raw_all += name_txt
        self.names: Dict[str, List[str]] = {}
        cur = ""
        for ln in name_txt.split("\n"):
            ln = ln.strip()
            if ln.startswith("## "):
                cur = ln[3:].strip()
                self.names[cur] = []
            elif ln and not ln.startswith("#") and cur:
                self.names[cur].extend(ln.split())
        self.version = hashlib.sha256(raw_all.encode("utf-8")).hexdigest()[:12]
        self._validate()

    def _validate(self) -> None:
        if len(self.axes) != N_AXES:
            raise ValueError(f"Kho yếu tố phải có {N_AXES} nhóm, hiện có {len(self.axes)}.")
        for ax in self.axes:
            if len(ax["values"]) != Q or len(set(ax["values"])) != Q:
                raise ValueError(f"Nhóm {ax['code']} phải có đúng {Q} lựa chọn khác nhau.")
        if sum(ax["weight"] for ax in self.axes) != 100:
            raise ValueError("Tổng trọng số các nhóm phải bằng 100.")
        for key, vals in self.names.items():
            if len(vals) != len(set(vals)):
                raise ValueError(f"Kho tên {key} có tên bị lặp.")


_POOL: Optional[Pool] = None
_POOLS_BY_VERSION: Dict[str, Pool] = {}


def _ensure_pools_loaded() -> Pool:
    global _POOL
    if _POOL is None:
        _POOL = Pool(DATA_DIR)
        _POOLS_BY_VERSION[_POOL.version] = _POOL
        if LEGACY_V1_DATA_DIR.exists():
            try:
                v1 = Pool(LEGACY_V1_DATA_DIR)
                _POOLS_BY_VERSION[v1.version] = v1
            except Exception:
                pass
    return _POOL


def get_pool(pool_version: Optional[str] = None) -> Pool:
    active = _ensure_pools_loaded()
    if not pool_version or pool_version == active.version:
        return active
    if pool_version in _POOLS_BY_VERSION:
        return _POOLS_BY_VERSION[pool_version]
    raise ValueError(f"Không tìm thấy kho yếu tố cho phiên bản: {pool_version}")


def _card_has_secret(elements: List[Dict[str, Any]], is_v1: bool = False) -> bool:
    if is_v1:
        return True
    for el in elements:
        if el["code"] in ("A01", "A02") and "[Bí mật" in el["value"]:
            return True
    return False


# ------------------------------------------------------------------ CẤP THẺ
def card_indices(card_id: int) -> List[int]:
    if not 1 <= int(card_id) <= MAX_CARD_ID:
        raise ValueError(f"Mã thẻ phải từ 1 đến {MAX_CARD_ID}.")
    n = int(card_id) - 1
    a0 = n % Q
    a1 = (n // Q + 17) % Q
    a2 = (n // (Q * Q) + 5) % Q
    return [(a0 + a1 * x + a2 * x * x) % Q for x in range(N_AXES)]


def _pick_names(vals: List[str], card_id: int, count: int, salt: int) -> List[str]:
    """Chọn `count` tên khác nhau; mỗi mã thẻ đi tiếp `count` vị trí nên các thẻ liền nhau không dùng chung tên."""
    size = len(vals)
    start = (int(card_id) * count + salt) % size
    return [vals[(start + k) % size] for k in range(count)]


def make_card(card_id: int, pool_version: Optional[str] = None) -> Dict[str, Any]:
    pool = get_pool(pool_version)
    idx = card_indices(card_id)
    elements = [
        {"code": ax["code"], "name": ax["name"], "weight": ax["weight"], "value": ax["values"][idx[i]]}
        for i, ax in enumerate(pool.axes)
    ]
    nm = pool.names
    cid = int(card_id)
    is_v1 = pool.version in KNOWN_V1_VERSIONS
    return {
        "card_id": cid,
        "ma_id": f"S{cid:05d}",
        "pool_version": pool.version,
        "has_secret": _card_has_secret(elements, is_v1=is_v1),
        "elements": elements,
        "title_style": TITLE_STYLES[cid % len(TITLE_STYLES)],
        "names": {
            "ho": _pick_names(nm["HO"], cid, 4, 3),
            "nu_gia": _pick_names(nm["NU_GIA"], cid, 2, 5),
            "nam_gia": _pick_names(nm["NAM_GIA"], cid, 2, 11),
            "nu_trung": _pick_names(nm["NU_TRUNG"], cid, 2, 17),
            "nam_trung": _pick_names(nm["NAM_TRUNG"], cid, 2, 23),
            "nu_tre": _pick_names(nm["NU_TRE"], cid, 2, 29),
            "nam_tre": _pick_names(nm["NAM_TRE"], cid, 2, 31),
        },
    }


def render_card(card: Dict[str, Any], with_title_style: bool = False) -> str:
    lines = [f"THẺ TRUYỆN {card['ma_id']} (phiên bản kho {card['pool_version']})"]
    for el in card["elements"]:
        tag = "phụ, được chỉnh nhẹ" if el["code"] in SOFT_AXES else "BẮT BUỘC"
        lines.append(f"- {el['code']} {el['name']} [{el['weight']}% — {tag}]: {el['value']}")
    if not card.get("has_secret", True):
        lines.append(
            "- QUY TẮC THỂ LOẠI: Thẻ này KHÔNG có bí mật quá khứ hay vụ án oan; "
            "cấm tự bịa bí mật che giấu, đổ oan hoặc cảnh vạch mặt trước đám đông."
        )
    n = card["names"]
    lines.append(f"- HỌ được dùng: {' / '.join(n['ho'])}")
    lines.append(f"- TÊN người lớn tuổi: nữ {' / '.join(n['nu_gia'])}; nam {' / '.join(n['nam_gia'])}")
    lines.append(f"- TÊN người trung niên: nữ {' / '.join(n['nu_trung'])}; nam {' / '.join(n['nam_trung'])}")
    lines.append(f"- TÊN người trẻ: nữ {' / '.join(n['nu_tre'])}; nam {' / '.join(n['nam_tre'])}")
    if with_title_style:
        lines.append(f"- KIỂU TIÊU ĐỀ: {card['title_style']}")
    return "\n".join(lines)


def card_overlap_pct(
    id_a: int, id_b: int, ver_a: Optional[str] = None, ver_b: Optional[str] = None
) -> int:
    pool_a = get_pool(ver_a)
    pool_b = get_pool(ver_b)
    if pool_a.version != pool_b.version:
        return 0
    a, b = card_indices(id_a), card_indices(id_b)
    return sum(ax["weight"] for i, ax in enumerate(pool_a.axes) if a[i] == b[i])


def prove_max_overlap(count: int = 10000) -> Dict[str, Any]:
    """Kiểm tra mức trùng tối đa trên TẤT CẢ các cặp trong `count` thẻ đầu tiên."""
    weights = [ax["weight"] for ax in get_pool().axes]
    cards = [card_indices(i) for i in range(1, count + 1)]
    # Gom các cặp trùng theo từng yếu tố: hai thẻ trùng >=3 yếu tố sẽ dùng chung một bộ ba -> đếm bộ ba lặp.
    repeated_triples = 0
    for i in range(N_AXES):
        for j in range(i + 1, N_AXES):
            for k in range(j + 1, N_AXES):
                seen = {c[i] * 1681 + c[j] * 41 + c[k] for c in cards}
                if len(seen) != count:
                    repeated_triples += 1
    max_two = sum(sorted(weights, reverse=True)[:2])
    return {
        "so_the": count,
        "so_cap": count * (count - 1) // 2,
        "so_bo_ba_bi_lap": repeated_triples,
        "so_yeu_to_trung_toi_da": 2 if repeated_triples == 0 else ">=3",
        "trong_so_trung_toi_da_pct": max_two if repeated_triples == 0 else None,
        "muc_xau_nhat_khi_lech_the_toi_da_pct": (
            max_two + 2 * MAX_CARD_DEVIATION_PCT if repeated_triples == 0 else None
        ),
    }


# ------------------------------------------------------------------ ĐO GIỐNG NHAU
_JP_PUNCT = re.compile(r"[\s、。，．,.!！?？…‥・「」『』（）()\[\]【】〈〉《》\-—―–~〜:：;；\"'“”]+")


def _char_grams(text: str, n: int = 3) -> set:
    t = _JP_PUNCT.sub("", text or "")
    return {t[i : i + n] for i in range(max(0, len(t) - n + 1))}


def title_similarity(a: str, b: str) -> float:
    ga, gb = _char_grams(a), _char_grams(b)
    return len(ga & gb) / len(ga | gb) if ga and gb else 0.0


def _tokens(text: str) -> List[str]:
    t = (text or "").lower()
    words = re.findall(r"[a-zà-ỹđ]+", t)
    out = words + [f"{x}_{y}" for x, y in zip(words, words[1:])]
    jp = "".join(re.findall(r"[぀-ヿ一-龯]+", t))
    out += [jp[i : i + 2] for i in range(max(0, len(jp) - 1))]
    return out


def rank_similar(query: str, docs: List[Tuple[str, str]], top_k: int = 6) -> List[Tuple[str, float]]:
    """Xếp hạng các tóm tắt gần nhất theo TF-IDF để chọn ra bài cần so kỹ về ý nghĩa."""
    if not docs:
        return []
    tfs = [Counter(_tokens(txt)) for _, txt in docs]
    df: Counter = Counter()
    for tf in tfs:
        df.update(tf.keys())
    total = len(docs) + 1

    def weigh(tf: Counter) -> Dict[str, float]:
        return {w: (1 + math.log(c)) * math.log(total / (1 + df.get(w, 0)) + 1) for w, c in tf.items()}

    qv = weigh(Counter(_tokens(query)))
    qn = math.sqrt(sum(v * v for v in qv.values())) or 1.0
    scored = []
    for (key, _), tf in zip(docs, tfs):
        dv = weigh(tf)
        dn = math.sqrt(sum(v * v for v in dv.values())) or 1.0
        dot = sum(v * dv.get(w, 0.0) for w, v in qv.items())
        scored.append((key, dot / (qn * dn)))
    scored.sort(key=lambda x: -x[1])
    return scored[:top_k]


def content_overlap_pct(scores: Dict[str, Any]) -> float:
    """Đổi điểm 0/1/2 của 10 tiêu chí thành % trùng. Thiếu hoặc sai điểm -> báo lỗi, không tự coi là 0."""
    total = 0.0
    for code, _, weight in CONTENT_DIMS:
        val = scores.get(code)
        if isinstance(val, bool) or val not in (0, 1, 2):
            raise ValueError(f"Thiếu hoặc sai điểm {code}: {val!r}")
        total += weight * val / 2.0
    return total


def adherence_pct(marks: Dict[str, Any], pool_version: Optional[str] = None) -> float:
    """Tính % đúng thẻ từ dấu 0/1 của 18 yếu tố. Thiếu yếu tố nào -> báo lỗi."""
    total = 0
    for ax in get_pool(pool_version).axes:
        val = marks.get(ax["code"])
        if isinstance(val, bool) or val not in (0, 1):
            raise ValueError(f"Thiếu hoặc sai dấu {ax['code']}: {val!r}")
        total += ax["weight"] * val
    return float(total)


# ------------------------------------------------------------------ KIỂM TRA BẢN NHÁP
SYNOPSIS_KEYS = ("muc_tieu", "bien_co", "sai_lam", "buoc_ngoat", "su_that", "ket_cuc")


def synopsis_text(item: Dict[str, Any]) -> str:
    syn = item.get("tom_tat") or {}
    return "\n".join(str(syn.get(k, "")).strip() for k in SYNOPSIS_KEYS)


def validate_item(item: Dict[str, Any], card: Dict[str, Any]) -> List[str]:
    """Kiểm tra hình thức của tiêu đề + tóm tắt. Trả về danh sách lỗi (rỗng = đạt)."""
    errs: List[str] = []
    title = str(item.get("title_ja") or "").strip()
    jp = len(re.findall(r"[぀-ヿ一-龯]", title))
    if jp < 25 or not 40 <= len(title) <= 100:
        errs.append(f"Tiêu đề Nhật phải dài 40–100 ký tự (hiện {len(title)}).")
    bad = [w for w in OLD_TITLE_WORDS if w in title]
    if bad:
        errs.append("Tiêu đề dùng từ của khuôn 'điều tra giấy tờ' cũ: " + ", ".join(bad))
    if len(str(item.get("title_vi") or "").strip()) < 15:
        errs.append("Thiếu bản dịch tiếng Việt của tiêu đề.")
    syn = item.get("tom_tat")
    if not isinstance(syn, dict):
        errs.append("Thiếu tóm tắt 6 dòng.")
    else:
        for k in SYNOPSIS_KEYS:
            if len(str(syn.get(k) or "").strip()) < 40:
                errs.append(f"Dòng tóm tắt '{k}' thiếu hoặc quá ngắn.")
    cast = str(item.get("nhan_vat") or "")
    if not any(h in cast for h in card["names"]["ho"]):
        errs.append("Nhân vật không dùng họ ghi trong thẻ.")
    return errs


# ------------------------------------------------------------------ LỊCH SỬ (SQLite)
ACTIVE_STATUSES = ("ACCEPTED", "WRITTEN")


class StoryHistory:
    """Lịch sử thẻ, tiêu đề, tóm tắt. Mã đã cấp KHÔNG BAO GIỜ cấp lại, kể cả khi bị loại hoặc bị xóa khỏi app."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._conn() as c:
            # Không dùng executescript(): lệnh đó tự COMMIT và làm mất giao dịch đang mở.
            for ddl in (
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
                """CREATE TABLE IF NOT EXISTS stories (
                    card_id INTEGER PRIMARY KEY, ma_id TEXT UNIQUE, status TEXT NOT NULL,
                    pool_version TEXT NOT NULL, title_ja TEXT DEFAULT '', title_vi TEXT DEFAULT '',
                    synopsis TEXT DEFAULT '', item_json TEXT DEFAULT '', check_json TEXT DEFAULT '',
                    created_at TEXT, updated_at TEXT)""",
                "CREATE TABLE IF NOT EXISTS legacy (ma_id TEXT PRIMARY KEY, title_ja TEXT, synopsis TEXT, source TEXT)",
                "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, card_id INTEGER, event TEXT, detail TEXT)",
            ):
                c.execute(ddl)
            row = c.execute("SELECT value FROM meta WHERE key='pool_version'").fetchone()
            cur_ver = get_pool().version
            if row is None:
                c.execute("INSERT INTO meta VALUES ('pool_version', ?)", (cur_ver,))
            elif row["value"] in KNOWN_V1_VERSIONS and cur_ver not in KNOWN_V1_VERSIONS:
                # Nâng cấp an toàn từ kho v1 sang v2: giữ nguyên bài v1 đã viết làm mốc đối chứng,
                # hủy giữ chỗ v1 chưa viết để cấp mã tiếp nối cho kho v2.
                old_ver = row["value"]
                c.execute(
                    "INSERT INTO meta VALUES ('pool_version_v1', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (old_ver,),
                )
                c.execute(
                    "UPDATE stories SET status='SUPERSEDED_V1', updated_at=? WHERE status='RESERVED' AND pool_version=?",
                    (self._now(), old_ver),
                )
                c.execute("UPDATE meta SET value=? WHERE key='pool_version'", (cur_ver,))
                self._event(c, None, "UPGRADE_POOL_V2", f"{old_ver} -> {cur_ver}")

    @contextmanager
    def _conn(self):
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    @staticmethod
    def _now() -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def _event(self, c, card_id: Optional[int], event: str, detail: str = "") -> None:
        c.execute(
            "INSERT INTO events (ts, card_id, event, detail) VALUES (?,?,?,?)",
            (self._now(), card_id, event, detail[:4000]),
        )

    def set_range(self, start: int, end: int) -> None:
        if not 1 <= start <= end <= MAX_CARD_ID:
            raise ValueError(f"Khoảng mã phải nằm trong 1–{MAX_CARD_ID}.")
        with self._conn() as c:
            for k, v in (("range_start", start), ("range_end", end)):
                c.execute("INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))
            self._event(c, None, "SET_RANGE", f"{start}-{end}")

    def interrupted(self, owner: str) -> List[int]:
        """
        Mã do `owner` giữ chỗ nhưng bị gián đoạn (chưa đạt, chưa bị loại) -> được làm TIẾP trên đúng thẻ đó.
        Mã giữ chỗ bằng dòng lệnh không thuộc owner này nên không bao giờ bị lấy.
        """
        with self._conn() as c:
            return [r["card_id"] for r in c.execute(
                "SELECT s.card_id FROM stories s WHERE s.status='RESERVED' AND s.pool_version=? AND EXISTS ("
                "SELECT 1 FROM events e WHERE e.card_id=s.card_id AND e.event='RESERVED' AND e.detail=?) "
                "ORDER BY s.card_id",
                (get_pool().version, owner),
            )]

    def reserve(self, count: int, owner: str = "dong_lenh") -> List[int]:
        """Giữ chỗ `count` mã thẻ kế tiếp trong một giao dịch (hai tiến trình không thể nhận cùng mã)."""
        version = get_pool().version
        with self._conn() as c:
            meta = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM meta")}
            if meta.get("pool_version") != version:
                raise RuntimeError(
                    f"Kho yếu tố đã bị thay đổi (lịch sử dùng {meta.get('pool_version')}, hiện tại {version}). "
                    "Dừng cấp thẻ vì thẻ mới sẽ không còn bảo đảm khác thẻ cũ."
                )
            lo = int(meta.get("range_start", 1))
            hi = int(meta.get("range_end", MAX_CARD_ID))
            last = c.execute(
                "SELECT MAX(card_id) m FROM stories WHERE card_id BETWEEN ? AND ?", (lo, hi)
            ).fetchone()["m"]
            first = (last + 1) if last else lo
            if first + count - 1 > hi:
                raise RuntimeError(f"Khoảng mã {lo}–{hi} chỉ còn {max(0, hi - first + 1)} thẻ.")
            ids = list(range(first, first + count))
            now = self._now()
            for cid in ids:
                c.execute(
                    "INSERT INTO stories (card_id, ma_id, status, pool_version, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                    (cid, f"S{cid:05d}", "RESERVED", version, now, now),
                )
                self._event(c, cid, "RESERVED", owner)
            return ids

    def accept(self, card_id: int, item: Dict[str, Any], check: Dict[str, Any]) -> None:
        with self._conn() as c:
            cur = c.execute(
                "UPDATE stories SET status='ACCEPTED', title_ja=?, title_vi=?, synopsis=?, item_json=?, check_json=?, updated_at=? "
                "WHERE card_id=? AND status='RESERVED'",
                (
                    item["title_ja"], item.get("title_vi", ""), synopsis_text(item),
                    json.dumps(item, ensure_ascii=False), json.dumps(check, ensure_ascii=False),
                    self._now(), card_id,
                ),
            )
            if cur.rowcount != 1:
                raise RuntimeError(f"Mã thẻ {card_id} chưa được giữ chỗ hoặc đã dùng.")
            self._event(c, card_id, "ACCEPTED", json.dumps(check, ensure_ascii=False))

    def reject(self, card_id: int, reason: str) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE stories SET status='REJECTED', check_json=?, updated_at=? WHERE card_id=? AND status='RESERVED'",
                (json.dumps({"ly_do": reason}, ensure_ascii=False), self._now(), card_id),
            )
            self._event(c, card_id, "REJECTED", reason)

    def log(self, card_id: Optional[int], event: str, detail: str = "") -> None:
        with self._conn() as c:
            self._event(c, card_id, event, detail)

    def mark_written(self, ma_id: str, detail: str = "") -> None:
        with self._conn() as c:
            row = c.execute("SELECT card_id FROM stories WHERE ma_id=?", (ma_id,)).fetchone()
            if row:
                c.execute(
                    "UPDATE stories SET status='WRITTEN', updated_at=? WHERE card_id=? AND status IN ('ACCEPTED','WRITTEN')",
                    (self._now(), row["card_id"]),
                )
                self._event(c, row["card_id"], "WRITTEN", detail)

    def add_legacy(self, rows: Iterable[Tuple[str, str, str, str]]) -> int:
        added = 0
        with self._conn() as c:
            for ma_id, title, syn, src in rows:
                added += c.execute(
                    "INSERT OR IGNORE INTO legacy (ma_id, title_ja, synopsis, source) VALUES (?,?,?,?)",
                    (ma_id, title, syn, src),
                ).rowcount
            if added:
                self._event(c, None, "IMPORT_LEGACY", str(added))
        return added

    def get(self, ma_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM stories WHERE ma_id=?", (ma_id,)).fetchone()
            return dict(row) if row else None

    def active(self) -> List[Dict[str, Any]]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM stories WHERE status IN ('ACCEPTED','WRITTEN') ORDER BY card_id")]

    def compare_docs(self) -> List[Dict[str, str]]:
        """Toàn bộ truyện cũ và mới dùng để so trùng."""
        with self._conn() as c:
            docs = [
                {
                    "key": r["ma_id"],
                    "title": r["title_ja"],
                    "synopsis": r["synopsis"],
                    "pool_version": r["pool_version"],
                }
                for r in c.execute(
                    "SELECT ma_id, title_ja, synopsis, pool_version FROM stories WHERE status IN ('ACCEPTED','WRITTEN')"
                )
            ]
            docs += [
                {"key": r["ma_id"], "title": r["title_ja"] or "", "synopsis": r["synopsis"] or "", "pool_version": ""}
                for r in c.execute("SELECT ma_id, title_ja, synopsis FROM legacy")
            ]
            return docs

    def stats(self) -> Dict[str, Any]:
        with self._conn() as c:
            by = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM stories GROUP BY status")}
            meta = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM meta")}
            legacy = c.execute("SELECT COUNT(*) n FROM legacy").fetchone()["n"]
            last = c.execute("SELECT MAX(card_id) m FROM stories").fetchone()["m"] or 0
        return {
            "trang_thai": by, "truyen_cu_da_nhap": legacy, "ma_cao_nhat_da_cap": last,
            "khoang_ma": [int(meta.get("range_start", 1)), int(meta.get("range_end", MAX_CARD_ID))],
            "phien_ban_kho": meta.get("pool_version"), "tong_so_the": MAX_CARD_ID, "file": str(self.db_path),
        }

    def export_csv(self, out_path: Path) -> int:
        with self._conn() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM stories ORDER BY card_id")]
        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Mã", "Trạng thái", "Tiêu đề Nhật", "Dịch Việt", "Tóm tắt", "Kết quả kiểm tra", "Ngày tạo", "Cập nhật"])
            for r in rows:
                w.writerow([r["ma_id"], r["status"], r["title_ja"], r["title_vi"], r["synopsis"], r["check_json"], r["created_at"], r["updated_at"]])
        return len(rows)


TITLE_SIM_LIMIT = 0.45


def check_title_duplicate(title: str, docs: List[Dict[str, str]]) -> Tuple[bool, str, float]:
    best_key, best = "", 0.0
    for d in docs:
        s = title_similarity(title, d["title"])
        if s > best:
            best_key, best = d["key"], s
    return best >= TITLE_SIM_LIMIT, best_key, best


def default_db_path() -> Path:
    env = os.environ.get("STORY_HISTORY_DB", "").strip()
    if env:
        return Path(env)
    # adas_skills/01_story_title_history/scripts/story_cards.py -> thư mục gốc của app
    return Path(__file__).resolve().parents[3] / "lich_su_truyen" / "lich_su_truyen.db"


# ------------------------------------------------------------------ DÒNG LỆNH
def _main(argv: List[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not argv:
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd == "the":
        for a in args:
            print(render_card(make_card(int(a)), with_title_style=True) + "\n")
        return 0
    if cmd == "chung-minh":
        print(json.dumps(prove_max_overlap(int(args[0]) if args else 10000), ensure_ascii=False, indent=2))
        return 0
    hist = StoryHistory(default_db_path())
    if cmd == "giu-cho":
        for cid in hist.reserve(int(args[0])):
            print(render_card(make_card(cid), with_title_style=True) + "\n")
        return 0
    if cmd == "kiem-tra":
        items = json.loads(Path(args[0]).read_text(encoding="utf-8-sig"))
        failed = 0
        for item in items if isinstance(items, list) else [items]:
            card = make_card(int(str(item["ma_id"]).lstrip("Ss")))
            docs = hist.compare_docs()
            errs = validate_item(item, card)
            dup, key, sim = check_title_duplicate(str(item.get("title_ja", "")), docs)
            if dup:
                errs.append(f"Tiêu đề giống {key} ({sim:.0%}).")
            near = rank_similar(synopsis_text(item), [(d["key"], d["synopsis"]) for d in docs])
            overlaps = item.get("diem_trung")
            if near and not overlaps:
                errs.append("Chưa chấm trùng nội dung với các bài gần nhất: " + ", ".join(k for k, _ in near))
            worst = 0.0
            for k, _ in near:
                if overlaps:
                    if k not in overlaps:
                        errs.append(f"Thiếu điểm so với {k}.")
                        continue
                    pct = content_overlap_pct(overlaps[k])
                    worst = max(worst, pct)
                    if pct > MAX_SYNOPSIS_OVERLAP_PCT:
                        errs.append(f"Trùng tóm tắt {pct:.0f}% với {k} (giới hạn {MAX_SYNOPSIS_OVERLAP_PCT:.0f}%).")
            if errs:
                failed += 1
                hist.log(card["card_id"], "CHECK_FAIL", "; ".join(errs))
                print(f"❌ {card['ma_id']}: " + "; ".join(errs))
            else:
                hist.accept(card["card_id"], item, {"trung_noi_dung_cao_nhat": worst, "giong_tieu_de": round(sim, 3)})
                print(f"✅ {card['ma_id']}: đã lưu (trùng cao nhất {worst:.0f}%)")
        return 1 if failed else 0
    if cmd == "lich-su":
        print(json.dumps(hist.stats(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "xuat":
        print(f"Đã xuất {hist.export_csv(Path(args[0]))} dòng.")
        return 0
    if cmd == "dat-khoang":
        hist.set_range(int(args[0]), int(args[1]))
        print("Đã đặt khoảng mã.")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
