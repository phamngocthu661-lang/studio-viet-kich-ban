# -*- coding: utf-8 -*-
"""
Dịch vụ chống trùng lặp nội dung kịch bản & dấu vân tay es-MX (PADRE MX V5.2)
cho APP_VIET_KICH_BAN_MEXICO.

Chức năng chính:
1. Rút trích dấu vân tay 10 trục (`D1..D10`) từ kịch bản hoàn chỉnh hoặc dàn ý tiếng Tây Ban Nha.
2. Chấm cặp đối chiếu 2 lượt qua 9router Antigravity (mức tái chấm >= 25% / 20%).
3. Cung cấp helper kiểm tra sáo rỗng tiếng Tây Ban Nha (`style_report`), trích JSON,
   và gửi prompt có dấu `END-OF-REPLY`.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

_STUDIO_ROOT = Path(__file__).resolve().parents[3]
if str(_STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(_STUDIO_ROOT))

from shared import shared_dedup_funnel as df
from shared import shared_model_rotator as mr
from . import nine_router_client as nr
from . import story_cards_mx as sc
from .logger_service import log_error, log_info, log_warn

ROOT_DIR = Path(__file__).resolve().parent.parent
if ROOT_DIR.name.lower() == "app":
    ROOT_DIR = ROOT_DIR.parent

CARD_CHECK_FILE = "kiem_tra_the.json"
BLUEPRINT_CHECK_FILE = "kiem_tra_dan_y.json"
STYLE_FILE = "kiem_tra_loi_viet.json"
FINGERPRINT_FILE = "dau_van_tay_noi_dung.json"
LENGTH_FILE = "do_dai_bi_tu_choi.json"

RECHECK_FROM_PCT = 25.0
SYNOPSIS_RECHECK_FROM_PCT = 22.0
PAIR_BATCH_SIZE = 8

END_MARK = sc.END_MARK
_SEP = r"[-\s_\\\u2010-\u2015]{0,3}"
END_RE = re.compile(rf"END{_SEP}OF{_SEP}REPLY[\s\S]{{0,40}}$", re.IGNORECASE)

# Cụm sáo rỗng AI tiếng Tây Ban Nha cần kiểm soát tần suất
SPANISH_CLICHES = (
    "el silencio lo dijo todo",
    "sintió un nudo en la garganta",
    "un escalofrío recorrió su espalda",
    "no podía creer lo que veía",
    "el mundo se le vino encima",
    "lágrimas rodaron por sus mejillas",
    "con la voz quebrada",
    "su corazón se detuvo",
    "como un balde de agua fría",
    "la verdad siempre sale a la luz",
)


class StoryCardError(ValueError):
    """Lỗi cấu trúc đầu vào hoặc vi phạm quy tắc V5.2 không thể sửa bằng retry."""


class IncompleteReplyError(RuntimeError):
    """Câu trả lời chưa đầy đủ hoặc thiếu dấu kết thúc."""


def send_complete(
    session: Any,
    prompt: str,
    step_label: str,
    progress_cb: Optional[Callable[[str, int], None]] = None,
    should_stop_cb: Optional[Callable[[], bool]] = None,
    need_mark: bool = True,
) -> Tuple[str, bool]:
    full = (
        f"{prompt}\n\n========== MARCA DE CIERRE OBLIGATORIA\n"
        f"Cuando termines por completo, imprime en una última línea exacta:\n{END_MARK}"
    )
    res = session.send_prompt_and_wait(
        full,
        timeout_sec=1800,
        step_label=step_label,
        progress_cb=progress_cb,
        should_stop_cb=should_stop_cb,
    )
    raw = str(res or "")
    has_mark = bool(END_RE.search(raw))
    cleaned = END_RE.sub("", raw).strip()
    if need_mark and not has_mark:
        raise IncompleteReplyError(f"{step_label}: Thiếu dấu kết thúc {END_MARK} (có thể bị cắt dở).")
    return cleaned, has_mark


def extract_json(text: str, need: Callable[[Any], bool]) -> Any:
    raw = str(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.MULTILINE).strip()
    cands: List[str] = [raw]
    for m in re.finditer(r"(\{[\s\S]*\}|\[[\s\S]*\])", raw):
        cands.append(m.group(1))
    last_err: Optional[Exception] = None
    for cand in cands:
        try:
            obj = json.loads(cand)
            if need(obj):
                return obj
        except Exception as exc:
            last_err = exc
            # Cắt đến ngoặc đóng cuối hợp lệ nếu thừa rác phía sau
            for tail_ch in ("}", "]"):
                idx = cand.rfind(tail_ch)
                if idx > 1:
                    try:
                        obj = json.loads(cand[: idx + 1])
                        if need(obj):
                            return obj
                    except Exception:
                        pass
    raise ValueError(f"Không trích được JSON hợp lệ ({last_err}).")


def style_report(text: str) -> Dict[str, Any]:
    low = str(text or "").lower()
    hits = {}
    for phrase in SPANISH_CLICHES:
        cnt = low.count(phrase)
        if cnt > 0:
            hits[phrase] = cnt
    words = re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{2,}", low)
    return {
        "pure_chars": len(re.sub(r"\s+", " ", str(text or "")).strip()),
        "words": len(words),
        "cliche_hits": hits,
        "cliche_total": sum(hits.values()),
    }


def _dims_text() -> str:
    return "\n".join(f"- {code} ({weight}đ): {desc}" for code, desc, weight in sc.CONTENT_DIMS)


_SCORING_RULES = """QUY TẮC CHẤM ĐIỂM TỪNG TRỤC (D1..D10):
- 0 = Khác hẳn về bản chất / tình huống / nhân vật / vật chứng / kết cục.
- 1 = Có nét gần nhau về mô-típ nhưng tình tiết và chi tiết cụ thể khác nhau.
- 2 = Trùng khớp cốt lõi, dễ khiến khán giả thấy giống hệt nhau."""


def _synopsis_block(idea: Dict[str, Any]) -> str:
    return sc.synopsis_text(idea)


def is_card_idea(idea: Optional[Dict[str, Any]]) -> bool:
    return bool(isinstance(idea, dict) and idea.get("candidate_v52"))


def card_of(idea: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(idea, dict) and isinstance(idea.get("candidate_v52"), dict):
        return idea["candidate_v52"]
    return {}


class StoryDiversityService:
    """Dịch vụ trích xuất vân tay 10 trục và so sánh cặp qua 9router cho Mexico Ông Già."""

    def __init__(self, engine: Any):
        self.engine = engine
        self.root_dir: Path = Path(engine.root_dir).resolve()
        self.history = sc.StoryHistory(self.root_dir / "lich_su_truyen" / "lich_su_truyen.db")
        self._lock = threading.Lock()
        self.should_stop = False
        self._auto_switched_to_web = False
        self.state: Dict[str, Any] = {
            "running": False,
            "task": "",
            "progress": 0,
            "message": "Sẵn sàng kiểm tra trùng nội dung.",
            "result": None,
        }

    def reset_runtime_fallback(self) -> None:
        with self._lock:
            self._auto_switched_to_web = False

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self.state.update(kw)
        if kw.get("message"):
            log_info("CLUSTER", f"[Chống trùng MX] {kw['message']}")

    def stop(self) -> None:
        self.should_stop = True

    def _start(
        self,
        task: str,
        fn: Callable[[], Any],
        require_chatgpt: bool = False,
        require_nine_router: bool = True,
    ) -> Dict[str, Any]:
        with self._lock:
            if self.state["running"]:
                return {"ok": False, "message": f"Đang chạy: {self.state['task']}. Vui lòng đợi xong."}
            self.should_stop = False
            self.state = {"running": True, "task": task, "progress": 0, "message": f"Bắt đầu: {task}", "result": None}

        def _run() -> None:
            try:
                if require_nine_router:
                    nr.validate_nine_router_ready(self.root_dir)
                res = fn()
                self._set(running=False, progress=100, result=res, message=f"Xong: {task}.")
            except Exception as exc:
                log_error("CLUSTER", f"[Chống trùng MX] {task} lỗi: {exc}", exc=exc)
                self._set(running=False, result={"error": str(exc)}, message=f"Lỗi: {exc}")

        threading.Thread(target=_run, daemon=True, name="StoryDiversityMX").start()
        return {"ok": True, "message": f"Đã bắt đầu: {task}."}

    def _parallel(
        self,
        jobs: List[Callable[[], Any]],
        workers: int = 4,
        on_done: Optional[Callable[[int, int, Any], None]] = None,
    ) -> List[Any]:
        if not jobs:
            return []
        total = len(jobs)
        results: List[Any] = [None] * total
        done = 0
        with ThreadPoolExecutor(max_workers=max(1, min(workers, total))) as ex:
            fut_to_idx = {ex.submit(j): idx for idx, j in enumerate(jobs)}
            try:
                for fut in as_completed(fut_to_idx):
                    idx = fut_to_idx[fut]
                    res = fut.result()
                    results[idx] = res
                    done += 1
                    if on_done is not None:
                        try:
                            on_done(done, total, res)
                        except Exception:
                            pass
            except BaseException:
                for f in fut_to_idx:
                    f.cancel()
                raise
        return results

    def _ask_nine_router(
        self,
        job: str,
        prompt: str,
        parse: Callable[[str], Any],
        save_to: Optional[Path] = None,
    ) -> Any:
        last: Optional[Exception] = None
        for attempt in range(1, 5):
            if self.should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
            try:
                out = nr.chat_completion(
                    prompt,
                    root_dir=self.root_dir,
                    should_stop_cb=lambda: self.should_stop,
                )
                if save_to is not None:
                    save_to.parent.mkdir(parents=True, exist_ok=True)
                    save_to.with_name(f"{save_to.stem}_9r_lan{attempt}{save_to.suffix}").write_text(
                        out, encoding="utf-8"
                    )
                return parse(out)
            except nr.NineRouterExhaustedError:
                raise
            except nr.NineRouterError as exc:
                last = exc
                msg = str(exc)
                if any(tok in msg for tok in ("Chưa chọn Model", "Chưa cấu hình Model", "HTTP 401", "HTTP 403", "đang tạm hết hạn mức")):
                    raise
            except Exception as exc:
                if self.should_stop:
                    raise
                last = exc
            log_warn("CLUSTER", f"[9router MX] {job} lần {attempt} lỗi: {last}")
            if attempt < 4:
                time.sleep(2 * attempt)
        raise RuntimeError(f"{job} (9router) thất bại sau 4 lần: {last}")

    def _ask(
        self,
        job: str,
        prompt: str,
        parse: Callable[[str], Any],
        save_to: Optional[Path] = None,
        use_nine_router: bool = True,
    ) -> Any:
        if use_nine_router:
            if self._auto_switched_to_web:
                use_nine_router = False
            else:
                try:
                    return self._ask_nine_router(job, prompt, parse, save_to=save_to)
                except Exception as exc:
                    msg = str(exc)
                    is_exhausted = isinstance(exc, (nr.NineRouterExhaustedError, mr.AllNineRouterModelsExhaustedError)) or (
                        "hết hạn mức" in msg
                    )
                    if is_exhausted and mr.can_auto_fallback_to_chatgpt_web(nr.load_nine_router_config(self.root_dir)):
                        with self._lock:
                            if not self._auto_switched_to_web:
                                self._auto_switched_to_web = True
                                log_warn(
                                    "CLUSTER",
                                    "🔄 Toàn bộ model 9router MX tạm hết hạn mức -> Tự động nối tiếp sang 5 Nick ChatGPT Web!",
                                )
                        use_nine_router = False
                    else:
                        raise
        from .chatgpt_web_client import AccountRateLimitError, ChatGPTWebSession

        excluded: set = set()
        last: Optional[Exception] = None
        for attempt in range(1, 5):
            if self.should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
            session = ChatGPTWebSession(project_id=job, exclude_accs=excluded)
            ok = False
            try:
                if not session.open_session_tab():
                    raise RuntimeError(f"Không mở được khung chat trên {session.cfg['label']}.")
                out, _ = send_complete(
                    session, prompt, job, should_stop_cb=lambda: self.should_stop, need_mark=False
                )
                if save_to is not None:
                    save_to.parent.mkdir(parents=True, exist_ok=True)
                    save_to.with_name(f"{save_to.stem}_cg_lan{attempt}{save_to.suffix}").write_text(
                        out, encoding="utf-8"
                    )
                res = parse(out)
                ok = True
                return res
            except AccountRateLimitError as exc:
                last = exc
                excluded.add(session.acc_id)
            except Exception as exc:
                if self.should_stop:
                    raise
                last = exc
            finally:
                try:
                    session.close_session_tab(keep_open=False)
                except Exception:
                    pass
            if not ok:
                log_warn("CLUSTER", f"[ChatGPT Web MX] {job} lần {attempt} chưa được: {last}")
                if len(excluded) >= 5:
                    excluded.clear()
                time.sleep(4 * attempt)
        raise RuntimeError(f"{job} (ChatGPT Web) thất bại sau 4 lần: {last}")

    def _fingerprint(
        self,
        ma_id: str,
        text: str,
        use_nine_router: bool = True,
        force: bool = False,
    ) -> Dict[str, str]:
        path = self.engine.projects_dir / ma_id / FINGERPRINT_FILE
        sha = hashlib.sha256((text or "").encode("utf-8")).hexdigest()
        if not force and path.exists():
            try:
                old = json.loads(path.read_text(encoding="utf-8-sig"))
                if old.get("sha256") == sha and isinstance(old.get("noi_dung"), dict):
                    return {str(k): str(v) for k, v in old["noi_dung"].items()}
            except Exception:
                pass

        keys = ", ".join(f'"{c}": "..."' for c, _, _ in sc.CONTENT_DIMS)
        excerpt = (text or "")[:24000]
        if len(text or "") > 24000:
            excerpt += "\n\n[... PHẦN CUỐI KỊCH BẢN ...]\n\n" + (text or "")[-14000:]

        prompt = f"""Đọc kịch bản drama phụ thân Mexico (tiếng Tây Ban Nha es-MX) dưới đây và mô tả khách quan bằng TIẾNG VIỆT theo 10 tiêu chí nội dung cốt lõi và mục XƯƠNG_SỐNG (~100–120 chữ).
