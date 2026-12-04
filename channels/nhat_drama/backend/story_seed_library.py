# -*- coding: utf-8 -*-
"""
Kho Hạt Giống Đa Ngách & Bộ Gieo Thẻ Yếu Tố GF(41) (18 trục × 41 lựa chọn = 68.921 thẻ).

Tách riêng mô-đun này để tái sử dụng cho cả Research (xoay vòng 56 từ khóa Nhật
qua 8 nhóm chủ đề) lẫn Generation (gắn 1 Thẻ GF(41) độc bản cho mỗi slot trong
lô 100 tiêu đề -> bảo đảm <= 23% giao nhau cấu trúc giữa bất kỳ 2 thẻ nào).
"""

from __future__ import annotations

import importlib.util
import random
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 7 từ khóa legacy bản cũ (dùng để nhận diện tự động nâng cấp lên 56 từ khóa mới)
LEGACY_DEFAULT_KEYWORDS_V1: List[str] = [
    "義母 感動する話",
    "熟年離婚 朗読",
    "介護 感動する話",
    "家族の秘密 朗読",
    "相続 感動する話",
    "恩返し 再会 感動する話",
    "老後 夫婦 朗読",
]

# 8 nhóm ngách Drama Nhật Bản 50–75 tuổi × 7 từ khóa = 56 từ khóa gốc sạch nhiễu
SEED_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "family_inlaw",
        "label": "Gia đình & Mẹ chồng/Nàng dâu",
        "pillar_hint": "inlaw_betrayal_divorce",
        "keywords": [
            "義母 感動する話",
            "義父 感動する話",
            "嫁姑 感動する話",
            "毒親 絶縁 感動する話",
            "実家 姉妹 格差 朗読",
            "長男の嫁 苦労 スカッと",
            "孫 祖父母 感動する話",
        ],
    },
    {
        "id": "divorce_remarry",
        "label": "Ly hôn muộn & Tái hôn 60+",
        "pillar_hint": "mature_romance",
        "keywords": [
            "熟年離婚 朗読",
            "熟年離婚 スカッと",
            "シニア 再婚 感動する話",
            "浮気 夫 復讐 スカッと",
            "退職金 夫婦 朗読",
            "熟年夫婦 秘密 感動する話",
            "元妻 再会 感動する話",
        ],
    },
    {
        "id": "inheritance_money",
        "label": "Thừa kế, Di chúc & Sổ tiết kiệm",
        "pillar_hint": "domestic_mystery",
        "keywords": [
            "相続 感動する話",
            "遺産相続 トラブル スカッと",
            "遺言書 感動する話",
            "遺品整理 涙 朗読",
            "通帳 秘密 感動する話",
            "実家 土地 相続 朗読",
            "借金 肩代わり 感動する話",
        ],
    },
    {
        "id": "care_medical",
        "label": "Chăm sóc tuổi già & Bệnh viện",
        "pillar_hint": "secret_gratitude",
        "keywords": [
            "介護 感動する話",
            "認知症 親 感動する話",
            "老人ホーム 感動する話",
            "終活 夫婦 感動する話",
            "余命 家族 感動する話",
            "老老介護 涙 朗読",
            "在宅介護 嫁 感動する話",
        ],
    },
    {
        "id": "craft_workplace",
        "label": "Nghề truyền thống, Xưởng thợ & Nghỉ hưu",
        "pillar_hint": "dignity_reversal",
        "keywords": [
            "定年退職 感動する話",
            "老舗 跡継ぎ 感動する話",
            "町工場 職人 感動する話",
            "定年後 再就職 スカッと",
            "個人商店 常連客 感動する話",
            "昔ながらの食堂 涙 朗読",
            "リストラ 再起 感動する話",
        ],
    },
    {
        "id": "gratitude_reunion",
        "label": "Báo ân, Ân nhân, Thầy trò & Hội ngộ",
        "pillar_hint": "secret_gratitude",
        "keywords": [
            "恩返し 再会 感動する話",
            "恩師 卒業生 感動する話",
            "昔の恩人 再会 涙",
            "孤児 育ての親 感動する話",
            "学費 支援 秘密 感動する話",
            "無口な父 秘密 感動する話",
            "約束 十年後 感動する話",
        ],
    },
    {
        "id": "community_rural",
        "label": "Quê hương, Phố cổ, Hàng xóm & Đảo nhỏ",
        "pillar_hint": "domestic_mystery",
        "keywords": [
            "田舎 移住 感動する話",
            "隣人 トラブル スカッと",
            "商店街 復興 感動する話",
            "ローカル線 感動する話",
            "雪国 助け合い 感動する話",
            "アパート 大家 感動する話",
            "漁師町 家族 感動する話",
        ],
    },
    {
        "id": "senior_dignity",
        "label": "Tự tôn tuổi già & Lật kèo khinh thường",
        "pillar_hint": "dignity_reversal",
        "keywords": [
            "高齢者 見返す スカッと",
            "年金暮らし 節約 感動する話",
            "おひとり様 老後 感動する話",
            "見た目で判断 スカッと",
            "ボロボロ 服 正体 スカッと",
            "ゴミ屋敷 遺品 感動する話",
            "60代 人生やり直し 朗読",
        ],
    },
]

