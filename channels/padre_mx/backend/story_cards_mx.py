# -*- coding: utf-8 -*-
"""
Lõi quản trị dấu vân tay, lịch sử truyện và đo độ trùng lặp cho kênh Mexico Ông Già (es-MX).

Thay thế lõi `story_cards.py` tiếng Nhật bằng chuẩn tương thích `PADRE MX V5.2`
nhưng giữ nguyên hợp đồng API (`CONTENT_DIMS`, `StoryHistory`, `_char_grams`,
`rank_similar`, `content_overlap_pct`, `check_title_duplicate`, `synopsis_text`)
để `story_diversity.py` và `cluster_classifier.py` vận hành đồng nhất.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_OVERLAP_PCT = 30.0
MAX_SYNOPSIS_OVERLAP_PCT = 30.0
MAX_CARD_DEVIATION_PCT = 12.0
MIN_CARD_ADHERENCE_PCT = 100.0 - MAX_CARD_DEVIATION_PCT
TITLE_SIM_LIMIT = 0.50

END_MARK = "END-OF-REPLY"

# Thang đo trùng nội dung 10 trục (Tổng = 100 điểm) cho drama gia đình / phụ thân Mexico
CONTENT_DIMS: Tuple[Tuple[str, str, int], ...] = (
    ("D1", "Cấu trúc quan hệ & động cơ gia đình trung tâm (người cha, con ruột, dâu/rể, thông gia)", 15),
    ("D2", "Sự thật ngầm / tài sản ẩn / hy sinh cốt lõi bị che giấu", 15),
    ("D3", "Chuỗi nhân quả 7 phần (khởi phát → leo thang → biến cố → đối chất → kết quả)", 15),
    ("D4", "Kết cục thực tế của người cha và nhóm phản diện (trả giá pháp lý/xã hội)", 12),
    ("D5", "Cảnh cao trào vạch trần / khoảnh khắc công lý đảo chiều", 10),
    ("D6", "Nghề nghiệp cụ thể của người cha & bối cảnh vùng miền Mexico", 8),
    ("D7", "Vật chứng vật lý / giấy tờ / di chúc / sao kê quyết định cục diện", 8),
    ("D8", "Thông điệp nhân văn đọng lại cuối truyện", 7),
    ("D9", "Cú lật tâm lý / phản bội hoặc đồng minh bất ngờ", 5),
    ("D10", "Chi tiết gợi nhớ / biểu tượng vật chất xuyên suốt (đồng hồ, sổ, xưởng, cây...)", 5),
)

SPANISH_STOPWORDS = frozenset({
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "al", "a",
    "en", "y", "o", "pero", "por", "para", "con", "sin", "sobre", "su", "sus",
    "mi", "mis", "tu", "tus", "se", "le", "les", "lo", "que", "quien", "como",
    "cuando", "donde", "esta", "este", "esto", "ese", "esa", "eso", "fue", "era",
    "son", "es", "ha", "han", "habia", "entre", "hasta", "desde", "despues",
    "todos", "todo", "toda", "todas", "mas", "muy", "ya", "no", "si", "ni",
})


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_es_text(text: str) -> str:
    cleaned = strip_accents(str(text or "")).lower()
    cleaned = re.sub(r"[^a-z0-9\s]+", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _char_grams(text: str, n: int = 8) -> set:
    """Trích xuất n-gram hỗn hợp từ + ký tự es-MX để đo trùng nguyên văn nhanh."""
    norm = normalize_es_text(text)
    if not norm:
        return set()
    compact = norm.replace(" ", "_")
    grams = set()
    if len(compact) <= n:
        grams.add(compact)
    else:
        step = 1 if len(compact) < 6000 else 2
        for idx in range(0, len(compact) - n + 1, step):
            grams.add(compact[idx : idx + n])
    words = [w for w in norm.split() if len(w) > 2 and w not in SPANISH_STOPWORDS]
    for idx in range(max(0, len(words) - 3)):
        grams.add("W:" + " ".join(words[idx : idx + 4]))
    return grams


def _word_counter(text: str) -> Counter:
    norm = normalize_es_text(text)
    tokens = [w for w in norm.split() if len(w) > 1 and w not in SPANISH_STOPWORDS]
    bigrams = [f"{tokens[i]}_{tokens[i+1]}" for i in range(max(0, len(tokens) - 1))]
    c = Counter(tokens)
    c.update(bigrams)
    if len(norm) >= 3:
        compact = norm.replace(" ", "")
        c.update(compact[i : i + 3] for i in range(max(0, len(compact) - 2)))
    return c


def title_similarity(title_a: str, title_b: str) -> float:
    na = normalize_es_text(title_a)
    nb = normalize_es_text(title_b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ca = _word_counter(na)
    cb = _word_counter(nb)
    common = set(ca.keys()) & set(cb.keys())
    num = sum(ca[k] * cb[k] for k in common)
    den = math.sqrt(sum(v * v for v in ca.values()) * sum(v * v for v in cb.values()))
    return round(num / den, 4) if den > 0 else 0.0


def check_title_duplicate(title: str, docs: List[Dict[str, str]]) -> Tuple[bool, str, float]:
    best_key = ""
    best = 0.0
    for d in docs:
        s = title_similarity(title, str(d.get("title") or d.get("title_ja") or d.get("title_es") or ""))
        if s > best:
            best_key = str(d.get("key") or d.get("ma_id") or d.get("story_id") or "")
            best = s
    return best >= TITLE_SIM_LIMIT, best_key, best


def rank_similar(query: str, pairs: List[Tuple[str, str]], top_k: int = 8) -> List[Tuple[str, float]]:
    q_counter = _word_counter(query)
    if not q_counter:
        return [(k, 0.0) for k, _ in pairs[:top_k]]
    q_norm = math.sqrt(sum(v * v for v in q_counter.values()))
    scored: List[Tuple[str, float]] = []
    for k, txt in pairs:
        tc = _word_counter(txt)
        if not tc:
            scored.append((k, 0.0))
            continue
        common = set(q_counter.keys()) & set(tc.keys())
        num = sum(q_counter[c] * tc[c] for c in common)
        den = q_norm * math.sqrt(sum(v * v for v in tc.values()))
        scored.append((k, (num / den) if den > 0 else 0.0))
    scored.sort(key=lambda x: (-x[1], x[0]))
    return scored[:top_k]


def content_overlap_pct(marks: Dict[str, Any]) -> float:
    """Tính % trùng dựa trên bảng trọng số CONTENT_DIMS (D1..D10)."""
    total = 0.0
    max_total = float(sum(w for _, _, w in CONTENT_DIMS)) or 100.0
    for code, _, weight in CONTENT_DIMS:
        raw = marks.get(code, 0)
        try:
            val = float(raw)
        except Exception:
            val = 0.0
        # Nếu AI trả 0/1/2 (0=khác, 1=gần giống 50%, 2=giống hệt 100%) hoặc 0..100:
        if val <= 2.0 and str(raw).strip() in {"0", "1", "2", "0.0", "1.0", "2.0", "0.5", "1.5"}:
            frac = max(0.0, min(1.0, val / 2.0))
        elif val > 2.0:
            frac = max(0.0, min(1.0, val / 100.0))
        else:
            frac = max(0.0, min(1.0, val))
        total += weight * frac
    return round(100.0 * total / max_total, 1)


def synopsis_text(item: Dict[str, Any]) -> str:
    if not isinstance(item, dict):
        return ""
    parts: List[str] = []
    for key in (
        "mini_outline_vi",
        "story_synopsis",
        "summary_vi",
        "tom_tat",
        "synopsis",
        "premise_vi",
        "evidence_proof",
        "reveal_1",
        "reveal_2",
        "reveal_3",
    ):
        val = str(item.get(key) or "").strip()
        if val:
            parts.append(f"{key}: {val}")
    return "\n".join(parts)


class _PoolInfo:
    version = "PADRE_MX_V5_2"


def get_pool() -> _PoolInfo:
    return _PoolInfo()


def card_overlap_pct(a: int, b: int, ver_a: str = "", ver_b: str = "") -> float:
    return 0.0


def adherence_pct(marks: Dict[str, Any], pool_version: Optional[str] = None) -> float:
    vals = []
    for v in (marks or {}).values():
        try:
            vals.append(1.0 if float(v) >= 0.5 else 0.0)
        except Exception:
            pass
    if not vals:
        return 100.0
    return round(100.0 * sum(vals) / len(vals), 1)


def render_card(card: Dict[str, Any], with_title_style: bool = False) -> str:
    return json.dumps(card or {}, ensure_ascii=False, indent=2)


def make_card(card_id: int) -> Dict[str, Any]:
    return {"card_id": int(card_id), "ma_id": f"MX{int(card_id):04d}", "pool_version": "PADRE_MX_V5_2"}


def validate_item(item: Dict[str, Any], card: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    title = str(item.get("title_es") or item.get("title_ja") or "").strip()
    if len(title) < 25:
        errs.append("Tiêu đề quá ngắn")
    return errs


class StoryHistory:
    """Kho SQLite lưu lịch sử kịch bản / tiêu đề cũ của Mexico Ông Già để chống trùng dài hạn."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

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

    def _init_db(self) -> None:
        with self._conn() as c:
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS stories (
                    card_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ma_id TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ACCEPTED',
                    pool_version TEXT DEFAULT 'PADRE_MX_V5_2',
                    title_ja TEXT DEFAULT '',
                    title_vi TEXT DEFAULT '',
                    synopsis TEXT DEFAULT '',
                    item_json TEXT DEFAULT '{}',
                    check_json TEXT DEFAULT '{}',
                    created_at TEXT DEFAULT '',
                    updated_at TEXT DEFAULT ''
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS legacy (
                    ma_id TEXT PRIMARY KEY,
                    title_ja TEXT DEFAULT '',
                    synopsis TEXT DEFAULT '',
                    source TEXT DEFAULT ''
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    card_id INTEGER,
                    event TEXT NOT NULL,
                    detail TEXT DEFAULT ''
                )
                """
            )

    @staticmethod
    def _now() -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def add_legacy(self, rows: Iterable[Tuple[str, str, str, str]]) -> int:
        added = 0
        with self._conn() as c:
            for ma_id, title, syn, src in rows:
                added += c.execute(
                    "INSERT OR IGNORE INTO legacy (ma_id, title_ja, synopsis, source) VALUES (?,?,?,?)",
                    (str(ma_id), str(title), str(syn), str(src)),
                ).rowcount
            if added:
                c.execute(
                    "INSERT INTO events (ts, card_id, event, detail) VALUES (?,?,?,?)",
                    (self._now(), None, "IMPORT_LEGACY", str(added)),
                )
        return added

    def mark_written(self, ma_id: str, detail: str = "") -> None:
        with self._conn() as c:
            now = self._now()
            cur = c.execute(
                "UPDATE stories SET status='WRITTEN', updated_at=? WHERE ma_id=?",
                (now, str(ma_id)),
            )
            if cur.rowcount == 0:
                c.execute(
                    "INSERT OR IGNORE INTO stories (ma_id, status, created_at, updated_at) VALUES (?,?,?,?)",
                    (str(ma_id), "WRITTEN", now, now),
                )
            c.execute(
                "INSERT INTO events (ts, card_id, event, detail) VALUES (?,?,?,?)",
                (now, None, "WRITTEN", f"{ma_id}: {detail}"[:3900]),
            )

    def get(self, ma_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM stories WHERE ma_id=?", (str(ma_id),)).fetchone()
            return dict(row) if row else None

    def compare_docs(self) -> List[Dict[str, str]]:
        with self._conn() as c:
            docs = [
                {
                    "key": r["ma_id"],
                    "title": r["title_ja"] or "",
                    "synopsis": r["synopsis"] or "",
                    "pool_version": r["pool_version"] or "PADRE_MX_V5_2",
                }
                for r in c.execute("SELECT ma_id, title_ja, synopsis, pool_version FROM stories")
            ]
            docs += [
                {"key": r["ma_id"], "title": r["title_ja"] or "", "synopsis": r["synopsis"] or "", "pool_version": "LEGACY"}
                for r in c.execute("SELECT ma_id, title_ja, synopsis FROM legacy")
            ]
            return docs

    def stats(self) -> Dict[str, Any]:
        with self._conn() as c:
            by = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM stories GROUP BY status")}
            legacy = c.execute("SELECT COUNT(*) n FROM legacy").fetchone()["n"]
        return {
            "trang_thai": by,
            "truyen_cu_da_nhap": legacy,
            "phien_ban_kho": "PADRE_MX_V5_2",
            "file": str(self.db_path),
        }

    def export_csv(self, out_path: Path) -> int:
        with self._conn() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM stories ORDER BY card_id")]
        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Mã", "Trạng thái", "Tiêu đề es-MX", "Dịch Việt", "Tóm tắt", "Cập nhật"])
            for r in rows:
                w.writerow([r["ma_id"], r["status"], r["title_ja"], r["title_vi"], r["synopsis"], r["updated_at"]])
        return len(rows)