Không viết hoa mỹ, không bình luận hay dở, không tóm tắt chung chung. Nêu rõ vai trò nhân vật, nghề nghiệp, tài sản/vật chứng cụ thể, cơ chế lật kèo, chuỗi nhân quả và kết cục:
{_dims_text()}
- XƯƠNG_SỐNG: Hoàn cảnh người cha -> âm mưu phản bội/chiếm đoạt -> bước ngoặt -> vật chứng lật kèo -> kết cục kẻ xấu.

Chỉ trả về JSON: {{"XƯƠNG_SỐNG": "...", {keys}}}

========== KỊCH BẢN
{excerpt}"""

        def _parse(out: str) -> Dict[str, str]:
            def _flat(v: Any) -> str:
                return " -> ".join(str(x) for x in v) if isinstance(v, list) else str(v or "")

            obj = extract_json(out, lambda o: isinstance(o, dict) and any(c in o for c, _, _ in sc.CONTENT_DIMS))
            res = {c: _flat(obj.get(c, "")) for c, _, _ in sc.CONTENT_DIMS}
            spine = _flat(obj.get("XƯƠNG_SỐNG") or obj.get("core_spine") or "").strip()
            res["XƯƠNG_SỐNG"] = spine or df.extract_core_spine(res)
            return res

        fp = self._ask(f"FP_{ma_id}", prompt, _parse, use_nine_router=use_nine_router)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {"ma_id": ma_id, "sha256": sha, "provider": "9router" if use_nine_router else "chatgpt_web", "noi_dung": fp},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass
        return fp

    def _judge_blocks(
        self,
        anchor: str,
        others: List[str],
        blocks_by_id: Dict[str, str],
        tag: str,
        out_dir: Path,
        kind_label: str = "TRUYỆN",
        use_nine_router: bool = True,
        details_out: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
    ) -> Dict[Tuple[str, str], float]:
        if not others:
            return {}
        other_txt = "\n\n".join(f"[{m}]\n{blocks_by_id.get(m, '')[:2400]}" for m in others)
        prompt = f"""Bạn là giám định viên chống trùng cốt truyện độc lập.