CATEGORY_MAP: Dict[str, Dict[str, Any]] = {c["id"]: c for c in SEED_CATEGORIES}
ALL_SEED_CATEGORY_IDS: List[str] = [c["id"] for c in SEED_CATEGORIES]

# Tạo danh sách xen kẽ đều 8 ngách để mỗi dòng đầu tiên đã phủ đủ mọi chủ đề
def _build_interleaved_keywords() -> List[str]:
    out: List[str] = []
    max_len = max(len(c["keywords"]) for c in SEED_CATEGORIES)
    for r in range(max_len):
        for cat in SEED_CATEGORIES:
            kws = cat["keywords"]
            if r < len(kws):
                out.append(kws[r])
    return out


EXPANDED_TOPIC_KEYWORDS: List[str] = _build_interleaved_keywords()

KEYWORD_TO_CATEGORY: Dict[str, str] = {
    kw: cat["id"]
    for cat in SEED_CATEGORIES
    for kw in cat["keywords"]
}

# 48 vật chứng / tín hiệu đời thực đa dạng của Nhật (tránh lặp mãi một mô-típ sổ tiết kiệm)
JP_DRAMA_PROP_CUES: List[str] = [
    "古い木製看板の裏面の署名 (chữ ký khắc sau biển gỗ cửa tiệm cũ)",
    "金継ぎで直された夫婦湯呑み (chén trà sứ hàn vàng kintsugi)",
    "夜行バスの古い半券とメモ (cuống vé xe buýt đêm kẹp mẩu giấy)",
    "町工場の30年分のタイムカード束 (xấp thẻ chấm công 30 năm của xưởng)",
    "秘伝出汁の手書き帳面 (cuốn sổ viết tay công thức nước dùng)",
    "旧国民健康保険証と折れたメガネ (thẻ bảo hiểm cũ và gọng kính sứt)",
    "桐箪笥の最下段にある合鍵 (chìa khóa dự phòng dưới đáy tủ gỗ hông)",
    "病院待合室で落ちていた診察袋 (túi phiếu khám bệnh đánh rơi ở phòng chờ)",
    "商店街の福引半券に書かれた電話番号 (cuống phiếu bốc thăm phố chợ có ghi số)",
    "卒業アルバム最後の頁の鉛筆書き (dòng bút chì trang cuối kỷ yếu)",
    "漁協組合員証と色褪せた乗船名簿 (thẻ ngư dân và sổ ra khơi ố màu)",
    "手編みの紺色座布団に縫い込まれた封書 (phong thư khâu trong chiếc đệm ngồi dệt tay)",
    "温泉宿の下足札の裏の刻印 (dấu khắc sau thẻ gỗ giữ giày quán trọ suối khoáng)",
    "ピアノ調律師の古い音叉と点検記録 (chiếc âm thoa cũ của thợ lên dây đàn)",
    "大工道具箱の鉋（かんな）の銘 (tên thợ khắc trên chiếc bào gỗ cổ)",
    "借家契約書の欄外に書かれた特約 (điều khoản viết tay bên lề hợp đồng thuê nhà)",
    "ローカル線の廃駅記念切符 (vé kỷ niệm ga tàu địa phương đã ngưng chạy)",
    "曲げわっぱの弁当箱の蓋裏の日付 (ngày tháng khắc dưới nắp hộp bento gỗ tuyết tùng)",
    "仏壇の奥に隠されていた漆塗りの小箱 (hộp sơn mài nhỏ sau bàn thờ gia tiên)",
    "郵便局の青い定額貯金証書の控え (bản sao sổ tiết kiệm kỳ hạn xanh bưu điện)",
    "認知症の父が毎日握りしめる折れた竹定規 (thước tre gãy người cha lú lẫn luôn cầm)",
    "介護日誌の余白に残った感謝の一行 (dòng cảm ơn ngắn bên lề nhật ký chăm sóc)",
    "古い写真館のガラス乾板ケース (hộp phim âm bản kính tại tiệm ảnh cổ)",
    "豆腐屋の木桶に残る焦げ跡 (vết cháy cạnh thùng gỗ ép đậu phụ)",
    "老舗蕎麦屋の出前用自転車の鈴 (chuông xe đạp giao mì soba đời cũ)",
    "退職日に返却された古い社員章 (huy hiệu nhân viên cũ được trả lại ngày về hưu)",
    "山あいの診療所の錆びた聴診器 (ống nghe rỉ sét của trạm xá vùng núi)",
    "酒蔵の麹蓋に書かれた先代の言葉 (lời tiền bối viết trên khay ủ men rượu sake)",
    "公民館の寄付者芳名板から消された名前 (tên bị bôi mờ trên bảng vàng đóng góp nhà văn hóa)",
    "夜間警備員の懐中電灯に貼られた家族写真 (ảnh gia đình dán trên đèn pin bảo vệ đêm)",
    "古書店の書棚から落ちた未投函の絵葉書 (bưu thiếp chưa từng gửi rơi ra từ sách cũ)",
    "和菓子屋の古い木型（菓子型）の欠け (vết sứt trên khuôn gỗ ép bánh wagashi)",
    "アパート管理人室の合鍵ボードの赤札 (thẻ đỏ trên bảng chìa khóa phòng quản lý trọ)",
    "病院の売店で買った使いかけの数珠 (chuỗi tràng hạt cũ mua ở căng-tin bệnh viện)",
    "茶畑の境界標の脇に埋まっていた錫の茶筒 (hộp trà thiếc chôn cạnh cột mốc đồi chè)",
    "商店街ラジオ体操の古い出席スタンプカード (thẻ điểm danh thể dục buổi sáng phố chợ)",
    "義母が嫁入り道具として残した藍染の暖簾 (tấm rèm cửa nhuộm chàm hồi môn của mẹ chồng)",
    "船大工の墨壺と途切れた設計線 (bình mực thợ đóng thuyền và nét vẽ dang dở)",
    "図書館で借りたまま三十年返せなかった本 (cuốn sách thư viện chưa kịp trả suốt 30 năm)",
    "雪国の駅長室に残る手動転轍機の記録簿 (sổ tay bẻ ghi tàu hỏa bằng tay vùng tuyết)",
    "離婚届の証人欄に書かれた見知らぬ筆跡 (nét chữ người làm chứng lạ trên đơn ly hôn)",
    "養蜂家の燻煙器とラベルのない蜂蜜瓶 (hũ mật ong không nhãn của lão nông nuôi ong)",
    "老人ホームの掲示板に貼られた季節外れの俳句 (bài thơ haiku trái mùa trên bảng tin dưỡng lão)",
    "商店街の閉店セールで最後まで売れ残った陶器 (bộ bát đĩa ế cuối cùng ngày thanh lý tiệm)",
    "家族に内緒で払い続けていた奨学金の完済通知 (thông báo trả hết học bổng bí mật suốt nhiều năm)",
    "古いミシンの引き出しに隠れた子どもの描いた似顔絵 (bức vẽ nguệch ngoạc cất trong ngăn kéo máy khâu)",
    "離島フェリーの欠航連絡黒板の走り書き (nét phấn viết vội trên bảng báo hủy chuyến phà)",
    "遺品整理で見つかった金額ゼロの無記名領収書 (tờ biên lai trống số tiền tìm thấy lúc dọn di vật)",
]

