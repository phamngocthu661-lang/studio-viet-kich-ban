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
import shutil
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
DEFAULT_MAX_CLUSTER_SIZE = 50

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
    """Áp dụng an toàn các tùy chọn mở rộng của Check Trùng (provider_mode, prefilter_mode, top_k, batch_size, core_lock_pct, max_cluster_size)."""
    if src.get("provider_mode") in ("9router", "chatgpt_web"):
        target["provider_mode"] = src["provider_mode"]
    if src.get("prefilter_mode") in ("hybrid", "tfidf", "full"):
        target["prefilter_mode"] = src["prefilter_mode"]
    for key, lo, hi in (("top_k", 4, 40), ("batch_size", 2, 16), ("max_cluster_size", 0, 5000)):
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


def resolve_max_cluster_size(
    max_cluster_size: Optional[int] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    default: int = DEFAULT_MAX_CLUSTER_SIZE,
) -> int:
    """Chuẩn hóa giới hạn bài tối đa trong 1 folder cụm (0 = không giới hạn, mặc định 50)."""
    raw = max_cluster_size
    if raw is None and isinstance(cfg, dict):
        raw = cfg.get("max_cluster_size")
    if raw is None:
        return max(0, min(5000, int(default)))
    try:
        return max(0, min(5000, int(raw)))
    except (TypeError, ValueError):
        return max(0, min(5000, int(default)))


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