Hãy so [{anchor}] với từng {kind_label.lower()} trong danh sách dưới đây theo 10 trục D1..D10 (0 = khác hẳn, 1 = giống một phần mô-típ, 2 = trùng cốt lõi).

========== {kind_label} GỐC [{anchor}]
{blocks_by_id.get(anchor, '')[:2400]}

========== DANH SÁCH SO SÁNH ({len(others)} bài)
{other_txt}

========== THANG ĐO
{_dims_text()}
{_SCORING_RULES}

Chỉ trả về JSON dạng:
{{"so_sanh": [{{"ma": "MA_ID", "D1": 0, "D2": 0, "D3": 0, "D4": 0, "D5": 0, "D6": 0, "D7": 0, "D8": 0, "D9": 0, "D10": 0, "giong": "tóm tắt điểm giống nhau nếu có"}}]}}
Phải có đủ {len(others)} phần tử ứng với: {", ".join(others)}."""

        def _parse(out: str) -> Dict[Tuple[str, str], float]:
            obj = extract_json(out, lambda o: isinstance(o, dict) and isinstance(o.get("so_sanh"), list))
            got = {str(x.get("ma") or "").strip(): x for x in obj["so_sanh"] if isinstance(x, dict)}
            res: Dict[Tuple[str, str], float] = {}
            for m in others:
                row = got.get(m)
                if row is None:
                    idx = others.index(m)
                    if idx < len(obj["so_sanh"]) and isinstance(obj["so_sanh"][idx], dict):
                        row = obj["so_sanh"][idx]
                    else:
                        raise ValueError(f"Thiếu điểm so sánh cho {m}")
                pct = sc.content_overlap_pct(row)
                pair = tuple(sorted((anchor, m)))
                res[pair] = pct
                if details_out is not None:
                    details_out[pair] = {
                        "pct": pct,
                        "core_pct": df.compute_core_overlap_pct(row, sc.CONTENT_DIMS),
                        "dims": {c: row.get(c) for c, _, _ in sc.CONTENT_DIMS},
                    }
            return res

        job = f"SOCAP_{anchor}_{tag}"
        return self._ask(job, prompt, _parse, out_dir / f"{job}.txt", use_nine_router=use_nine_router)

    def _run_pair_matrix(
        self,
        ids: List[str],
        blocks_by_id: Dict[str, str],
        out_dir: Path,
        recheck_from: float,
        kind_label: str = "TRUYỆN",
        use_nine_router: bool = True,
        batch_size: Optional[int] = None,
    ) -> Tuple[Dict[Tuple[str, str], float], Dict[Tuple[str, str], float], Dict[Tuple[str, str], float]]:
        cfg_nr = nr.load_nine_router_config(self.root_dir)
        workers = int(cfg_nr.get("workers") or 4) if use_nine_router else 5
        eff_batch = max(2, int(batch_size or cfg_nr.get("batch_size") or PAIR_BATCH_SIZE))
        jobs = []
        for i, anchor in enumerate(ids):
            rest = ids[i + 1 :]
            for k in range(0, len(rest), eff_batch):
                chunk = rest[k : k + eff_batch]
                jobs.append(
                    lambda a=anchor, c=chunk, t=f"1_{k}": self._judge_blocks(
                        a, c, blocks_by_id, t, out_dir, kind_label=kind_label, use_nine_router=use_nine_router
                    )
                )
        self._set(message=f"Đang so từng cặp bằng 9router ({len(ids) * (len(ids) - 1) // 2} cặp)...", progress=45)
        first: Dict[Tuple[str, str], float] = {}
        for res in self._parallel(jobs, workers):
            first.update(res)
        high = [p for p, v in first.items() if v >= recheck_from]
        self._set(message=f"Chấm lại {len(high)} cặp >= {recheck_from:.0f}%...", progress=80)
        second: Dict[Tuple[str, str], float] = {}
        for res in self._parallel(
            [
                lambda p=p: self._judge_blocks(
                    p[1], [p[0]], blocks_by_id, f"2_{p[0]}", out_dir, kind_label=kind_label, use_nine_router=use_nine_router
                )
                for p in high
            ],
            workers,
        ):
            second.update(res)
        final = {p: max(v, second.get(p, v)) for p, v in first.items()}
        return first, second, final

    def import_legacy(self) -> int:
        rows: Dict[str, Tuple[str, str, str, str]] = {}
        for path in sorted(self.engine.projects_dir.rglob("idea_info.json")):
            try:
                idea = json.loads(path.read_text(encoding="utf-8-sig"))
                mid = str(idea.get("ma_id") or path.parent.name)
                title = str(idea.get("locked_title") or idea.get("draft_title_ja") or idea.get("title") or "").strip()
                syn = str(idea.get("summary_vi") or idea.get("story_synopsis") or title)
                if title:
                    rows[mid] = (mid, title, syn, path.parent.name)
            except Exception:
                pass
        for idea in self.engine.load_saved_ideas():
            if not isinstance(idea, dict):
                continue
            mid = str(idea.get("ma_id") or "")
            title = str(idea.get("locked_title") or idea.get("draft_title_ja") or idea.get("title") or "").strip()
            if mid and title and mid not in rows:
                syn = str(idea.get("summary_vi") or idea.get("story_synopsis") or title)
                rows[mid] = (mid, title, syn, "saved_ideas")
        return self.history.add_legacy(rows.values())

    def measure_synopses_async(self, ma_ids: List[str], label: str = "") -> Dict[str, Any]:
        ids = list(dict.fromkeys(str(x).strip() for x in ma_ids if str(x).strip()))
        if not 2 <= len(ids) <= 60:
            return {"ok": False, "message": "Chọn từ 2 đến 60 bài để đo."}
        safe = re.sub(r"[^A-Za-z0-9_\-]", "_", label or f"tom_tat_{time.strftime('%Y%m%d_%H%M%S')}")
        return self._start(
            f"Đo trùng {len(ids)} tóm tắt (9router <= {sc.MAX_SYNOPSIS_OVERLAP_PCT:.0f}%)",
            lambda: self._measure_synopses(ids, safe),
        )

    def measure_async(self, ma_ids: List[str], label: str = "") -> Dict[str, Any]:
        ids = list(dict.fromkeys(str(x).strip() for x in ma_ids if str(x).strip()))
        if not 2 <= len(ids) <= 60:
            return {"ok": False, "message": "Chọn từ 2 đến 60 kịch bản để đo."}
        safe = re.sub(r"[^A-Za-z0-9_\-]", "_", label or time.strftime("%Y%m%d_%H%M%S"))
        return self._start(
            f"Đo trùng {len(ids)} kịch bản (9router <= {sc.MAX_OVERLAP_PCT:.0f}%)",
            lambda: self._measure(ids, safe),
        )

    def _measure_synopses(self, ids: List[str], label: str) -> Dict[str, Any]:
        ideas_map = {str(i.get("ma_id")): i for i in self.engine.load_saved_ideas()}
        blocks: Dict[str, str] = {}
        missing: List[str] = []
        for mid in ids:
            row = self.history.get(mid)
            if row and (row.get("synopsis") or "").strip():
                blocks[mid] = f"Tiêu đề: {row.get('title_ja', '')}\n{row['synopsis']}"
            elif mid in ideas_map:
                t = str(ideas_map[mid].get("locked_title") or ideas_map[mid].get("draft_title_ja") or "")
                blocks[mid] = f"Tiêu đề: {t}\n{_synopsis_block(ideas_map[mid])}"
            else:
                missing.append(mid)
        if missing:
            raise RuntimeError("Chưa có dữ liệu tóm tắt cho mã: " + ", ".join(missing))
        out_dir = self.root_dir / "lich_su_truyen" / "bao_cao_trung" / label
        out_dir.mkdir(parents=True, exist_ok=True)
        first, second, final = self._run_pair_matrix(ids, blocks, out_dir, SYNOPSIS_RECHECK_FROM_PCT, "TÓM TẮT")
        ranked = sorted(final.items(), key=lambda x: -x[1])
        vals = [v for _, v in ranked] or [0.0]
        over = [(p, v) for p, v in ranked if v > sc.MAX_SYNOPSIS_OVERLAP_PCT]
        rep = {
            "loai": "cong_1_tom_tat",
            "nhan": label,
            "so_tom_tat": len(ids),
            "so_cap": len(final),
            "nguong_pct": sc.MAX_SYNOPSIS_OVERLAP_PCT,
            "dat": not over,
            "trung_noi_dung_cao_nhat_pct": vals[0],
            "trung_noi_dung_trung_binh_pct": round(sum(vals) / len(vals), 1),
            "so_cap_vuot_nguong": len(over),
            "cap_giong_nhat": [{"cap": list(p), "pct": v, "lan_1": first[p], "lan_2": second.get(p)} for p, v in ranked[:20]],
        }
        (out_dir / "bao_cao.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        return rep | {"folder": str(out_dir)}

    def _measure(self, ids: List[str], label: str) -> Dict[str, Any]:
        texts: Dict[str, str] = {}
        missing: List[str] = []
        for mid in ids:
            p = self.engine.projects_dir / mid / "script_clean.txt"
            if p.exists():
                texts[mid] = p.read_text(encoding="utf-8-sig", errors="ignore")
            else:
                missing.append(mid)
        if missing:
            raise RuntimeError("Chưa có kịch bản: " + ", ".join(missing))
        out_dir = self.root_dir / "lich_su_truyen" / "bao_cao_trung" / label
        out_dir.mkdir(parents=True, exist_ok=True)
        workers = nr.load_nine_router_config(self.root_dir).get("workers", 4)
        self._set(message=f"Đang rút trích vân tay 10 trục cho {len(ids)} kịch bản...", progress=10)
        fps = dict(zip(ids, self._parallel([lambda m=m: self._fingerprint(m, texts[m]) for m in ids], workers)))
        formatted = {m: "\n".join(f"  {c}: {fps[m].get(c, '')}" for c, _, _ in sc.CONTENT_DIMS) for m in ids}
        first, second, final = self._run_pair_matrix(ids, formatted, out_dir, RECHECK_FROM_PCT, "TRUYỆN")
        ranked = sorted(final.items(), key=lambda x: -x[1])
        vals = [v for _, v in ranked] or [0.0]
        over = [(p, v) for p, v in ranked if v > sc.MAX_OVERLAP_PCT]
        rep = {
            "nhan": label,
            "so_kich_ban": len(ids),
            "so_cap": len(final),
            "nguong_pct": sc.MAX_OVERLAP_PCT,
            "dat": not over,
            "trung_noi_dung_cao_nhat_pct": vals[0],
            "trung_noi_dung_trung_binh_pct": round(sum(vals) / len(vals), 1),
            "so_cap_vuot_nguong": len(over),
            "cap_giong_nhat": [{"cap": list(p), "pct": v, "lan_1": first[p], "lan_2": second.get(p)} for p, v in ranked[:20]],
        }
        (out_dir / "bao_cao.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        return rep | {"folder": str(out_dir)}