# Nguồn dự phòng nếu môi trường đóng gói thiếu adas_skills/01_story_title_history/data_v2
_FALLBACK_AXES: List[Tuple[str, str, List[str]]] = [
    ("A01", "DÒNG TRUYỆN", ["Nghề truyền thống trước áp lực đổi mới", "Gia đình nhiều thế hệ hóa giải rạn nứt", "Báo ân âm thầm suốt nhiều thập kỷ", "Tái thiết cuộc đời ở tuổi xế chiều", "Vạch trần toan tính lợi dụng người cao tuổi"]),
    ("A02", "XUNG ĐỘT", ["Giữ nguyên tắc nghề vs áp lực lợi nhuận", "Con muốn đưa cha mẹ lên viện dưỡng lão vs cha mẹ bám quê", "Tranh chấp thừa kế giữa các anh em", "Hiểu lầm kéo dài hàng chục năm giữa cha con", "Đối thủ coi thường người thợ lớn tuổi"]),
    ("A03", "KẾT CỤC", ["Người bị hại rời đi thanh thản dựng lại cuộc sống", "Sự thật sáng tỏ, kẻ trục lợi mất hết uy tín", "Tha thứ muộn màng đầy lắng đọng", "Người bị xem thường trở thành trụ cột được kính trọng"]),
    ("A04", "QUAN HỆ", ["Mẹ chồng và nàng dâu cùng gánh cửa hàng cũ", "Vợ chồng kết hôn 35 năm bước vào nghỉ hưu", "Cha thợ mộc bảo thủ và con rể/con trai", "Hai chị em gái cách biệt lối sống", "Ân nhân ẩn danh và người được giúp đỡ năm xưa"]),
    ("A05", "NGHỀ / THẾ GIỚI", ["Xưởng gốm thủ công", "Quán ăn nhỏ khu phố cổ", "Nhà trọ suối khoáng vùng núi", "Xưởng cơ khí chính xác", "Tiệm ảnh cũ", "Tuyến đường sắt địa phương", "Xưởng đậu phụ dậy 3h sáng", "Bến cá & hợp tác xã ven vịnh"]),
    ("A06", "BIẾN CỐ", ["Thông báo thu hồi mặt bằng trong 30 ngày", "Đợt bão tuyết cô lập cả vùng", "Giấy triệu tập/họp gia đình phân chia tài sản", "Bệnh tình sa sút trí tuệ bất ngờ trở nặng", "Khách hàng lớn đột ngột hủy hợp đồng lâu năm"]),
    ("A11", "VẬT TÍN HIỆU", ["Đồ vật gia truyền bị sứt mẻ", "Cuốn sổ tay cũ ghi công thức hoặc nợ nần", "Tấm biển hiệu gỗ phai chữ", "Chìa khóa đồng cửa kho cũ"]),
    ("A18", "VÙNG MIỀN", ["Phố cổ Kyoto / Kanazawa", "Làng chài biển Nhật Bản", "Thị trấn công nghiệp vùng Tokai", "Vùng núi tuyết Shinshu", "Hòn đảo nhỏ biển Seto"]),
]


