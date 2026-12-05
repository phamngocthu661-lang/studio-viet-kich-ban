# -*- coding: utf-8 -*-
"""
Phễu Chống Trùng Đa Tầng Dùng Chung (`nhat_drama` & `padre_mx`) cho kho 300–3.000+ bài:
1. Tầng 2 Lọc Ứng Viên ($0 token):
   - Embedding ngữ nghĩa đa ngữ chạy offline trên CPU (`Xenova/multilingual-e5-small` ONNX quantized ~118MB)
     lưu tại `%LOCALAPPDATA%\\StudioTongHop\\models\\multilingual-e5-small-onnx` (tự fallback sang TF-IDF nếu thiếu mạng/gói).
   - TF-IDF đa trường tách trục cốt lõi (`D1 + D2 + D3 + D5 + core_spine`) & toàn bộ `D1..D10 + title` (`scikit-learn` + fallback pure Python).
   - Quét chỉ mục đảo 8-gram nguyên văn $O(N \\cdot L)$ cho toàn bộ kho kịch bản hoàn chỉnh.
   - Gộp lưới Top-K mặc định 16 đối thủ nguy hiểm nhất mỗi bài -> giữ nguyên độ phủ trên toàn kho 3.000 bài.
2. Khóa Lõi Cốt Truyện (`(D1 + D2 + D3) >= 50%`):
   - Chặn các ca đổi bối cảnh/đồ vật (`D6..D10 = 0`) làm tụt tổng điểm xuống dưới 30%–35% dù trùng xương sống.
3. Kiểm chứng Recall (`backtest_prefilter_recall`) và phân tích thời gian reset 429 (`parse_429_reset_seconds`).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None  # type: ignore

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
except Exception:  # pragma: no cover
    TfidfVectorizer = None  # type: ignore

CORE_AXES_DEFAULT: Tuple[str, ...] = ("D1", "D2", "D3")
DEFAULT_TOP_K = 16
DEFAULT_BATCH_SIZE = 8
DEFAULT_CORE_LOCK_PCT = 50.0
DEFAULT_VERBATIM_ALERT_PCT = 10.0

HF_MODEL_REPO = "Xenova/multilingual-e5-small"
ONNX_FILES: Dict[str, str] = {
    "model_quantized.onnx": f"https://huggingface.co/{HF_MODEL_REPO}/resolve/main/onnx/model_quantized.onnx",
    "tokenizer.json": f"https://huggingface.co/{HF_MODEL_REPO}/resolve/main/tokenizer.json",
}
EMBED_CACHE_TAG = "e5s_q8_v1"

_MODEL_DL_LOCK = threading.Lock()
_EMBEDDER_LOCK = threading.Lock()
_EMBEDDER_CACHE: Dict[str, "OfflineSemanticEmbedder"] = {}


def normalize_text(text: str) -> str:
    """Chuẩn hóa chữ thường, giữ nguyên chữ Nhật/Việt/Tây Ban Nha nhưng gom khoảng trắng."""
    raw = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", " ", raw).strip()


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def pair_key(sha_a: str, sha_b: str) -> str:
    a, b = sorted((str(sha_a), str(sha_b)))
    return f"{a}|{b}"


def get_embed_model_dir() -> Path:
    """Trả về thư mục lưu model Embedding ONNX bên ngoài repo (an toàn cho Git/OTA)."""
    override = os.environ.get("STUDIO_EMBED_MODEL_DIR", "").strip()
    if override:
        return Path(override)
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app) / "StudioTongHop" / "models" / "multilingual-e5-small-onnx"


def has_onnx_embedding_runtime() -> bool:
    if np is None:
        return False
    try:
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
        return True
    except Exception:
        return False


def ensure_embedding_model_ready(
    model_dir: Optional[Path] = None,
    timeout_sec: float = 120.0,
    allow_download: Optional[bool] = None,
) -> Tuple[bool, str]:
    """Đảm bảo đủ `model_quantized.onnx` + `tokenizer.json` trong thư mục ngoài repo."""
    if not has_onnx_embedding_runtime():
        return False, "Chưa cài onnxruntime/tokenizers/numpy -> tự dùng bộ lọc TF-IDF."
    target = Path(model_dir) if model_dir else get_embed_model_dir()
    model_p = target / "model_quantized.onnx"
    tok_p = target / "tokenizer.json"
    if model_p.is_file() and model_p.stat().st_size > 10_000_000 and tok_p.is_file() and tok_p.stat().st_size > 100_000:
        return True, f"Model Embedding ONNX sẵn sàng ({target})"

    if allow_download is None:
        allow_download = os.environ.get("STUDIO_DISABLE_EMBED_DOWNLOAD", "").strip() != "1"
    if not allow_download:
        return False, "Đã tắt tải model Embedding (STUDIO_DISABLE_EMBED_DOWNLOAD=1) -> dùng TF-IDF."

    with _MODEL_DL_LOCK:
        if model_p.is_file() and model_p.stat().st_size > 10_000_000 and tok_p.is_file() and tok_p.stat().st_size > 100_000:
            return True, f"Model Embedding ONNX sẵn sàng ({target})"
        target.mkdir(parents=True, exist_ok=True)
        for fname, url in ONNX_FILES.items():
            dst = target / fname
            min_size = 10_000_000 if fname.endswith(".onnx") else 100_000
            if dst.is_file() and dst.stat().st_size > min_size:
                continue
            tmp = target / f".{fname}.{time.time_ns()}.tmp"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "StudioTongHop-Dedup/1.0"})
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp, open(tmp, "wb") as fh:
                    while True:
                        chunk = resp.read(1024 * 512)
                        if not chunk:
                            break
                        fh.write(chunk)
                if tmp.stat().st_size <= min_size:
                    raise RuntimeError(f"File tải về quá nhỏ ({tmp.stat().st_size} bytes)")
                tmp.replace(dst)
            except Exception as exc:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except Exception:
                    pass
                return False, f"Không tải được {fname} ({exc}) -> tự dùng TF-IDF."
    return True, f"Đã tải xong Model Embedding ONNX ({target})"


class OfflineSemanticEmbedder:
    """Bộ mã hóa vector ngữ nghĩa đa ngữ chạy CPU qua ONNX Runtime (không phụ thuộc PyTorch)."""

    def __init__(self, model_dir: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.model_dir = Path(model_dir)
        self.tokenizer = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding(pad_id=1, pad_token="<pad>", length=None)
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, min(6, os.cpu_count() or 4))
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(
            str(self.model_dir / "model_quantized.onnx"),
            sess_options=so,
            providers=["CPUExecutionProvider"],
        )
        self.input_names = {i.name for i in self.session.get_inputs()}

    def encode(self, texts: Sequence[str], batch_size: int = 32) -> "np.ndarray":
        assert np is not None
        if not texts:
            return np.zeros((0, 384), dtype=np.float32)
        prefixed = [
            t if str(t).startswith(("passage: ", "query: ")) else f"passage: {normalize_text(t)}"
            for t in texts
        ]
        vecs: List[np.ndarray] = []
        for start in range(0, len(prefixed), batch_size):
            batch = prefixed[start : start + batch_size]
            encs = self.tokenizer.encode_batch(batch)
            input_ids = np.array([e.ids for e in encs], dtype=np.int64)
            attn = np.array([e.attention_mask for e in encs], dtype=np.int64)
            feed: Dict[str, Any] = {"input_ids": input_ids, "attention_mask": attn}
            if "token_type_ids" in self.input_names:
                feed["token_type_ids"] = np.zeros_like(input_ids, dtype=np.int64)
            out = self.session.run(None, feed)[0]  # (B, L, H)
            mask = attn[:, :, None].astype(np.float32)
            pooled = (out.astype(np.float32) * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            vecs.append(pooled / np.clip(norms, 1e-9, None))
        return np.vstack(vecs).astype(np.float32)


def get_offline_embedder(
    model_dir: Optional[Path] = None,
    allow_download: Optional[bool] = None,
) -> Tuple[Optional[OfflineSemanticEmbedder], str]:
    target = Path(model_dir) if model_dir else get_embed_model_dir()
    ok, msg = ensure_embedding_model_ready(target, allow_download=allow_download)
    if not ok:
        return None, msg
    key = str(target.resolve())
    with _EMBEDDER_LOCK:
        emb = _EMBEDDER_CACHE.get(key)
        if emb is None:
            try:
                emb = OfflineSemanticEmbedder(target)
                _EMBEDDER_CACHE[key] = emb
            except Exception as exc:
                return None, f"Lỗi khởi tạo ONNX Embedder ({exc}) -> tự dùng TF-IDF."
        return emb, msg


def extract_core_spine(fp: Dict[str, Any]) -> str:
    """Lấy trường Xương sống 120 chữ (hoặc tự ghép từ D1, D2, D3, D5 nếu là cache cũ)."""
    if not isinstance(fp, dict):
        return ""
    for k in ("XƯƠNG_SỐNG", "XUONG_SONG", "core_spine", "CORE_SPINE"):
        val = str(fp.get(k) or "").strip()
        if val:
            return val
    parts = [str(fp.get(k) or "").strip() for k in ("D1", "D2", "D3", "D5") if str(fp.get(k) or "").strip()]
    return " | ".join(parts)


def build_structured_texts(fp: Dict[str, Any], title: str = "") -> Dict[str, str]:
    """Tạo 3 khung văn bản phục vụ mã hóa Vector & TF-IDF đa trường."""
    if not isinstance(fp, dict):
        fp = {}
    spine = extract_core_spine(fp)
    d_vals = {f"D{i}": normalize_text(str(fp.get(f"D{i}") or "")) for i in range(1, 11)}
    core_parts = [p for p in (spine, d_vals["D1"], d_vals["D2"], d_vals["D3"], d_vals["D5"]) if p]
    full_parts = [normalize_text(title)] + ([spine] if spine else []) + [d_vals[f"D{i}"] for i in range(1, 11) if d_vals[f"D{i}"]]
    core_text = " | ".join(core_parts)
    full_text = " | ".join(p for p in full_parts if p)
    embed_text = f"{spine} | {d_vals['D1']} | {d_vals['D2']} | {d_vals['D3']} | {d_vals['D4']} | {d_vals['D5']}"
    if not embed_text.strip(" |"):
        embed_text = full_text
    return {
        "core_text": core_text or normalize_text(title),
        "full_text": full_text or normalize_text(title),
        "embed_text": normalize_text(embed_text)[:2000],
        "title_text": normalize_text(title),
    }


def _pure_python_tfidf_similarity(docs: List[str]) -> List[List[float]]:
    """Fallback Cosine TF-IDF thuần Python khi máy chưa có scikit-learn."""
    def _toks(s: str) -> List[str]:
        low = strip_accents(s).lower()
        words = re.findall(r"[a-z0-9]+|[぀-ヿ一-龯]{2}", low)
        bigrams = [f"{a}_{b}" for a, b in zip(words, words[1:])]
        compact = re.sub(r"\s+", "", low)
        c3 = [compact[i : i + 3] for i in range(max(0, len(compact) - 2))]
        return words + bigrams + c3

    tfs = [Counter(_toks(d)) for d in docs]
    df: Counter = Counter()
    for tf in tfs:
        df.update(tf.keys())
    n_docs = len(docs) + 1
    vecs: List[Dict[str, float]] = []
    norms: List[float] = []
    for tf in tfs:
        v = {w: (1.0 + math.log(c)) * (math.log(n_docs / (1.0 + df.get(w, 0))) + 1.0) for w, c in tf.items()}
        norm = math.sqrt(sum(val * val for val in v.values())) or 1.0
        vecs.append(v)
        norms.append(norm)
    mat = [[0.0] * len(docs) for _ in range(len(docs))]
    for i in range(len(docs)):
        mat[i][i] = 1.0
        vi, ni = vecs[i], norms[i]
        for j in range(i + 1, len(docs)):
            vj, nj = vecs[j], norms[j]
            if len(vi) > len(vj):
                vi_s, vj_l = vj, vi
            else:
                vi_s, vj_l = vi, vj
            dot = sum(val * vj_l.get(k, 0.0) for k, val in vi_s.items())
            sim = dot / (ni * nj)
            mat[i][j] = sim
            mat[j][i] = sim
    return mat


def _compute_tfidf_cosine_matrix(texts: Sequence[str]):
    docs = [strip_accents(normalize_text(t)).lower() or "empty" for t in texts]
    n = len(docs)
    if n == 0:
        return None
    if TfidfVectorizer is not None and np is not None:
        try:
            vec_w = TfidfVectorizer(
                ngram_range=(1, 2),
                sublinear_tf=True,
                token_pattern=r"(?u)\b\w+\b|[぀-ヿ一-龯]",
                min_df=1,
            )
            mw = vec_w.fit_transform(docs)
            vec_c = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 4), sublinear_tf=True, min_df=1)
            mc = vec_c.fit_transform(docs)
            sw = (mw @ mw.T).toarray()
            sc_m = (mc @ mc.T).toarray()
            return (0.65 * sw + 0.35 * sc_m).astype(np.float32)
        except Exception:
            pass
    mat = _pure_python_tfidf_similarity(docs)
    if np is not None:
        return np.array(mat, dtype=np.float32)
    return mat


def _compute_cached_embeddings(
    items: Sequence[Dict[str, Any]],
    embed_texts: Sequence[str],
    embed_cache_path: Optional[Path] = None,
    allow_download: Optional[bool] = None,
) -> Tuple[Optional[Any], str]:
    if np is None or len(items) == 0:
        return None, "Không có numpy -> dùng TF-IDF."
    emb, msg = get_offline_embedder(allow_download=allow_download)
    if emb is None:
        return None, msg

    cached_vecs: Dict[str, np.ndarray] = {}
    if embed_cache_path is not None and embed_cache_path.is_file():
        try:
            with np.load(embed_cache_path, allow_pickle=False) as npz:
                keys = npz["keys"]
                vecs = npz["vecs"]
                for k, v in zip(keys, vecs):
                    cached_vecs[str(k)] = v
        except Exception:
            cached_vecs = {}

    item_hashes: List[str] = []
    todo_idx: List[int] = []
    todo_texts: List[str] = []
    for idx, txt in enumerate(embed_texts):
        h = hashlib.sha256(f"{EMBED_CACHE_TAG}|{txt}".encode("utf-8")).hexdigest()[:24]
        item_hashes.append(h)
        if h not in cached_vecs:
            todo_idx.append(idx)
            todo_texts.append(txt)

    if todo_texts:
        new_vecs = emb.encode(todo_texts)
        for pos, vec in zip(todo_idx, new_vecs):
            cached_vecs[item_hashes[pos]] = vec
        if embed_cache_path is not None:
            try:
                embed_cache_path.parent.mkdir(parents=True, exist_ok=True)
                all_k = np.array(list(cached_vecs.keys()))
                all_v = np.vstack([cached_vecs[k] for k in all_k]).astype(np.float16)
                tmp = embed_cache_path.with_name(f".{embed_cache_path.name}.{time.time_ns()}.npz")
                np.savez_compressed(tmp, keys=all_k, vecs=all_v)
                tmp.replace(embed_cache_path)
            except Exception:
                pass

    mat = np.vstack([cached_vecs[h].astype(np.float32) for h in item_hashes])
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    mat = mat / np.clip(norms, 1e-9, None)
    return mat @ mat.T, msg


def scan_verbatim_8gram_overlaps(
    texts_by_id: Dict[str, str],
    min_overlap_pct: float = DEFAULT_VERBATIM_ALERT_PCT,
    n_gram: int = 8,
) -> Dict[Tuple[str, str], float]:
    """
    Quét trùng nguyên văn 8-gram trên 100% kho kịch bản bằng chỉ mục đảo $O(N \\cdot L)$ ($0 token).
    Trả về `{(id_a, id_b): pct}` cho các cặp có mức trùng >= `min_overlap_pct`.
    """
    if len(texts_by_id) < 2:
        return {}
    inv: Dict[str, List[str]] = defaultdict(list)
    gram_counts: Dict[str, int] = {}
    for mid, raw in texts_by_id.items():
        norm = re.sub(r"[\s、。，．,.!！?？…‥・「」『』（）()\[\]【】\-—―:：;；\"'“”]+", "", strip_accents(str(raw or "")).lower())
        if len(norm) < n_gram:
            continue
        step = 1 if len(norm) < 12000 else 2
        grams = {hashlib.blake2b(norm[i : i + n_gram].encode("utf-8"), digest_size=8).hexdigest() for i in range(0, len(norm) - n_gram + 1, step)}
        gram_counts[mid] = len(grams)
        for g in grams:
            inv[g].append(mid)

    common_counts: Counter = Counter()
    max_df = max(20, int(len(texts_by_id) * 0.25))
    for mids in inv.values():
        if len(mids) < 2 or len(mids) > max_df:
            continue
        mids_s = sorted(mids)
        for i, a in enumerate(mids_s):
            for b in mids_s[i + 1 :]:
                common_counts[(a, b)] += 1

    hits: Dict[Tuple[str, str], float] = {}
    for (a, b), cnt in common_counts.items():
        denom = max(1, min(gram_counts.get(a, 1), gram_counts.get(b, 1)))
        pct = round(100.0 * cnt / denom, 2)
        if pct >= min_overlap_pct:
            hits[(a, b)] = pct
    return hits


def select_candidate_pairs(
    *,
    query_items: Sequence[Dict[str, Any]],
    pool_items: Sequence[Dict[str, Any]],
    fps: Dict[str, Dict[str, Any]],
    existing_cache: Optional[Dict[str, Any]] = None,
    top_k: int = DEFAULT_TOP_K,
    prefilter_mode: str = "hybrid",
    force_rescore_all: bool = False,
    embed_cache_path: Optional[Path] = None,
    allow_embed_download: Optional[bool] = None,
    script_texts: Optional[Dict[str, str]] = None,
    verbatim_out: Optional[Dict[Tuple[str, str], float]] = None,
) -> Tuple[List[Tuple[str, str]], Dict[str, Any]]:
    """
    Chọn danh sách cặp `(id_a, id_b)` cần AI chấm thông qua Phễu Kép (Embedding + TF-IDF đa trục + 8-gram).
    Nếu `prefilter_mode == 'full'` hoặc quy mô nhỏ (`len(pool_items) <= top_k + 1`), trả về đầy đủ cặp chưa cache.
    """
    cache = existing_cache or {}
    mode_norm = str(prefilter_mode or "hybrid").strip().lower()
    if mode_norm not in ("hybrid", "tfidf", "full"):
        mode_norm = "hybrid"

    pool_by_id: Dict[str, Dict[str, Any]] = {}
    ordered_pool: List[Dict[str, Any]] = []
    for it in pool_items:
        mid = str(it.get("ma_id") or "")
        if mid and mid not in pool_by_id:
            pool_by_id[mid] = it
            ordered_pool.append(it)
    for it in query_items:
        mid = str(it.get("ma_id") or "")
        if mid and mid not in pool_by_id:
            pool_by_id[mid] = it
            ordered_pool.append(it)

    query_ids_set = {str(it.get("ma_id") or "") for it in query_items if it.get("ma_id")}
    id_to_idx = {str(it["ma_id"]): idx for idx, it in enumerate(ordered_pool)}

    # Đếm tổng không gian cặp hợp lệ (query x pool, loại trùng đối xứng)
    all_raw_pairs: Set[Tuple[str, str]] = set()
    for q_it in query_items:
        qm = str(q_it.get("ma_id") or "")
        if not qm:
            continue
        for p_it in ordered_pool:
            pm = str(p_it.get("ma_id") or "")
            if not pm or pm == qm:
                continue
            all_raw_pairs.add(tuple(sorted((qm, pm))))  # type: ignore

    raw_count = len(all_raw_pairs)
    effective_top_k = max(4, int(top_k or DEFAULT_TOP_K))

    # Quét 8-gram nếu có kịch bản hoàn chỉnh
    verbatim_hits: Dict[Tuple[str, str], float] = {}
    if script_texts:
        verbatim_hits = scan_verbatim_8gram_overlaps(script_texts, min_overlap_pct=DEFAULT_VERBATIM_ALERT_PCT)
        if verbatim_out is not None:
            verbatim_out.update(verbatim_hits)

    # Nhánh FULL hoặc kho siêu nhỏ (<= top_k + 1): không cần cắt lọc
    if mode_norm == "full" or len(ordered_pool) <= effective_top_k + 1:
        uncached = sorted(
            (a, b)
            for (a, b) in all_raw_pairs
            if force_rescore_all or pair_key(pool_by_id[a]["sha256"], pool_by_id[b]["sha256"]) not in cache
        )
        return uncached, {
            "method_used": "full" if mode_norm == "full" else f"{mode_norm}_small_pool_all",
            "pool_size": len(ordered_pool),
            "query_count": len(query_ids_set),
            "raw_possible_pairs": raw_count,
            "selected_pairs": raw_count,
            "uncached_pairs_to_call": len(uncached),
            "verbatim_hits": len(verbatim_hits),
            "savings_pct": 0.0,
            "embed_status": "full_or_small_pool",
        }

    struct_docs = [
        build_structured_texts(
            fps.get(str(it["ma_id"]), {}),
            title=str(it.get("title_ja") or it.get("title_es") or it.get("title") or ""),
        )
        for it in ordered_pool
    ]

    sim_emb = None
    embed_status = "tfidf_only"
    if mode_norm == "hybrid":
        sim_emb, embed_status = _compute_cached_embeddings(
            ordered_pool,
            [d["embed_text"] for d in struct_docs],
            embed_cache_path=embed_cache_path,
            allow_download=allow_embed_download,
        )

    sim_core = _compute_tfidf_cosine_matrix([d["core_text"] for d in struct_docs])
    sim_full = _compute_tfidf_cosine_matrix([d["full_text"] for d in struct_docs])

    def _row_val(mat: Any, i: int, j: int) -> float:
        if mat is None:
            return 0.0
        try:
            return float(mat[i][j])
        except Exception:
            return 0.0

    k_emb = max(4, math.ceil(effective_top_k * 0.50))
    k_core = max(4, math.ceil(effective_top_k * 0.45))
    k_full = max(3, math.ceil(effective_top_k * 0.25))

    selected_pairs: Set[Tuple[str, str]] = set()
    n_pool = len(ordered_pool)

    for qm in sorted(query_ids_set):
        qi = id_to_idx[qm]
        cands_indices = [j for j in range(n_pool) if j != qi]

        picks: Set[int] = set()
        rrf_scores: Dict[int, float] = defaultdict(float)

        def _register_channel(ranked: List[int], weight: float, limit: int) -> None:
            picks.update(ranked[:limit])
            for pos, cand_j in enumerate(ranked[: max(limit * 2, effective_top_k * 2)], 1):
                rrf_scores[cand_j] += weight / (10.0 + pos)

        if sim_emb is not None:
            emb_ranked = sorted(cands_indices, key=lambda j: _row_val(sim_emb, qi, j), reverse=True)
            _register_channel(emb_ranked, 1.35, k_emb)
        core_ranked = sorted(cands_indices, key=lambda j: _row_val(sim_core, qi, j), reverse=True)
        _register_channel(core_ranked, 1.15, k_core)
        full_ranked = sorted(cands_indices, key=lambda j: _row_val(sim_full, qi, j), reverse=True)
        _register_channel(full_ranked, 0.70, k_full)

        def _combined_score(j: int) -> Tuple[float, float]:
            return (rrf_scores.get(j, 0.0), _row_val(sim_emb, qi, j) + _row_val(sim_core, qi, j))

        ranked_union = sorted(picks, key=_combined_score, reverse=True)[:effective_top_k]
        for j in ranked_union:
            pm = str(ordered_pool[j]["ma_id"])
            selected_pairs.add(tuple(sorted((qm, pm))))  # type: ignore

    # Đưa thêm các cặp có 8-gram nguyên văn cao (bắt buộc AI kiểm tra)
    for a, b in verbatim_hits:
        if (a in query_ids_set or b in query_ids_set) and a in pool_by_id and b in pool_by_id:
            selected_pairs.add(tuple(sorted((a, b))))  # type: ignore

    uncached = sorted(
        (a, b)
        for (a, b) in selected_pairs
        if force_rescore_all or pair_key(pool_by_id[a]["sha256"], pool_by_id[b]["sha256"]) not in cache
    )
    used_method = "hybrid_onnx_tfidf" if sim_emb is not None else "tfidf_multi_axis"
    savings = round(100.0 * max(0, raw_count - len(selected_pairs)) / max(1, raw_count), 1)
    return uncached, {
        "method_used": used_method,
        "pool_size": len(ordered_pool),
        "query_count": len(query_ids_set),
        "raw_possible_pairs": raw_count,
        "selected_pairs": len(selected_pairs),
        "uncached_pairs_to_call": len(uncached),
        "verbatim_hits": len(verbatim_hits),
        "savings_pct": savings,
        "embed_status": embed_status,
    }


def compute_core_overlap_pct(
    scores: Optional[Dict[str, Any]],
    content_dims: Sequence[Tuple[str, str, int]],
    core_axes: Sequence[str] = CORE_AXES_DEFAULT,
) -> Optional[float]:
    """
    Tính riêng % trùng trên cụm trục cốt lõi (`D1 + D2 + D3`).
    Nếu thiếu điểm chi tiết (cache cũ) trả về None để giữ tương thích ngược.
    """
    if not isinstance(scores, dict) or not scores:
        return None
    axes_set = set(core_axes)
    total_w = 0.0
    got = 0.0
    for code, _, weight in content_dims:
        if code not in axes_set:
            continue
        val = scores.get(code)
        if isinstance(val, bool) or val not in (0, 1, 2):
            return None
        total_w += float(weight)
        got += float(weight) * float(val) / 2.0
    if total_w <= 0:
        return None
    return round(100.0 * got / total_w, 1)


def pair_is_duplicate(
    total_pct: float,
    core_pct: Optional[float],
    *,
    cluster_threshold: float,
    core_lock_pct: float = DEFAULT_CORE_LOCK_PCT,
) -> Tuple[bool, str]:
    """
    Kiểm tra một cặp có bị coi là TRÙNG hay không theo Khóa Lõi Kép:
    - Tổng 10 trục > cluster_threshold, HOẶC
    - Lõi cốt truyện (D1+D2+D3) >= core_lock_pct (mặc định 50%).
    """
    if float(total_pct) > float(cluster_threshold):
        return True, "total_threshold"
    if core_pct is not None and float(core_lock_pct) > 0 and float(core_pct) >= float(core_lock_pct):
        return True, "core_lock"
    return False, ""


def backtest_prefilter_recall(
    *,
    items: Sequence[Dict[str, Any]],
    fps: Dict[str, Dict[str, Any]],
    full_cache: Dict[str, Dict[str, Any]],
    min_positive_pct: float = 25.0,
    top_k: int = DEFAULT_TOP_K,
    prefilter_mode: str = "hybrid",
    embed_cache_path: Optional[Path] = None,
    allow_embed_download: Optional[bool] = False,
) -> Dict[str, Any]:
    """
    Kiểm chứng Backtest trên kho đã chấm full: đo xem Phễu Top-K bắt trúng bao nhiêu %
    các cặp có điểm trùng thật >= `min_positive_pct`.
    """
    by_id = {str(it["ma_id"]): it for it in items if it.get("ma_id")}
    selected, stats = select_candidate_pairs(
        query_items=items,
        pool_items=items,
        fps=fps,
        existing_cache={},
        top_k=top_k,
        prefilter_mode=prefilter_mode,
        force_rescore_all=True,
        embed_cache_path=embed_cache_path,
        allow_embed_download=allow_embed_download,
    )
    selected_set = {tuple(sorted(p)) for p in selected}
    positives: List[Tuple[str, str, float]] = []
    caught: List[Tuple[str, str, float]] = []
    missed: List[Tuple[str, str, float]] = []

    ids = sorted(by_id.keys())
    for i, ma in enumerate(ids):
        for mb in ids[i + 1 :]:
            rec = full_cache.get(pair_key(by_id[ma]["sha256"], by_id[mb]["sha256"]))
            if not rec:
                continue
            pct = float(rec.get("pct", 0.0))
            if pct >= float(min_positive_pct):
                positives.append((ma, mb, pct))
                if (ma, mb) in selected_set:
                    caught.append((ma, mb, pct))
                else:
                    missed.append((ma, mb, pct))

    recall_pct = round(100.0 * len(caught) / len(positives), 2) if positives else 100.0
    return {
        "positives_count": len(positives),
        "caught_count": len(caught),
        "missed_count": len(missed),
        "recall_pct": recall_pct,
        "missed_examples": [{"a": a, "b": b, "pct": p} for a, b, p in missed[:10]],
        "prefilter_stats": stats,
    }


def parse_429_reset_seconds(err_text: str) -> Optional[float]:
    """
    Trích xuất thời gian reset từ thông báo lỗi 429/503 của 9router
    (VD: 'reset after 1m 59s', 'reset after 29m', 'reset after 2s', 'Retry in 12s').
    """
    s = str(err_text or "")
    m_full = re.search(
        r"(?:reset\s+after|retry\s+(?:after|in))\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+(?:\.\d+)?)\s*s)?",
        s,
        flags=re.IGNORECASE,
    )
    if not m_full:
        return None
    h_s, m_s, sec_s = m_full.groups()
    if h_s is None and m_s is None and sec_s is None:
        return None
    total = (int(h_s or 0) * 3600) + (int(m_s or 0) * 60) + float(sec_s or 0.0)
    return total if total > 0 else None


def resolve_retry_wait_or_fatal(err_msg: str, model: str, attempt: int) -> Tuple[bool, int, str]:
    """
    Quyết định khi gặp lỗi 429/503 từ 9router:
    - Nếu reset > 120s (hết quota dài hạn/rolling window): báo dừng nhanh kèm hướng dẫn rõ.
    - Nếu reset <= 65s: chờ đúng thời gian reset + 2s.
    - Trả về (is_fatal, wait_seconds, friendly_message).
    """
    msg = str(err_msg or "")
    reset_s = parse_429_reset_seconds(msg)
    if reset_s is not None and reset_s > 120:
        mins = max(2, int(round(reset_s / 60.0)))
        return (
            True,
            0,
            f"Model '{model}' đang tạm hết hạn mức (cần chờ ~{mins} phút). "
            f"Các bài đã chạy xong đều đã lưu cache — bạn có thể đổi Model khác (VD: oc/deepseek-v4.1-flash-free) "
            f"hoặc chuyển sang 5 Nick ChatGPT Web ở Tab 2 để chạy nối tiếp ngay. Chi tiết: {msg[:200]}",
        )
    if reset_s is not None and reset_s <= 65:
        return False, max(2, int(math.ceil(reset_s)) + 2), ""
    return False, min(15, 2 * max(1, int(attempt))), ""


def clamp_nine_router_extensions(target: Dict[str, Any], src: Dict[str, Any]) -> None:
    """Áp dụng an toàn các tùy chọn mở rộng của Check Trùng (provider_mode, prefilter_mode, top_k, batch_size, core_lock_pct)."""
    if src.get("provider_mode") in ("9router", "chatgpt_web"):
        target["provider_mode"] = src["provider_mode"]
    if src.get("prefilter_mode") in ("hybrid", "tfidf", "full"):
        target["prefilter_mode"] = src["prefilter_mode"]
    for key, lo, hi in (("top_k", 4, 40), ("batch_size", 2, 16)):
        if src.get(key) is not None:
            try:
                target[key] = max(lo, min(hi, int(src[key])))
            except (TypeError, ValueError):
                pass
    if src.get("core_lock_pct") is not None:
        try:
            target["core_lock_pct"] = max(20.0, min(95.0, float(src["core_lock_pct"])))
        except (TypeError, ValueError):
            pass
    for bkey in ("auto_rotate", "auto_fallback_web"):
        if src.get(bkey) is not None:
            v = src[bkey]
            target[bkey] = bool(v) if not isinstance(v, str) else v.strip().lower() in ("1", "true", "yes", "on")


def format_fingerprint_block(fp: Dict[str, Any], content_dims: Sequence[Tuple[str, str, int]]) -> str:
    """Định dạng dấu vân tay thành khối văn bản gọn (kèm XƯƠNG_SỐNG nếu có) để AI so cặp."""
    if not isinstance(fp, dict):
        return ""
    lines: List[str] = []
    spine = extract_core_spine(fp)
    if spine:
        lines.append(f"  XƯƠNG_SỐNG: {spine}")
    for code, _, _ in content_dims:
        val = str(fp.get(code) or "").strip()
        if val:
            lines.append(f"  {code}: {val}")
    return "\n".join(lines)


def build_pair_cache_record(
    pct: float,
    *,
    provider: str,
    model_id: str,
    detail: Optional[Dict[str, Any]] = None,
    lan_1: Optional[float] = None,
    lan_2: Optional[float] = None,
) -> Dict[str, Any]:
    """Tạo bản ghi cache cặp chuẩn hóa (giữ tương thích ngược schema cũ + bổ sung core_pct/dims)."""
    rec: Dict[str, Any] = {
        "pct": float(pct),
        "lan_1": float(lan_1 if lan_1 is not None else pct),
        "lan_2": float(lan_2) if lan_2 is not None else None,
        "provider": provider,
        "model": model_id,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if isinstance(detail, dict):
        if detail.get("core_pct") is not None:
            rec["core_pct"] = float(detail["core_pct"])
        if isinstance(detail.get("dims"), dict):
            rec["dims"] = detail["dims"]
    return rec


def load_cached_pair_metrics(
    rec: Optional[Dict[str, Any]],
    content_dims: Sequence[Tuple[str, str, int]],
) -> Tuple[float, Optional[float]]:
    """Đọc (pct, core_pct) từ bản ghi cache mới hoặc cũ một cách an toàn."""
    if not isinstance(rec, dict):
        return 0.0, None
    pct = float(rec.get("pct", 0.0) or 0.0)
    core_pct = rec.get("core_pct")
    if core_pct is not None:
        try:
            return pct, float(core_pct)
        except (TypeError, ValueError):
            core_pct = None
    if isinstance(rec.get("dims"), dict):
        return pct, compute_core_overlap_pct(rec["dims"], content_dims)
    return pct, None


def resolve_funnel_runtime(
    nr_mod: Any,
    root_dir: Path,
    *,
    mode: Optional[str] = None,
    top_k: Optional[int] = None,
    batch_size: Optional[int] = None,
    core_lock_pct: Optional[float] = None,
    provider_mode: Optional[str] = None,
) -> Tuple[bool, str, int, int, float, Dict[str, Any]]:
    """Chuẩn hóa thông số vận hành Phễu Chống Trùng từ request + config.json."""
    cfg = nr_mod.load_nine_router_config(root_dir)
    eff_prov = str(provider_mode or cfg.get("provider_mode") or "9router").strip().lower()
    if eff_prov not in ("9router", "chatgpt_web"):
        eff_prov = "9router"
    use_nine_router = eff_prov != "chatgpt_web"
    eff_mode = str(mode or cfg.get("prefilter_mode") or "hybrid").strip().lower()
    if eff_mode not in ("hybrid", "tfidf", "full"):
        eff_mode = "hybrid"
    eff_top_k = max(4, min(40, int(top_k if top_k is not None else cfg.get("top_k", DEFAULT_TOP_K))))
    eff_batch = max(2, min(16, int(batch_size if batch_size is not None else cfg.get("batch_size", DEFAULT_BATCH_SIZE))))
    eff_core = max(20.0, min(95.0, float(core_lock_pct if core_lock_pct is not None else cfg.get("core_lock_pct", DEFAULT_CORE_LOCK_PCT))))
    return use_nine_router, eff_mode, eff_top_k, eff_batch, eff_core, cfg


def _format_dims_spec_vi(dims: Sequence[Tuple[str, str, int]]) -> str:
    return "\n".join(f"- {code} ({desc}, {weight}%)" for code, desc, weight in dims)


def parse_d1_d10_fingerprint_json(
    raw_reply: str,
    dims: Sequence[Tuple[str, str, int]],
    *,
    min_dim_len: int = 4,
) -> Dict[str, str]:
    """Trích xuất & chuẩn hóa JSON dấu vân tay 10 trục D1..D10 + XƯƠNG_SỐNG từ phản hồi ChatGPT/Gemini Web."""
    txt = str(raw_reply or "").strip()
    txt = re.sub(r"```(?:json)?", "", txt, flags=re.IGNORECASE).replace("```", "").strip()
    txt = re.sub(r"\s*END-OF-REPLY\s*$", "", txt, flags=re.IGNORECASE).strip()

    obj: Optional[Dict[str, Any]] = None
    try:
        cand = json.loads(txt)
        if isinstance(cand, dict):
            obj = cand
    except Exception:
        pass
    if obj is None:
        dec = json.JSONDecoder()
        dim_codes = {c for c, _, _ in dims}
        for idx, ch in enumerate(txt):
            if ch != "{":
                continue
            try:
                cand, _ = dec.raw_decode(txt[idx:])
                if isinstance(cand, dict) and any(k in cand for k in dim_codes):
                    obj = cand
                    break
            except Exception:
                continue
    if not isinstance(obj, dict):
        raise ValueError("Không tìm thấy khối JSON D1..D10 hợp lệ trong phản hồi.")

    def _flat(val: Any) -> str:
        if isinstance(val, list):
            return " → ".join(str(x).strip() for x in val if str(x).strip())
        if isinstance(val, dict):
            return " | ".join(f"{k}: {v}" for k, v in val.items() if str(v).strip())
        return str(val or "").strip()

    res: Dict[str, str] = {}
    filled = 0
    for code, _, _ in dims:
        v = _flat(obj.get(code) or obj.get(code.lower()) or "")
        res[code] = v
        if len(v) >= min_dim_len:
            filled += 1
    if filled < max(6, len(dims) - 2):
        raise ValueError(f"JSON D1..D10 thiếu quá nhiều trục ({filled}/{len(dims)}).")

    spine = _flat(
        obj.get("XƯƠNG_SỐNG") or obj.get("XUONG_SONG") or obj.get("core_spine") or ""
    )
    res["XƯƠNG_SỐNG"] = spine or extract_core_spine(res)
    return res


def build_in_chat_d1_d10_followup_prompt(
    *,
    target_kind: str,
    channel: str,
    dims: Sequence[Tuple[str, str, int]],
    title: str = "",
    inline_excerpt: str = "",
) -> str:
    """Dựng prompt rút D1..D10 + XƯƠNG_SỐNG nối tiếp ngay trong đoạn chat vừa viết Dàn Ý / Kịch bản."""
    is_outline = str(target_kind).lower() == "outline"
    is_mx = str(channel).lower() == "padre_mx"
    subject = "DÀN Ý" if is_outline else "KỊCH BẢN HOÀN CHỈNH"
    channel_note = (
        "kênh drama phụ thân Mexico (es-MX)"
        if is_mx
        else "kênh drama gia đình Nhật Bản (ja-JP)"
    )
    dims_spec = _format_dims_spec_vi(dims)
    keys = ", ".join(f'"{c}": "..."' for c, _, _ in dims)
    title_line = f"\nTiêu đề tham khảo: {title.strip()}" if str(title or "").strip() else ""

    if inline_excerpt.strip():
        ctx_intro = f"Đọc nội dung {subject} ({channel_note}) dưới đây:{title_line}"
        ctx_tail = f"\n\n========== NỘI DUNG {subject}\n{inline_excerpt.strip()}"
    else:
        ctx_intro = (
            f"Dựa trên TOÀN BỘ {subject} ({channel_note}) bạn vừa viết xong ở ngay phía trên "
            f"trong cuộc trò chuyện này:{title_line}"
        )
        ctx_tail = ""

    return (
        f"{ctx_intro}\n"
        f"Hãy trích xuất DẤU VÂN TAY NỘI DUNG để check trùng bằng TIẾNG VIỆT theo đúng 10 tiêu chí D1–D10 "
        f"và mục `XƯƠNG_SỐNG` (~100–120 chữ).\n"
        f"YÊU CẦU:\n"
        f"- Không đánh giá hay/dở, không dùng tên riêng (gọi nhân vật theo vai trò), không viết chung chung sáo rỗng.\n"
        f"- Nêu cụ thể âm mưu, hành động thật, nghề nghiệp/tài sản/vật chứng, cơ chế lật kèo và kết cục thực tế.\n"
        f"- Riêng `D3` ghi 8–12 bước nhân quả ngắn nối tiếp bằng mũi tên `→` từ mở đầu đến kết cục.\n"
        f"{dims_spec}\n"
        f"- XƯƠNG_SỐNG: Hoàn cảnh thật → âm mưu/xung đột → bước ngoặt → chứng cứ lật kèo → kết cục.\n\n"
        f"CHỈ trả về đúng 1 khối JSON hợp lệ (không giải thích thêm bên ngoài JSON):\n"
        f"{{\"XƯƠNG_SỐNG\": \"...\", {keys}}}{ctx_tail}"
    )


def build_balanced_script_excerpt(
    parts: Sequence[str] = (),
    full_text: str = "",
    max_chars: int = 32000,
) -> str:
    """Cắt trích đoạn cân đối Đầu / Giữa / Cuối kịch bản khi đoạn chat hiện tại không giữ đủ toàn văn."""
    clean_parts = [str(p or "").strip() for p in parts if str(p or "").strip()]
    if clean_parts:
        joined = "\n\n".join(clean_parts)
        if len(joined) <= max_chars:
            return joined
        each = max(3000, (max_chars - 200) // len(clean_parts))
        snippets = [
            f"[PHẦN {i + 1}]\n" + (p if len(p) <= each else f"{p[: int(each * 0.65)]}\n...\n{p[-int(each * 0.35):]}")
            for i, p in enumerate(clean_parts)
        ]
        return "\n\n".join(snippets)
    raw = str(full_text or "").strip()
    if len(raw) <= max_chars:
        return raw
    head = int(max_chars * 0.40)
    mid_len = int(max_chars * 0.25)
    tail = max_chars - head - mid_len - 120
    mid_start = max(head, (len(raw) - mid_len) // 2)
    return (
        f"{raw[:head]}\n\n[... PHẦN GIỮA ...]\n\n"
        f"{raw[mid_start : mid_start + mid_len]}\n\n[... PHẦN CUỐI ...]\n\n{raw[-tail:]}"
    )


def _compute_source_sha256(source_file: Path, encoding: str = "utf-8") -> str:
    txt = Path(source_file).read_text(encoding=encoding, errors="ignore")
    return hashlib.sha256(txt.encode("utf-8")).hexdigest()


def _atomic_write_fingerprint(fp_path: Path, payload: Dict[str, Any]) -> None:
    fp_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp_path.with_name(f".{fp_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, fp_path)


def sync_fingerprint_sha256(
    proj_dir: Path,
    out_filename: str,
    source_file: Path,
    *,
    read_encoding: str = "utf-8",
) -> bool:
    """Đồng bộ lại mã sha256 trong file vân tay khi script_clean chỉ vừa dọn dòng metadata rò rỉ."""
    fp_path = Path(proj_dir) / out_filename
    src = Path(source_file)
    if not fp_path.exists() or not src.exists():
        return False
    try:
        obj = json.loads(fp_path.read_text(encoding="utf-8-sig"))
        if not isinstance(obj, dict) or not isinstance(obj.get("noi_dung"), dict):
            return False
        new_sha = _compute_source_sha256(src, encoding=read_encoding)
        if obj.get("sha256") != new_sha:
            obj["sha256"] = new_sha
            _atomic_write_fingerprint(fp_path, obj)
        return True
    except Exception:
        return False


def extract_and_persist_in_chat_fingerprint(
    *,
    proj_dir: Path,
    ma_id: str,
    source_file: Path,
    out_filename: str,
    target_kind: str,
    channel: str,
    dims: Sequence[Tuple[str, str, int]],
    ask_in_chat_fn: Callable[[str, str], str],
    title: str = "",
    inline_excerpt: str = "",
    provider_label: str = "chatgpt_web",
    model_label: str = "chatgpt_web_in_chat",
    read_encoding: str = "utf-8",
    force: bool = False,
    log_warn_fn: Optional[Callable[[str], None]] = None,
) -> Optional[Dict[str, str]]:
    """
    Hỏi nối tiếp ngay trên tab ChatGPT/Gemini Web đang mở để rút sẵn D1..D10 + XƯƠNG_SỐNG,
    lưu khớp SHA256 vào `dau_van_tay_dan_y.json` / `dau_van_tay_noi_dung.json`.
    An toàn non-blocking: nếu thất bại chỉ cảnh báo, tuyệt đối không làm hỏng Dàn Ý/Kịch bản.
    """
    src = Path(source_file)
    fp_path = Path(proj_dir) / out_filename
    if not src.exists():
        return None
    try:
        sha = _compute_source_sha256(src, encoding=read_encoding)
    except Exception:
        return None

    if not force and fp_path.exists():
        try:
            old = json.loads(fp_path.read_text(encoding="utf-8-sig"))
            if old.get("sha256") == sha and isinstance(old.get("noi_dung"), dict) and len(old["noi_dung"]) >= len(dims):
                return {str(k): str(v) for k, v in old["noi_dung"].items()}
        except Exception:
            pass

    prompt = build_in_chat_d1_d10_followup_prompt(
        target_kind=target_kind,
        channel=channel,
        dims=dims,
        title=title,
        inline_excerpt=inline_excerpt,
    )
    step_lbl = f"{'D1_D10_DY' if target_kind == 'outline' else 'D1_D10_KB'}_{ma_id}"
    last_err: Optional[Exception] = None
    for attempt in range(2):
        try:
            cur_prompt = (
                prompt
                if attempt == 0
                else (
                    "Phản hồi vừa rồi chưa đúng định dạng JSON 10 trục D1..D10 + XƯƠNG_SỐNG bằng tiếng Việt. "
                    "Hãy CHỈ trả về đúng 1 khối JSON hợp lệ {\"XƯƠNG_SỐNG\": \"...\", \"D1\": \"...\", ..., \"D10\": \"...\"}."
                )
            )
            raw = ask_in_chat_fn(cur_prompt, f"{step_lbl}_{attempt + 1}")
            parsed = parse_d1_d10_fingerprint_json(raw, dims)
            payload = {
                "ma_id": ma_id,
                "sha256": sha,
                "provider": provider_label,
                "model": model_label,
                "source": "in_chat_web_followup",
                "target_kind": target_kind,
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "noi_dung": parsed,
            }
            _atomic_write_fingerprint(fp_path, payload)
            return parsed
        except Exception as exc:
            last_err = exc
    if log_warn_fn and last_err is not None:
        try:
            log_warn_fn(f"[{ma_id}] Rút sẵn D1-D10 trên Web chưa thành công (Check Trùng sẽ tự rút bù sau): {last_err}")
        except Exception:
            pass
    return None