def cluster_tight_groups(
    node_ids: Sequence[str],
    pair_scores: Dict[Tuple[str, str], float],
    core_scores: Optional[Dict[Tuple[str, str], Optional[float]]] = None,
    *,
    cluster_threshold: float = 30.0,
    core_lock_pct: float = DEFAULT_CORE_LOCK_PCT,
    anchor_priority_ids: Optional[Iterable[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Gom cụm chặt theo Tâm cụm (Greedy Anchor Star + Kiểm tra chống mâu thuẫn),
    chặn hiệu ứng bắc cầu dây chuyền (BFS domino) gom hàng chục/trăm bài khác chủ đề vào 1 folder.

    - Mỗi cụm luôn quay quanh 1 Tâm (`anchor`) thực sự trùng trực tiếp > ngưỡng (hoặc dính Khóa Lõi D1..D3)
      với các thành viên trong cụm, không kéo dài dây chuyền vô tận.
    - Trả về `(clusters_meta, singles)`:
      * `clusters_meta`: danh sách dict `{"anchor", "members", "max_pct", "max_core_pct", "pair_edges"}`
      * `singles`: các mã không trùng > ngưỡng (hoặc Lõi) với bất kỳ mã nào khác.
    """
    ids = sorted({str(m) for m in node_ids if str(m).strip()})
    prio_set = {str(x) for x in (anchor_priority_ids or ()) if str(x).strip()}
    c_map = core_scores or {}

    def _get_scores(u: str, v: str) -> Tuple[Optional[float], Optional[float]]:
        pct = pair_scores.get((u, v))
        if pct is None:
            pct = pair_scores.get((v, u))
        cpct = c_map.get((u, v))
        if cpct is None:
            cpct = c_map.get((v, u))
        return pct, cpct

    # Đồ thị cạnh trùng hợp lệ: dup_adj[u][v] = (pct, core_pct, dup_reason)
    dup_adj: Dict[str, Dict[str, Tuple[float, Optional[float], str]]] = {m: {} for m in ids}
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            pct, cpct = _get_scores(a, b)
            if pct is None:
                continue
            is_dup, reason = pair_is_duplicate(
                float(pct), cpct, cluster_threshold=float(cluster_threshold), core_lock_pct=float(core_lock_pct)
            )
            if is_dup:
                dup_adj[a][b] = (float(pct), cpct, reason)
                dup_adj[b][a] = (float(pct), cpct, reason)

    unassigned: Set[str] = {m for m in ids if dup_adj[m]}
    singles: List[str] = [m for m in ids if not dup_adj[m]]
    raw_clusters: List[Tuple[str, List[str]]] = []

    contradict_floor = max(12.0, float(cluster_threshold) * 0.45)

    def _conflicts_with_group(cand: str, members: Sequence[str]) -> bool:
        for ex in members:
            pct_em, cpct_em = _get_scores(cand, ex)
            if pct_em is not None:
                if float(pct_em) < contradict_floor and (cpct_em is None or float(cpct_em) < float(core_lock_pct) * 0.65):
                    return True
        return False

    while unassigned:
        # Chỉ xét các node còn tối thiểu 1 hàng xóm cũng đang unassigned
        active_cands = [
            u for u in unassigned if any(v in unassigned for v in dup_adj[u])
        ]
        if not active_cands:
            break

        def _anchor_rank(u: str) -> Tuple[int, int, float, str]:
            un_deg = sum(1 for v in dup_adj[u] if v in unassigned)
            un_sum = sum(dup_adj[u][v][0] for v in dup_adj[u] if v in unassigned)
            return (1 if u in prio_set else 0, un_deg, round(un_sum, 3), u)

        anchor = max(active_cands, key=lambda u: (_anchor_rank(u)[:3], -ord(u[0]) if u else 0, u))
        # Chọn hàng xóm trực tiếp của anchor đang unassigned theo điểm trùng giảm dần
        nbrs = sorted(
            (v for v in dup_adj[anchor] if v in unassigned),
            key=lambda v: (
                dup_adj[anchor][v][0],
                float(dup_adj[anchor][v][1] or 0.0),
                v,
            ),
            reverse=True,
        )
        group = [anchor]
        for v in nbrs:
            if not _conflicts_with_group(v, group):
                group.append(v)
        if len(group) == 1 and nbrs:
            # Ít nhất ghép bạn trùng mạnh nhất với anchor (vì 2 bài này trực tiếp trùng > ngưỡng)
            group.append(nbrs[0])

        if len(group) >= 2:
            for m in group:
                unassigned.discard(m)
            raw_clusters.append((anchor, group))
        else:
            break

    # Xử lý các node bị sót lại (tức toàn bộ hàng xóm của node đó đều đã vào cụm khác):
    # Gắn vào cụm chứa hàng xóm trực tiếp trùng cao nhất để không bao giờ đánh nhầm bài trùng thành "độc lập sạch".
    if unassigned:
        member_to_cidx: Dict[str, int] = {}
        for cidx, (_anc, grp) in enumerate(raw_clusters):
            for m in grp:
                member_to_cidx[m] = cidx

        leftovers = sorted(
            unassigned,
            key=lambda u: max((v[0] for v in dup_adj[u].values()), default=0.0),
            reverse=True,
        )
        for u in leftovers:
            best_cidx = -1
            best_score = -1.0
            for nb, (pct_v, cpct_v, _) in dup_adj[u].items():
                if nb in member_to_cidx:
                    eff_sc = pct_v + (0.25 * float(cpct_v) if cpct_v is not None else 0.0)
                    if eff_sc > best_score:
                        best_score = eff_sc
                        best_cidx = member_to_cidx[nb]
            if best_cidx >= 0:
                raw_clusters[best_cidx][1].append(u)
                member_to_cidx[u] = best_cidx
                unassigned.discard(u)

        # Trường hợp còn cặp đôi sót nối với nhau
        rem_nodes = sorted(unassigned)
        still_used: Set[str] = set()
        for a in rem_nodes:
            if a in still_used:
                continue
            mates = [b for b in sorted(dup_adj[a]) if b in unassigned and b not in still_used and b != a]
            if mates:
                grp = [a, *mates]
                for x in grp:
                    still_used.add(x)
                raw_clusters.append((a, grp))
        for x in rem_nodes:
            if x not in still_used:
                singles.append(x)

    clusters_meta: List[Dict[str, Any]] = []
    for anchor, raw_mems in raw_clusters:
        mems = sorted(set(raw_mems))
        edges: List[Tuple[str, str, float, Optional[float]]] = []
        max_pct = 0.0
        max_core = 0.0
        for i, a in enumerate(mems):
            for b in mems[i + 1 :]:
                pct, cpct = _get_scores(a, b)
                if pct is not None:
                    fpct = float(pct)
                    fcpct = float(cpct) if cpct is not None else None
                    edges.append((a, b, fpct, fcpct))
                    if fpct > max_pct:
                        max_pct = fpct
                    if fcpct is not None and fcpct > max_core:
                        max_core = fcpct
        clusters_meta.append(
            {
                "anchor": anchor,
                "members": mems,
                "max_pct": round(max_pct, 1),
                "max_core_pct": round(max_core, 1),
                "pair_edges": sorted(edges, key=lambda e: -e[2]),
            }
        )

    clusters_meta.sort(key=lambda c: (-len(c["members"]), -c["max_pct"], c["anchor"]))
    return clusters_meta, sorted(singles)


def safe_purge_outline_project_dir(src_dir: Path, *, projects_dir: Path) -> bool:
    """
    Chỉ xóa vĩnh viễn thư mục gốc của Dàn Ý trùng dư trong `projects_kho` khi chắc chắn:
    - Nằm trực tiếp bên trong `projects_dir` và không phải symlink.
    - Chưa phải kịch bản đã viết (`script_clean.txt` / `*_KICH_BAN.txt` / `.mp4`) và chưa được duyệt viết KB.
    """
    try:
        src = Path(src_dir)
        root = Path(projects_dir)
        if not src.exists() or not src.is_dir() or src.is_symlink():
            return False
        if src.resolve().parent != root.resolve():
            return False
        sc_clean = src / "script_clean.txt"
        if sc_clean.exists() and sc_clean.stat().st_size > 50:
            return False
        for kb_p in list(src.glob("*_KICH_BAN.txt")) + (list((src / "renders").glob("*_KICH_BAN.txt")) if (src / "renders").is_dir() else []):
            if kb_p.is_file() and kb_p.stat().st_size > 50:
                return False
        renders_d = src / "renders"
        if renders_d.is_dir():
            for mp4_p in renders_d.glob("*.mp4"):
                if mp4_p.is_file() and mp4_p.stat().st_size > 50_000:
                    return False
        for pat_p in src.glob("*.mp4"):
            if pat_p.is_file() and pat_p.stat().st_size > 50_000:
                return False
        info_p = src / "idea_info.json"
        if info_p.exists():
            try:
                info_obj = json.loads(info_p.read_text(encoding="utf-8-sig"))
                if isinstance(info_obj, dict) and (info_obj.get("has_script") is True or info_obj.get("approved_for_script") is True):
                    return False
            except Exception:
                pass
        shutil.rmtree(src, ignore_errors=True)
        return not src.exists()
    except Exception:
        return False


def cap_script_cluster_members(
    members: Sequence[str],
    *,
    best_mid: str,
    matches_of: Dict[str, List[Tuple[str, float]]],
    max_cluster_size: Optional[int] = DEFAULT_MAX_CLUSTER_SIZE,
) -> Tuple[List[str], List[str]]:
    """
    Giới hạn số bài tối đa được giữ lại trong 1 folder cụm kịch bản `03_CUM_TRUNG_TREN_*/CUM_xxx/`.
    Luôn giữ `best_mid` + các bài ít trùng nhất cho đủ `max_cluster_size`; phần dư (51+) bỏ khỏi folder cụm (vẫn giữ gốc kho).
    """
    eff_limit = resolve_max_cluster_size(max_cluster_size, default=DEFAULT_MAX_CLUSTER_SIZE)
    clean_mems = sorted({str(m) for m in members if str(m).strip()})
    if eff_limit <= 0 or len(clean_mems) <= eff_limit:
        return clean_mems, []

    def _avg_score(m: str) -> float:
        scores = [float(s) for _, s in (matches_of.get(m) or [])]
        return sum(scores) / len(scores) if scores else 0.0

    others = [m for m in clean_mems if m != best_mid]
    others.sort(key=lambda m: (round(_avg_score(m), 3), m))
    kept = ([best_mid] if best_mid in clean_mems else []) + others
    kept_slice = sorted(kept[:eff_limit])
    trimmed = [m for m in kept[eff_limit:]]
    return kept_slice, trimmed


def plan_outline_clusters(
    *,
    new_outlines: Sequence[Dict[str, Any]],
    existing_scripts: Sequence[Dict[str, Any]],
    cache: Dict[str, Dict[str, Any]],
    content_dims: Sequence[Tuple[str, str, int]],
    low_threshold: float = 20.0,
    cluster_threshold: float = 30.0,
    core_lock_pct: float = DEFAULT_CORE_LOCK_PCT,
    hard_triple_hits: Optional[Dict[str, str]] = None,
    max_cluster_size: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Lập kế hoạch phân cụm Dàn Ý mới + Kịch Bản kho cũ bằng thuật toán gom cụm chặt (không bắc cầu):
    - Nếu Kịch Bản cũ trùng > ngưỡng với Dàn Ý mới: Kịch bản cũ làm Tâm cụm, gom toàn bộ Dàn Ý trùng nó vào chung 1 folder CUM_.
    - Nếu một nhóm Dàn Ý mới trùng nhau > ngưỡng (chưa đụng KB cũ): giữ 1 đại diện ĐẠT vào 01_DAN_Y_DAT,
      ĐỒNG THỜI gom trọn bộ cả cụm (gồm đại diện + các bản trùng) vào folder CUM_ riêng để đối chiếu trực tiếp.
    - Các nhóm trùng khác nhau tách thành các folder CUM_001, CUM_002... hoàn toàn riêng biệt.
    """
    all_items = list(existing_scripts) + list(new_outlines)
    by_id = {str(it["ma_id"]): it for it in all_items}
    new_ids = sorted(str(it["ma_id"]) for it in new_outlines)
    ref_set = {str(it["ma_id"]) for it in existing_scripts}
    ht_hits = hard_triple_hits or {}

    def _pk(sha_a: str, sha_b: str) -> str:
        a, b = sorted((str(sha_a), str(sha_b)))
        return f"{a}|{b}"

    pair_scores: Dict[Tuple[str, str], float] = {}
    core_scores: Dict[Tuple[str, str], Optional[float]] = {}
    all_pairs_map: Dict[str, float] = {}
    max_pct_of: Dict[str, float] = {m: 0.0 for m in new_ids}
    max_core_of: Dict[str, float] = {m: 0.0 for m in new_ids}
    best_match_of: Dict[str, str] = {m: "" for m in new_ids}
    core_lock_pairs: List[Dict[str, Any]] = []

    # 1) Nạp toàn bộ cạnh giữa new<->new và new<->existing_script
    for i, a in enumerate(new_outlines):
        ma = str(a["ma_id"])
        for b in new_outlines[i + 1 :]:
            mb = str(b["ma_id"])
            rec = cache.get(_pk(a["sha256"], b["sha256"]))
            if rec is None:
                continue
            pct, cpct = load_cached_pair_metrics(rec, content_dims)
            k_ab = tuple(sorted((ma, mb)))
            pair_scores[k_ab] = float(pct)
            core_scores[k_ab] = cpct
            all_pairs_map[f"{k_ab[0]}|{k_ab[1]}"] = float(pct)
            is_dup, reason = pair_is_duplicate(pct, cpct, cluster_threshold=cluster_threshold, core_lock_pct=core_lock_pct)
            if cpct is not None:
                max_core_of[ma] = max(max_core_of[ma], float(cpct))
                max_core_of[mb] = max(max_core_of[mb], float(cpct))
            if pct > max_pct_of[ma] or (is_dup and reason == "core_lock" and not best_match_of[ma]):
                max_pct_of[ma] = max(max_pct_of[ma], float(pct))
                best_match_of[ma] = mb
            if pct > max_pct_of[mb] or (is_dup and reason == "core_lock" and not best_match_of[mb]):
                max_pct_of[mb] = max(max_pct_of[mb], float(pct))
                best_match_of[mb] = ma
            if is_dup and reason == "core_lock":
                core_lock_pairs.append({"cap": list(k_ab), "pct": pct, "core_pct": cpct})

        for ref in existing_scripts:
            rid = str(ref["ma_id"])
            rec = cache.get(_pk(a["sha256"], ref["sha256"]))
            if rec is None:
                continue
            pct, cpct = load_cached_pair_metrics(rec, content_dims)
            k_ar = tuple(sorted((ma, rid)))
            pair_scores[k_ar] = float(pct)
            core_scores[k_ar] = cpct
            all_pairs_map[f"{k_ar[0]}|{k_ar[1]}"] = float(pct)
            is_dup, reason = pair_is_duplicate(pct, cpct, cluster_threshold=cluster_threshold, core_lock_pct=core_lock_pct)
            if cpct is not None:
                max_core_of[ma] = max(max_core_of[ma], float(cpct))
            if pct > max_pct_of[ma] or (is_dup and reason == "core_lock" and not best_match_of[ma]):
                max_pct_of[ma] = max(max_pct_of[ma], float(pct))
                best_match_of[ma] = rid
            if is_dup and reason == "core_lock":
                core_lock_pairs.append({"cap": list(k_ar), "pct": pct, "core_pct": cpct})

    # 2) Gom cụm chặt trên toàn bộ bài (ưu tiên Kịch bản cũ hoặc Dàn ý đã duyệt làm Tâm)
    priority_anchors = set(ref_set) | {
        m for m in new_ids if bool(by_id[m].get("approved_for_script"))
    }
    clusters_meta, singles_all = cluster_tight_groups(
        list(by_id.keys()),
        pair_scores,
        core_scores,
        cluster_threshold=cluster_threshold,
        core_lock_pct=core_lock_pct,
        anchor_priority_ids=priority_anchors,
    )

    eff_limit = resolve_max_cluster_size(max_cluster_size, default=DEFAULT_MAX_CLUSTER_SIZE)
    outline_pass: Dict[str, bool] = {}
    outline_reason: Dict[str, str] = {}
    cluster_of_new: Dict[str, str] = {}
    planned_clusters: List[Dict[str, Any]] = []
    all_overflow_deleted_ids: List[str] = []

    for idx, cl in enumerate(clusters_meta, 1):
        mems = cl["members"]
        refs_in_cl = [m for m in mems if m in ref_set]
        news_in_cl = [m for m in mems if m not in ref_set]
        if not news_in_cl:
            continue

        anchor = cl["anchor"]
        max_c = float(cl["max_pct"])
        max_core = float(cl["max_core_pct"])
        has_core_lock = max_core >= float(core_lock_pct)
        loi_tag = f"_LOI_{int(round(max_core))}PCT" if has_core_lock and max_c <= float(cluster_threshold) else ""

        keep_id: Optional[str] = None
        if not refs_in_cl:
            clean_news = [m for m in news_in_cl if m not in ht_hits]
            if clean_news:
                clean_news.sort(
                    key=lambda m: (
                        0 if by_id[m].get("approved_for_script") else 1,
                        max_pct_of[m],
                        m,
                    )
                )
                keep_id = clean_news[0]

        approved_news = sorted(
            [m for m in news_in_cl if m != keep_id and bool(by_id[m].get("approved_for_script"))],
            key=lambda m: (round(max_pct_of[m], 3), m),
        )
        protected_ordered: List[str] = []
        if keep_id:
            protected_ordered.append(keep_id)
        protected_ordered.extend(approved_news)
        protected_ordered.extend(sorted(refs_in_cl))
        protected_set = set(protected_ordered)

        rem_news = [m for m in news_in_cl if m not in protected_set]
        rem_news.sort(
            key=lambda m: (
                1 if m in ht_hits else 0,
                round(max_pct_of[m], 3),
                round(max_core_of[m], 3),
                m,
            )
        )

        overflow_news: List[str] = []
        if eff_limit > 0 and (len(protected_ordered) + len(rem_news)) > eff_limit:
            slots_left = max(0, eff_limit - len(protected_ordered))
            kept_rem_news = rem_news[:slots_left]
            overflow_news = rem_news[slots_left:]
            exported_members = sorted(protected_ordered[:eff_limit] + kept_rem_news)
        else:
            exported_members = list(mems)

        exported_set = set(exported_members)
        kept_news = [m for m in news_in_cl if m in exported_set]
        cname = f"CUM_{idx:03d}_{anchor}_{len(exported_members)}BAI_MAX_{int(round(max_c))}PCT{loi_tag}"

        if refs_in_cl:
            ref_lbl = ", ".join(refs_in_cl[:3])
            for m in news_in_cl:
                cluster_of_new[m] = cname
                outline_pass[m] = False
                if m in overflow_news:
                    outline_reason[m] = (
                        f"[{cname}] ĐÃ TỰ ĐỘNG XÓA — vượt giới hạn {eff_limit} bài/cụm "
                        f"(trùng nặng {max_pct_of[m]:.1f}% với {best_match_of[m] or ref_lbl})"
                    )
                elif m in ht_hits:
                    outline_reason[m] = f"[{cname}] Trùng kho cũ ({ref_lbl}) & Hard Triple {ht_hits[m]}"
                else:
                    c_txt = f", Lõi {max_core_of[m]:.0f}%" if max_core_of[m] >= core_lock_pct else ""
                    outline_reason[m] = (
                        f"[{cname}] Trùng kịch bản kho cũ {best_match_of[m] or ref_lbl} "
                        f"({max_pct_of[m]:.1f}%{c_txt})"
                    )
        else:
            if keep_id:
                outline_pass[keep_id] = True
                cluster_of_new[keep_id] = cname
                outline_reason[keep_id] = (
                    f"[{cname}] ĐẠI DIỆN GIỮ LẠI (nhóm {len(mems)} dàn ý trùng >{cluster_threshold:.0f}% — đưa sang 01_DAT)"
                )
            for m in news_in_cl:
                if m == keep_id:
                    continue
                cluster_of_new[m] = cname
                outline_pass[m] = False
                if m in overflow_news:
                    outline_reason[m] = (
                        f"[{cname}] ĐÃ TỰ ĐỘNG XÓA — vượt giới hạn {eff_limit} bài/cụm "
                        f"(trùng nặng {max_pct_of[m]:.1f}% với {keep_id or anchor})"
                    )
                elif m in ht_hits:
                    outline_reason[m] = f"[{cname}] Trùng Hard Triple {ht_hits[m]} & trùng cụm"
                else:
                    c_txt = f", Lõi {max_core_of[m]:.0f}%" if max_core_of[m] >= core_lock_pct else ""
                    outline_reason[m] = (
                        f"[{cname}] Trùng dàn ý với {keep_id or anchor} ({max_pct_of[m]:.1f}%{c_txt})"
                    )

        all_overflow_deleted_ids.extend(overflow_news)
        planned_clusters.append(
            {
                "cluster_name": cname,
                "anchor": anchor,
                "members": exported_members,
                "raw_count": len(mems),
                "refs": [r for r in refs_in_cl if r in exported_set],
                "new_members": kept_news,
                "overflow_deleted_ids": overflow_news,
                "overflow_deleted_count": len(overflow_news),
                "keep_id": keep_id,
                "max_pct": max_c,
                "max_core_pct": max_core,
                "pair_edges": [
                    e for e in cl["pair_edges"] if e[0] in exported_set and e[1] in exported_set
                ],
            }
        )

    # Các Dàn ý không thuộc cụm trùng nào
    hard_triple_only_ids: List[str] = []
    for m in new_ids:
        if m in outline_pass:
            continue
        if m in ht_hits:
            outline_pass[m] = False
            outline_reason[m] = f"Trùng Hard Triple V5.2 với {ht_hits[m]}"
            hard_triple_only_ids.append(m)
        else:
            outline_pass[m] = True
            outline_reason[m] = (
                "Độc lập sạch"
                if max_pct_of[m] <= float(low_threshold)
                else f"Đạt chuẩn <= {cluster_threshold:.0f}% (cao nhất {max_pct_of[m]:.1f}%)"
            )

    return {
        "outline_pass": outline_pass,
        "outline_reason": outline_reason,
        "max_pct_of": max_pct_of,
        "max_core_of": max_core_of,
        "best_match_of": best_match_of,
        "all_pairs_map": all_pairs_map,
        "core_lock_pairs": core_lock_pairs,
        "planned_clusters": planned_clusters,
        "cluster_of_new": cluster_of_new,
        "hard_triple_only_ids": hard_triple_only_ids,
        "overflow_deleted_ids": all_overflow_deleted_ids,
        "max_cluster_size": eff_limit,
    }


def export_outline_split_folders(
    *,
    split_root: Path,
    sent_dirname: str,
    items_by_id: Dict[str, Dict[str, Any]],
    new_ids: Sequence[str],
    existing_scripts: Sequence[Dict[str, Any]],
    plan: Dict[str, Any],
    cluster_threshold: float,
    copy_bundle_fn: Callable[[Path, Path, str], Any],
    title_field: str = "title_ja",
) -> Tuple[Path, Dict[str, str], List[Dict[str, Any]]]:
    """
    Xuất cấu trúc thư mục `DAN_Y_CHIA_FOLDER/` dùng chung cho cả 2 kênh:
    - `01_DAN_Y_DAT_DUOI_{T}/<ma_id>/`: Các Dàn Ý ĐẠT (<= ngưỡng) chờ viết kịch bản.
    - `02_DAN_Y_TRUNG_TREN_{T}/CUM_001_.../`: Mỗi nhóm trùng > ngưỡng vào 1 folder cụm riêng,
      chứa TRỌN BỘ Dàn Ý mới + Kịch Bản kho cũ (hoặc Dàn Ý đại diện) trùng nhau để đối chiếu trực tiếp.
    - `03_DA_DUA_DI_TAO_KICH_BAN/<ma_id>/`: Các bài đã duyệt KB hoặc đã viết xong kịch bản.
    """
    if split_root.exists():
        shutil.rmtree(split_root, ignore_errors=True)
    t_int = int(round(float(cluster_threshold)))
    pass_root = split_root / f"01_DAN_Y_DAT_DUOI_{t_int}"
    dup_root = split_root / f"02_DAN_Y_TRUNG_TREN_{t_int}"
    sent_root = split_root / sent_dirname
    for d in (pass_root, dup_root, sent_root):
        d.mkdir(parents=True, exist_ok=True)

    outline_pass: Dict[str, bool] = plan["outline_pass"]
    outline_reason: Dict[str, str] = plan["outline_reason"]
    max_pct_of: Dict[str, float] = plan["max_pct_of"]
    best_match_of: Dict[str, str] = plan["best_match_of"]
    planned_clusters: List[Dict[str, Any]] = plan.get("planned_clusters") or []
    hard_triple_only_ids: List[str] = plan.get("hard_triple_only_ids") or []
    ref_set = {str(r.get("ma_id") or "") for r in existing_scripts if str(r.get("ma_id") or "").strip()}

    folder_by_id: Dict[str, str] = {}
    summary_lines = [
        "=========================================================================",
        f"BẢNG CHIA FOLDER DÀN Ý THEO CỤM CHẶT (CẬP NHẬT: {time.strftime('%Y-%m-%d %H:%M:%S')})",
        f"Ngưỡng khóa Dàn Ý: <= {cluster_threshold:.0f}% ĐẠT | > {cluster_threshold:.0f}% GOM TỪNG CỤM RIÊNG",
        "=========================================================================",
        "",
    ]

    def _get_title(it: Dict[str, Any]) -> str:
        return str(it.get(title_field) or it.get("title_ja") or it.get("title_es") or "").strip()

    def _copy_with_status(mid: str, dst_dir: Path, st_lbl: str, record_folder: bool = True) -> None:
        it = items_by_id.get(mid) or {}
        src_dir = Path(it.get("dir") or "")
        if src_dir.exists() and src_dir.is_dir():
            copy_bundle_fn(src_dir, dst_dir, mid)
        else:
            dst_dir.mkdir(parents=True, exist_ok=True)
        status_txt = "\n".join([
            f"Mã dự án: {mid}",
            f"Tiêu đề: {_get_title(it)}",
            f"Đánh giá Dàn Ý: {st_lbl}",
            f"Độ trùng cốt truyện cao nhất: {max_pct_of.get(mid, 0.0):.1f}% (so với {best_match_of.get(mid) or 'Không'})",
            f"Lý do: {outline_reason.get(mid, '')}",
            f"Thư mục gốc dự án (vẫn lưu Check trùng): {src_dir}",
        ])
        (dst_dir / "TRANG_THAI_DAN_Y.txt").write_text(status_txt, encoding="utf-8")
        if record_folder:
            folder_by_id[mid] = str(dst_dir)

    dispatched_ids = [m for m in new_ids if bool((items_by_id.get(m) or {}).get("approved_for_script"))]
    dispatched_set = set(dispatched_ids)
    pending_ids = [m for m in new_ids if m not in dispatched_set]

    # 1) Dàn Ý ĐẠT (<= ngưỡng) chờ viết kịch bản
    summary_lines.append(f"1. CÁC FOLDER DÀN Ý ĐẠT CHỜ DUYỆT VIẾT KỊCH BẢN (<= {t_int}%):")
    pass_ids = [m for m in pending_ids if outline_pass.get(m, False)]
    for mid in pass_ids:
        sub = pass_root / mid
        _copy_with_status(mid, sub, "ĐẠT — CHỜ BẠN KIỂM TRA & DUYỆT VIẾT KỊCH BẢN", record_folder=True)
        summary_lines.append(f"  - [{mid}] ({max_pct_of.get(mid, 0.0):.1f}%) -> {sub.name}")
    if not pass_ids:
        summary_lines.append("  (Chưa có Dàn Ý nào đạt <= ngưỡng đang chờ)")

    # 2) Từng Cụm Trùng riêng biệt trong 02_DAN_Y_TRUNG_TREN_{T}/
    summary_lines.append("")
    summary_lines.append(f"2. CÁC FOLDER CỤM TRÙNG RIÊNG BIỆT (> {t_int}% hoặc dính Khóa Lõi):")
    clusters_summary: List[Dict[str, Any]] = []
    exported_in_clusters: Set[str] = set()
    for cl in planned_clusters:
        if not cl.get("members"):
            continue
        cname = cl["cluster_name"]
        cdir = dup_root / cname
        cdir.mkdir(parents=True, exist_ok=True)
        keep_id = cl.get("keep_id")
        anchor = cl["anchor"]
        notes = [
            f"CỤM TRÙNG: {cname} (Tâm cụm: {anchor} | Tổng thành viên: {len(cl['members'])} | Max: {cl['max_pct']:.1f}%)",
            "Chú ý: Folder này gom ĐẦY ĐỦ toàn bộ các Kịch bản kho cũ & Dàn Ý trùng với nhau trong cùng chủ đề để bạn dễ đối chiếu.",
            "",
            "DANH SÁCH THÀNH VIÊN TRONG CỤM:",
        ]
        for m in cl["members"]:
            exported_in_clusters.add(m)
            if m in ref_set:
                role_lbl = "KỊCH BẢN KHO CŨ ĐÃ VIẾT (TÂM ĐỐI CHIẾU — GIỮ LẠI)"
                _copy_with_status(m, cdir / m, role_lbl, record_folder=False)
                notes.append(f"- {m}: [KỊCH BẢN CŨ — TÂM] {_get_title(items_by_id.get(m) or {})}")
            elif m == keep_id:
                role_lbl = "DÀN Ý ĐẠI DIỆN ĐƯỢC GIỮ LẠI (ĐÃ COPY BẢN CHÍNH SANG 01_DAN_Y_DAT)"
                _copy_with_status(m, cdir / m, role_lbl, record_folder=False)
                notes.append(f"- {m}: [ĐẠI DIỆN GIỮ LẠI BÊN 01_DAT] max={max_pct_of.get(m, 0.0):.1f}% | {_get_title(items_by_id.get(m) or {})}")
            else:
                role_lbl = "TRÙNG > NGƯỠNG (CẦN ĐỔI DÀN Ý HOẶC TÁCH KÊNH)"
                _copy_with_status(m, cdir / m, role_lbl, record_folder=False)
                if m not in dispatched_set and not outline_pass.get(m, False):
                    folder_by_id[m] = str(cdir)
                notes.append(f"- {m}: [BỊ CHẶN TRÙNG] max={max_pct_of.get(m, 0.0):.1f}% | {outline_reason.get(m, '')}")

        pair_lines = [
            f"  * {a} <-> {b}: Tổng {pct:.1f}%" + (f" | Lõi D1..D3: {cpct:.1f}%" if cpct is not None else "")
            for a, b, pct, cpct in (cl.get("pair_edges") or [])
        ]
        if pair_lines:
            notes.extend(["", "CHI TIẾT ĐIỂM TRÙNG TRONG CỤM:", *pair_lines])
        ov_ids = list(cl.get("overflow_deleted_ids") or [])
        if ov_ids:
            notes.extend([
                "",
                f"ĐÃ TỰ ĐỘNG XÓA DO VƯỢT GIỚI HẠN CỤM ({len(ov_ids)} dàn ý trùng nặng nhất — đã xóa khỏi {cname} & thư mục gốc):",
                *[f"  - {oid}: max={max_pct_of.get(oid, 0.0):.1f}% | {outline_reason.get(oid, '')}" for oid in ov_ids],
            ])
        (cdir / "_TOM_TAT_CUM.txt").write_text("\n".join(notes), encoding="utf-8")

        ov_note = f" (tự xóa {len(ov_ids)} bài vượt giới hạn)" if ov_ids else ""
        summary_lines.append(
            f"  - [{cname}] ({len(cl['members'])} bài: {', '.join(cl['members'])}){ov_note} -> max {cl['max_pct']:.1f}%"
        )
        clusters_summary.append({
            "cluster_name": cname,
            "anchor": anchor,
            "members": cl["members"],
            "raw_count": cl.get("raw_count", len(cl["members"])),
            "new_members": cl["new_members"],
            "refs": cl["refs"],
            "keep_id": keep_id,
            "count": len(cl["members"]),
            "overflow_deleted_ids": ov_ids,
            "overflow_deleted_count": len(ov_ids),
            "max_pct": cl["max_pct"],
            "max_core_pct": cl["max_core_pct"],
            "folder": str(cdir),
        })

    for mid in hard_triple_only_ids:
        if mid in dispatched_set or mid in exported_in_clusters:
            continue
        cdir = dup_root / f"TRUNG_HARD_TRIPLE_{mid}"
        _copy_with_status(mid, cdir / mid, "TRÙNG HARD TRIPLE V5.2", record_folder=False)
        folder_by_id[mid] = str(cdir)
        summary_lines.append(f"  - [TRUNG_HARD_TRIPLE_{mid}] ({outline_reason.get(mid, '')})")

    if not clusters_summary and not hard_triple_only_ids:
        summary_lines.append("  (Không có cụm trùng nào vượt ngưỡng)")

    all_ov = list(plan.get("overflow_deleted_ids") or [])
    if all_ov:
        ov_lim = plan.get("max_cluster_size") or DEFAULT_MAX_CLUSTER_SIZE
        summary_lines.append("")
        summary_lines.append(f"  [TỰ ĐỘNG XÓA VƯỢT GIỚI HẠN {ov_lim} BÀI/CỤM]: {len(all_ov)} dàn ý -> {', '.join(all_ov)}")

    # 3) Đã đưa đi tạo Kịch bản
    summary_lines.append("")
    summary_lines.append(f"3. CÁC BÀI ĐÃ ĐƯA ĐI TẠO KỊCH BẢN (TÁCH SANG {sent_dirname}):")
    for mid in dispatched_ids:
        sub = sent_root / mid
        _copy_with_status(mid, sub, "ĐÃ DUYỆT ĐƯA ĐI VIẾT KỊCH BẢN (VẪN GIỮ CHECK TRÙNG)", record_folder=True)
        summary_lines.append(f"  - [{mid}] (Đã duyệt viết KB) -> {sent_dirname}/{mid}")
    for ref in existing_scripts:
        rmid = str(ref.get("ma_id") or "").strip()
        if not rmid:
            continue
        sub = sent_root / rmid
        src_dir = Path(ref.get("dir") or "")
        if src_dir.exists() and src_dir.is_dir():
            copy_bundle_fn(src_dir, sub, rmid)
            (sub / "TRANG_THAI_DAN_Y.txt").write_text(
                "\n".join([
                    f"Mã dự án: {rmid}",
                    f"Tiêu đề: {_get_title(ref)}",
                    "Trạng thái: ĐÃ HOÀN THÀNH KỊCH BẢN (TÁCH KHỎI CHỜ · VẪN LƯU CHECK TRÙNG)",
                    f"Thư mục gốc dự án: {src_dir}",
                ]),
                encoding="utf-8",
            )
            folder_by_id[rmid] = str(sub)
            summary_lines.append(f"  - [{rmid}] (Đã có kịch bản) -> {sent_dirname}/{rmid}")
    if not dispatched_ids and not existing_scripts:
        summary_lines.append("  (Chưa có bài nào đưa đi tạo kịch bản)")

    (split_root / "TOM_TAT_CHIA_DAN_Y.txt").write_text("\n".join(summary_lines), encoding="utf-8")
    return split_root, folder_by_id, clusters_summary


def sync_script_into_cluster_folders(
    *,
    classify_output_dir: Path,
    ma_id: str,
    proj_dir: Path,
    copy_bundle_fn: Callable[..., Any],
    sent_dirname: str,
    split_dirname: str = "DAN_Y_CHIA_FOLDER",
    outline_cluster_id: str = "",
    renders_dir: Optional[Path] = None,
) -> List[str]:
    """
    Khi Kịch Bản viết xong cho `ma_id`:
    1) Cập nhật gói bài vào `DAN_Y_CHIA_FOLDER/02_DAN_Y_TRUNG_*/CUM_.../<ma_id>/` (khớp theo mã trong cụm hoặc `outline_cluster_id` kế thừa từ bước Check Dàn Ý — KHÔNG xóa bài khỏi cụm!).
    2) Đồng bộ ngay sang `KHO_PHAN_LOAI/03_CUM_TRUNG_TREN_30/<CUM_...>/<ma_id>/` nếu bài thuộc Cụm `> 30%`, đồng thời gỡ bản nháp lẻ ở `01_HAT_GIONG_*` / `02_TRUNG_NHE_*` để Bảng Thống Kê & Chia Kênh thấy luôn cụm hoàn chỉnh.
    """
    src_dir = Path(proj_dir)
    if not src_dir.exists() or not src_dir.is_dir():
        return []

    cls_root = Path(classify_output_dir).resolve()
    split_root = cls_root / split_dirname
    cl_name = str(outline_cluster_id or "").strip()
    if not cl_name:
        info_p = src_dir / "idea_info.json"
        if info_p.exists():
            try:
                info_d = json.loads(info_p.read_text(encoding="utf-8-sig"))
                cl_name = str(info_d.get("outline_cluster_id") or "").strip()
            except Exception:
                cl_name = ""

    updated_dirs: List[str] = []

    def _copy_safe(dst: Path) -> None:
        try:
            copy_bundle_fn(src_dir, dst, ma_id, renders_dir=renders_dir)
        except TypeError:
            copy_bundle_fn(src_dir, dst, ma_id)
        (dst / "TRANG_THAI_DAN_Y.txt").write_text(
            "\n".join([
                f"Mã dự án: {ma_id}",
                "Trạng thái: ✅ ĐÃ VIẾT XONG KỊCH BẢN (ĐỒNG BỘ TRONG CỤM >30% — TỐI ĐA 1 BÀI/KÊNH)",
                f"Thuộc Cụm: {cl_name or dst.parent.name}",
                f"Cập nhật lúc: {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"Thư mục gốc (giữ Check trùng): {src_dir}",
            ]),
            encoding="utf-8",
        )
        updated_dirs.append(str(dst))

    # 1) Cập nhật vào `DAN_Y_CHIA_FOLDER/02_DAN_Y_TRUNG_*/CUM_.../<ma_id>/`
    matched_outline_cdir: Optional[Path] = None
    if split_root.exists():
        for dup_tier in sorted(split_root.glob("02_DAN_Y_TRUNG_*")):
            if not dup_tier.is_dir():
                continue
            for cdir in sorted(dup_tier.iterdir()):
                if not cdir.is_dir():
                    continue
                if (cl_name and cdir.name == cl_name) or (cdir / ma_id).is_dir():
                    matched_outline_cdir = cdir
                    _copy_safe(cdir / ma_id)
    if matched_outline_cdir is None and cl_name:
        # Tạo mới đúng thư mục Cụm kế thừa từ bước Check Dàn Ý
        dup_default = split_root / "02_DAN_Y_TRUNG_TREN_30" / cl_name
        matched_outline_cdir = dup_default
        _copy_safe(dup_default / ma_id)

    # 2) Đồng bộ ngay sang `KHO_PHAN_LOAI/03_CUM_TRUNG_TREN_*/<CUM_...>/<ma_id>/`
    matched_kho_cdir: Optional[Path] = None
    if cls_root.exists():
        for k_tier in sorted(cls_root.glob("03_CUM_TRUNG_*")):
            if not k_tier.is_dir():
                continue
            for kc in sorted(k_tier.iterdir()):
                if not kc.is_dir():
                    continue
                if (cl_name and kc.name == cl_name) or (kc / ma_id).is_dir():
                    matched_kho_cdir = kc
                    _copy_safe(kc / ma_id)

        target_cname = cl_name or (matched_outline_cdir.name if matched_outline_cdir else "")
        if matched_kho_cdir is None and target_cname:
            matched_kho_cdir = cls_root / "03_CUM_TRUNG_TREN_30" / target_cname
            _copy_safe(matched_kho_cdir / ma_id)

        if matched_kho_cdir is not None:
            for single_tier in list(cls_root.glob("01_HAT_GIONG_*")) + list(cls_root.glob("02_TRUNG_NHE_*")):
                if not single_tier.is_dir():
                    continue
                for sub in list(single_tier.iterdir()):
                    if not sub.is_dir():
                        continue
                    if sub.name.endswith(f"_{ma_id}") or (sub / ma_id).is_dir():
                        shutil.rmtree(sub, ignore_errors=True)

    return updated_dirs