_CARD_MOD_LOCK = threading.Lock()
_STORY_CARDS_MOD: Any = None
_STORY_CARDS_CHECKED = False


def _load_story_cards_module(root_dir: Optional[Path] = None) -> Any:
    """Nạp động `story_cards.py` từ `adas_skills/01_story_title_history/scripts/story_cards.py` (an toàn thread)."""
    global _STORY_CARDS_MOD, _STORY_CARDS_CHECKED
    with _CARD_MOD_LOCK:
        if _STORY_CARDS_CHECKED:
            return _STORY_CARDS_MOD
        _STORY_CARDS_CHECKED = True
        candidates: List[Path] = []
        if root_dir is not None:
            candidates.append(Path(root_dir) / "adas_skills" / "01_story_title_history" / "scripts" / "story_cards.py")
        here = Path(__file__).resolve().parent.parent
        candidates.append(here / "adas_skills" / "01_story_title_history" / "scripts" / "story_cards.py")
        for cand in candidates:
            if cand.exists():
                try:
                    spec = importlib.util.spec_from_file_location("adas_story_cards_v2", str(cand))
                    if spec and spec.loader:
                        mod = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(mod)  # type: ignore[union-attr]
                        # Khởi tạo pool ngay để kiểm chứng data_v2 đầy đủ
                        mod.get_pool()
                        _STORY_CARDS_MOD = mod
                        return _STORY_CARDS_MOD
                except Exception:
                    _STORY_CARDS_MOD = None
        return None


def get_seed_catalog_info(root_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Trả về thông tin tổng quan kho hạt giống & kho thẻ GF(41) cho Frontend / Diagnostics."""
    mod = _load_story_cards_module(root_dir)
    gf_ready = mod is not None
    max_cards = int(getattr(mod, "MAX_CARD_ID", 68921)) if mod else 68921
    pool_ver = ""
    axes_cnt = 18
    if mod:
        try:
            pl = mod.get_pool()
            pool_ver = str(getattr(pl, "version", "") or "")
            axes_cnt = len(getattr(pl, "axes", []) or []) or 18
        except Exception:
            pass
    return {
        "categories": [
            {
                "id": c["id"],
                "label": c["label"],
                "pillar_hint": c["pillar_hint"],
                "count": len(c["keywords"]),
                "keywords": list(c["keywords"]),
            }
            for c in SEED_CATEGORIES
        ],
        "total_default_keywords": len(EXPANDED_TOPIC_KEYWORDS),
        "interleaved_keywords": list(EXPANDED_TOPIC_KEYWORDS),
        "props_count": len(JP_DRAMA_PROP_CUES),
        "gf41_enabled": gf_ready,
        "gf41_max_cards": max_cards,
        "gf41_axes_count": axes_cnt,
        "gf41_pool_version": pool_ver or "fallback",
        "max_overlap_pct": 23 if gf_ready else 25,
    }


def normalize_seed_categories(raw_cats: Optional[Sequence[str]]) -> List[str]:
    if raw_cats is None:
        return list(ALL_SEED_CATEGORY_IDS)
    picked = [str(c).strip() for c in raw_cats if str(c).strip() in CATEGORY_MAP]
    return picked or list(ALL_SEED_CATEGORY_IDS)


def filter_keywords_by_categories(
    keywords: Sequence[str],
    seed_categories: Optional[Sequence[str]] = None,
) -> List[str]:
    """Lọc từ khóa theo nhóm chủ đề; từ khóa tự nhập ngoài danh mục vẫn luôn được giữ."""
    enabled = set(normalize_seed_categories(seed_categories))
    out: List[str] = []
    seen = set()
    all_enabled = len(enabled) == len(ALL_SEED_CATEGORY_IDS)
    for raw in keywords:
        kw = str(raw or "").strip()
        if not kw or kw in seen:
            continue
        cat_id = KEYWORD_TO_CATEGORY.get(kw)
        if cat_id is None or all_enabled or cat_id in enabled:
            seen.add(kw)
            out.append(kw)
    if not out:
        for cat in SEED_CATEGORIES:
            if cat["id"] in enabled:
                for kw in cat["keywords"]:
                    if kw not in seen:
                        seen.add(kw)
                        out.append(kw)
    return out or list(EXPANDED_TOPIC_KEYWORDS[:14])


def build_shuffled_keyword_pack(
    *,
    seed_categories: Optional[Sequence[str]] = None,
    count: int = 56,
    custom_keywords: Optional[Sequence[str]] = None,
    rng_seed: Optional[int] = None,
) -> List[str]:
    """Trộn xen kẽ đều các từ khóa hạt giống theo những nhóm chủ đề đang bật."""
    enabled = normalize_seed_categories(seed_categories)
    rng = random.Random(rng_seed) if rng_seed is not None else random.Random()
    buckets: List[List[str]] = []
    seen = set()

    # Giữ từ khóa tùy chỉnh người dùng tự thêm ở đầu
    custom_bucket: List[str] = []
    for raw in custom_keywords or []:
        kw = str(raw or "").strip()
        if kw and kw not in KEYWORD_TO_CATEGORY and kw not in seen:
            seen.add(kw)
            custom_bucket.append(kw)
    if custom_bucket:
        rng.shuffle(custom_bucket)
        buckets.append(custom_bucket)

    cat_order = list(enabled)
    rng.shuffle(cat_order)
    for cid in cat_order:
        cat = CATEGORY_MAP.get(cid)
        if not cat:
            continue
        kws = [k for k in cat["keywords"] if k not in seen]
        rng.shuffle(kws)
        if kws:
            buckets.append(kws)
            seen.update(kws)

    interleaved: List[str] = []
    idx = 0
    target_n = max(1, int(count or 56))
    while len(interleaved) < target_n:
        progressed = False
        for b in buckets:
            if idx < len(b):
                interleaved.append(b[idx])
                progressed = True
                if len(interleaved) >= target_n:
                    break
        if not progressed:
            break
        idx += 1
    return interleaved


def select_rotated_research_keywords(
    all_keywords: Sequence[str],
    *,
    seed_categories: Optional[Sequence[str]] = None,
    history_counts: Optional[Dict[str, int]] = None,
    batch_size: int = 14,
    rotate: bool = True,
) -> Tuple[List[str], Dict[str, int], Dict[str, Any]]:
    """
    Chọn `batch_size` (12–15, mặc định 14) từ khóa xoay vòng phủ đều các ngách cho 1 lượt Research.
    Ưu tiên những từ khóa có số lần quét thấp nhất (chưa quét lần nào luôn đi trước).
    """
    filtered = filter_keywords_by_categories(all_keywords, seed_categories=seed_categories)
    counts: Dict[str, int] = dict(history_counts or {})
    if not rotate or len(filtered) <= max(1, int(batch_size)):
        chosen = list(filtered)
        for kw in chosen:
            counts[kw] = int(counts.get(kw, 0)) + 1
        return chosen, counts, {
            "rotated": False,
            "pool_size": len(filtered),
            "selected_count": len(chosen),
            "categories_covered": sorted({KEYWORD_TO_CATEGORY.get(k, "custom") for k in chosen}),
        }

    # Phân tầng theo số lần đã quét (`tier = count`) để toàn bộ từ khóa chưa quét (tier 0)
    # được dùng hết xen kẽ qua các ngách trước khi quay lại từ khóa ở tier cao hơn.
    by_tier_cat: Dict[int, Dict[str, List[str]]] = {}
    for pos, kw in enumerate(filtered):
        tier = int(counts.get(kw, 0))
        cid = KEYWORD_TO_CATEGORY.get(kw, "custom")
        by_tier_cat.setdefault(tier, {}).setdefault(cid, []).append(kw)

    chosen: List[str] = []
    chosen_set = set()
    limit_n = max(1, int(batch_size))
    for tier in sorted(by_tier_cat.keys()):
        if len(chosen) >= limit_n:
            break
        cat_buckets = by_tier_cat[tier]
        # Ưu tiên nhóm custom + các ngách còn nhiều từ khóa chưa quét ở tier này nhất
        cat_keys = sorted(
            cat_buckets.keys(),
            key=lambda c: (0 if c == "custom" else 1, -len(cat_buckets[c]), c),
        )
        round_idx = 0
        while len(chosen) < limit_n:
            moved = False
            for cid in cat_keys:
                kws = cat_buckets[cid]
                if round_idx < len(kws):
                    kw = kws[round_idx]
                    if kw not in chosen_set:
                        chosen.append(kw)
                        chosen_set.add(kw)
                        moved = True
                        if len(chosen) >= limit_n:
                            break
            if not moved:
                break
            round_idx += 1

    for kw in chosen:
        counts[kw] = int(counts.get(kw, 0)) + 1

    return chosen, counts, {
        "rotated": True,
        "pool_size": len(filtered),
        "selected_count": len(chosen),
        "categories_covered": sorted({KEYWORD_TO_CATEGORY.get(k, "custom") for k in chosen}),
        "cycle_min_count": min((counts.get(k, 1) for k in chosen), default=1),
    }


def _fallback_card(card_id: int) -> Dict[str, Any]:
    cid = max(1, int(card_id))
    elements = []
    for i, (code, name, vals) in enumerate(_FALLBACK_AXES):
        val = vals[(cid - 1 + i * 7) % len(vals)]
        elements.append({"code": code, "name": name, "weight": 10, "value": val})
    return {
        "card_id": cid,
        "ma_id": f"F{cid:05d}",
        "pool_version": "fallback",
        "has_secret": (cid % 3 == 0),
        "elements": elements,
        "title_style": "Mở bằng chi tiết đời thực + câu hỏi mở sâu sắc",
        "names": {
            "ho": ["高橋", "佐藤", "鈴木", "山本"],
            "nu_gia": ["文子", "和子"],
            "nam_gia": ["正雄", "幸夫"],
            "nu_trung": ["由美", "真由美"],
            "nam_trung": ["誠", "健一"],
        },
    }


def _compact_axis_map(card: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for el in card.get("elements") or []:
        code = str(el.get("code") or "").strip()
        val = str(el.get("value") or "").strip()
        if code and val:
            out[code] = val
    return out


def allocate_story_seed_cards(
    count_n: int,
    *,
    start_card_id: int = 1,
    seed_categories: Optional[Sequence[str]] = None,
    keywords_pool: Optional[Sequence[str]] = None,
    root_dir: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Cấp phát `count_n` Thẻ Yếu Tố GF(41) liên tiếp (cùng kho 68.921 thẻ, <=23% trùng giữa
    MỌI cặp thẻ), kèm nhóm chủ đề, từ khóa hạt giống Nhật & vật tín hiệu đời thực đa dạng.
    Trả về `(list_cards, next_card_id_to_persist)`.
    """
    mod = _load_story_cards_module(root_dir)
    max_cid = int(getattr(mod, "MAX_CARD_ID", 68921)) if mod else 68921
    cur_cid = int(start_card_id or 1)
    if cur_cid < 1 or cur_cid > max_cid:
        cur_cid = ((cur_cid - 1) % max_cid) + 1

    enabled_cats = normalize_seed_categories(seed_categories)
    clean_pool = filter_keywords_by_categories(
        list(keywords_pool or EXPANDED_TOPIC_KEYWORDS),
        seed_categories=enabled_cats,
    )
    kw_by_cat: Dict[str, List[str]] = {}
    for kw in clean_pool:
        cid = KEYWORD_TO_CATEGORY.get(kw, "custom")
        kw_by_cat.setdefault(cid, []).append(kw)

    cards: List[Dict[str, Any]] = []
    prop_n = len(JP_DRAMA_PROP_CUES)
    for idx in range(max(1, int(count_n))):
        cid_now = ((cur_cid - 1 + idx) % max_cid) + 1
        raw_card = mod.make_card(cid_now) if mod else _fallback_card(cid_now)
        ax = _compact_axis_map(raw_card)

        cat_id = enabled_cats[idx % len(enabled_cats)]
        cat_info = CATEGORY_MAP.get(cat_id, {})
        cat_label = str(cat_info.get("label") or cat_id)
        cat_kws = kw_by_cat.get(cat_id) or kw_by_cat.get("custom") or clean_pool or EXPANDED_TOPIC_KEYWORDS
        slot_kw = cat_kws[(idx // max(1, len(enabled_cats))) % len(cat_kws)]

        # gcd(19, 48) == 1 -> mỗi chu kỳ 48 thẻ liên tiếp đi qua ĐỦ TẤT CẢ 48 vật chứng khác nhau
        cid_zero = cid_now - 1
        prop_cue = JP_DRAMA_PROP_CUES[(cid_zero * 19 + (cid_zero // prop_n) * 11) % prop_n]
        names_d = raw_card.get("names") or {}
        ho_list = names_d.get("ho") or ["高橋", "鈴木"]
        nu_list = (names_d.get("nu_gia") or []) + (names_d.get("nu_trung") or [])
        nam_list = (names_d.get("nam_gia") or []) + (names_d.get("nam_trung") or [])
        names_hint = f"Họ {'/'.join(ho_list[:2])}; nữ {'/'.join(nu_list[:2])}; nam {'/'.join(nam_list[:2])}"

        summary_brief = (
            f"[{raw_card['ma_id']} | Ngách: {cat_label}] "
            f"Nghề/Thế giới: {ax.get('A05', '')} | Quan hệ: {ax.get('A04', '')} | "
            f"Động lực: {ax.get('A01', '')} | Xung đột: {ax.get('A02', '')} | "
            f"Biến cố: {ax.get('A06', '')} | Bước ngoặt: {ax.get('A08', '')} | "
            f"Vật/Tín hiệu: {ax.get('A11', '')} + ({prop_cue}) | "
            f"Kết: {ax.get('A03', '')} | Bối cảnh/Mùa: {ax.get('A18', '')} ({ax.get('A17', '')}) | "
            f"Tên gợi ý: {names_hint} | Kiểu tiêu đề: {raw_card.get('title_style', '')} | "
            f"Từ khóa: {slot_kw}"
        )
        cards.append(
            {
                "card_id": cid_now,
                "seed_card_id": str(raw_card["ma_id"]),
                "seed_category": cat_id,
                "seed_category_label": cat_label,
                "seed_keyword_ja": slot_kw,
                "seed_prop_cue": prop_cue,
                "seed_names_hint": names_hint,
                "seed_world": ax.get("A05", ""),
                "seed_relation": ax.get("A04", ""),
                "seed_conflict": ax.get("A02", ""),
                "seed_trigger": ax.get("A06", ""),
                "seed_twist": ax.get("A08", ""),
                "seed_ending": ax.get("A03", ""),
                "seed_signal": ax.get("A11", ""),
                "seed_region": ax.get("A18", ""),
                "seed_season": ax.get("A17", ""),
                "seed_title_style": str(raw_card.get("title_style") or ""),
                "seed_has_secret": bool(raw_card.get("has_secret", False)),
                "seed_summary": summary_brief,
            }
        )

    next_cid = ((cur_cid - 1 + max(1, int(count_n))) % max_cid) + 1
    return cards, next_cid
