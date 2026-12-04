# -*- coding: utf-8 -*-
"""
Kho Hạt Giống Đa Ngách Cho Kênh Mexico Ông Già (`es-MX` + `PADRE MX V5.2` 80 Trục):
- 56 cụm từ khóa tìm kiếm thị trường YouTube tiếng Tây Ban Nha Mexico (`8` ngách × `7` từ khóa).
- Xoay vòng tự động `14` từ khóa/lượt qua 4 tầng phủ hết 56 từ khóa không trùng lặp ngách.
- Bộ 48 tín hiệu vật chứng & nghề nghiệp thực tế tại Mexico + liên kết trực tiếp với `padre_v52_diversity` (`80` trục / `545` lựa chọn).
"""

from __future__ import annotations

import hashlib
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .padre_v52_diversity import format_seed_brief_lines, load_portfolio_dna_rows, sample_v52_design_seeds

# Giữ legacy keywords để nâng cấp tự động nếu config cũ còn dùng
LEGACY_DEFAULT_KEYWORDS_V1: List[str] = [
    "historias de padres ancianos mexico",
    "mi hijo me echo de la casa reflexion",
    "drama familiar mexico herencia notario",
]

SEED_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "herencia_notaria",
        "label_vi": "Di chúc, Công chứng (Notaría) & Giấy tờ đất",
        "keywords": [
            "herencia familiar notario mexico historia",
            "mi hijo falsifico la firma de mi casa",
            "testamento padre anciano reflexion",
            "escrituras de la casa hijos ingratos",
            "despojo de casa padre mayor historia",
            "notario publico herencia familia mexico",
            "padre deja testamento sorpresa hijos",
        ],
    },
    {
        "id": "hijos_desagradecidos",
        "label_vi": "Con cái vô ơn, đuổi cha khỏi nhà / viện dưỡng lão",
        "keywords": [
            "mis hijos me corrieron de mi propia casa",
            "padre anciano asilo hijos ingratos historia",
            "me dejaron en la calle mis propios hijos",
            "historia de padre humillado por sus hijos",
            "cumpleanos padre anciano hijos no llegaron",
            "padre trabaja duro hijos lo desprecian",
            "mi hijo se avergonzo de mi en su boda",
        ],
    },
    {
        "id": "nuera_yerno_abuso",
        "label_vi": "Con dâu / Con rể / Thông gia chiếm quyền & khinh thường",
        "keywords": [
            "nuera humilla a su suegro anciano historia",
            "mi yerno quiso quitarme mi taller",
            "consuegra humilla padre pobre reflexion",
            "mi nuera me prohibio ver a mis nietos",
            "cena familiar nuera desprecia al suegro",
            "yerno ambicioso deuda padre anciano",
            "suegro humillado en casa de su hijo",
        ],
    },
    {
        "id": "oficio_dignidad",
        "label_vi": "Nghề gia truyền, Xưởng mộc / Tiệm bánh / Công thức bị cướp",
        "keywords": [
            "padre carpintero taller robado por su hijo",
            "panaderia familiar receta secreta padre",
            "mecanico anciano cliente importante historia",
            "taller herreria padre mayor mexico cuento",
            "negocio familiar hijo quiso vender todo",
            "cocinero anciano fonda tradicional mexico",
            "sastre viejo humillado leccion de vida",
        ],
    },
    {
        "id": "casa_despojo_legal",
        "label_vi": "Bán nhà trái phép, Thế chấp & Đòn bẩy pháp lý sạch",
        "keywords": [
            "hipoteca secreta casa padre anciano",
            "contrato de compraventa fraude familiar",
            "poder notarial revocado historia reflexion",
            "comisariado ejidal tierras padre anciano",
            "renta de local comercial familia conflicto",
            "juicio intestado familia mexico historia",
            "desalojo padre anciano giro inesperado",
        ],
    },
    {
        "id": "salud_cuidado_abandono",
        "label_vi": "Ốm đau, Bỏ rơi bệnh viện IMSS & Người con âm thầm hiếu thảo",
        "keywords": [
            "padre enfermo en hospital nadie lo visito",
            "quien cuido al padre anciano al final",
            "gastos medicos padre mayor hijos huyen",
            "hijo olvidado regreso a cuidar a su padre",
            "hija humilde cuido a su papa en silencio",
            "carta del hospital padre anciano reflexion",
            "abuelo enfermo nieta lo defendio",
        ],
    },
    {
        "id": "secretos_ahorros_deuda",
        "label_vi": "Quỹ tiết kiệm bí mật, Trả nợ thay & Hóa đơn khống",
        "keywords": [
            "ahorros de toda la vida padre mexico",
            "cuenta bancaria secreta padre anciano",
            "pague la deuda de mi hijo en silencio",
            "facturas falsas negocio familiar historia",
            "prestamo del banco a nombre del padre",
            "caja fuerte vieja secreto del abuelo",
            "pension del padre hijos la gastaron",
        ],
    },
    {
        "id": "comunidad_reencuentro",
        "label_vi": "Hàng xóm chứng nhân, Bạn cũ & Phẩm giá trước cộng đồng",
        "keywords": [
            "vecinos defienden a padre anciano mexico",
            "fiesta del pueblo padre humillado verdad",
            "antiguo aprendiz vuelve ayudar al maestro",
            "don ernesto historia reflexion mexico",
            "padre anciano se va del pueblo en silencio",
            "reencuentro emotivo padre e hijo despues de anos",
            "leccion de dignidad padre mayor mexico",
        ],
    },
]

ALL_SEED_CATEGORY_IDS: List[str] = [c["id"] for c in SEED_CATEGORIES]
EXPANDED_TOPIC_KEYWORDS: List[str] = [kw for c in SEED_CATEGORIES for kw in c["keywords"]]
KEYWORD_TO_CATEGORY: Dict[str, str] = {kw: c["id"] for c in SEED_CATEGORIES for kw in c["keywords"]}

MX_DRAMA_PROP_CUES: List[str] = [
    "Escritura pública original guardada en la notaría bajo folio cerrado",
    "Poder notarial limitado solo para trámites administrativos ante el municipio",
    "Libreta de ahorros y pagarés firmados de puño y letra hace doce años",
    "Recibos prediales pagados puntualmente durante treinta años",
    "Contrato de comodato gratuito firmado por diez años sin derecho a venta",
    "Póliza de seguro de vida con beneficiario cambiado en silencio",
    "Cuaderno de recetas y proporciones exactas del obrador de panadería",
    "Facturas de proveedores con sellos fiscales (CFDI) alterados",
    "Bitácora de entregas de maquila firmada por el cliente mayorista",
    "Llave maestra antigua de la bodega trasera del taller mecánico",
    "Certificado parcelario ejidal y acta de asamblea comunal firmada",
    "Contrato de arrendamiento comercial con cláusula de subarriendo prohibido",
    "Expediente clínico y alta hospitalaria firmada por un vecino testigo",
    "Grabadora de casete o respaldo de cámaras de la entrada del negocio",
    "Talonario de transferencias bancarias SPEI desde la cuenta de pensión",
    "Testamento ológrafo depositado ante el Archivo de Notarías del estado",
    "Inventarios anuales de herramienta especializada marcada con iniciales",
    "Carta certificada de requerimiento de pago enviada por el despacho jurídico",
    "Registro público de gravamen o alerta registral preventiva en el inmueble",
    "Recibos de nómina firmados cuando el hijo trabajaba como aprendiz",
    "Contrato de sociedad mercantil con reparto real de acciones 70/30",
    "Caja metálica de caudales oculta bajo el mostrador de la ferretería",
    "Factura original de maquinaria comprada al contado hace quince años",
    "Cuaderno de fiado y cuentas por cobrar de los clientes del barrio",
    "Acta constitutiva original con cláusula de veto del socio fundador",
    "Cita confirmada con el corredor público para avalúo real de bienes",
    "Comprobantes de colegiatura universitaria pagados mediante giros postales",
    "Llave de seguridad de la gaveta donde se guardan las garantías de clientes",
    "Informe contable paralelo guardado por la secretaria veterana",
    "Pagaré avalado sin autorización con falsificación evidente de rúbrica",
    "Permiso municipal de funcionamiento a nombre único del padre",
    "Recibo de liquidación de hipoteca sellado por el banco hace ocho años",
    "Fotografías fechadas de la construcción original hecha por el padre",
    "Boleto de autobús guardado del día en que ninguno de los hijos llegó",
    "Reloj de bolsillo averiado detenido justo en la hora de la discusión",
    "Delantal de cuero curtido o mandil bordado con el nombre del fundador",
    "Libro de quejas y elogios firmado por los clientes fundadores del local",
    "Comprobante de depósito en garantía que la nuera intentó cobrar sola",
    "Acta de matrimonio bajo régimen de separación de bienes",
    "Nota manuscrita de última voluntad respecto a la habitación del patio",
    "Cédula profesional o licencia sanitaria vinculada únicamente al titular",
    "Constancia de situación fiscal actualizada frente al SAT",
    "Póliza de mantenimiento preventivo firmada por el proveedor original",
    "Llave del cuarto de máquinas con candado cambiado sin aviso",
    "Recibo de donación revocable por ingratitud según el Código Civil",
    "Ticket de compra de materiales pagado con los ahorros de emergencia",
    "Carta de recomendación sellada por el patrón antiguo del padre",
    "Carpeta beige sellada con el expediente completo del fideicomiso familiar",
]
JP_DRAMA_PROP_CUES = MX_DRAMA_PROP_CUES  # Giữ tương thích chữ ký với module/test kế thừa


def normalize_seed_categories(raw_cats: Optional[List[str]]) -> List[str]:
    if not raw_cats:
        return list(ALL_SEED_CATEGORY_IDS)
    valid = [c for c in raw_cats if c in ALL_SEED_CATEGORY_IDS]
    return valid or list(ALL_SEED_CATEGORY_IDS)


def get_seed_catalog_info(root_dir: Optional[Path] = None) -> Dict[str, Any]:
    return {
        "categories": [
            {"id": c["id"], "label_vi": c["label_vi"], "keyword_count": len(c["keywords"]), "keywords": list(c["keywords"])}
            for c in SEED_CATEGORIES
        ],
        "total_keywords": len(EXPANDED_TOPIC_KEYWORDS),
        "total_prop_cues": len(MX_DRAMA_PROP_CUES),
        "total_v52_axes": 80,
        "total_v52_options": 545,
    }


def select_rotated_research_keywords(
    pool_keywords: List[str],
    usage_counts: Optional[Dict[str, int]] = None,
    batch_size: int = 14,
    allowed_categories: Optional[List[str]] = None,
    seed_salt: str = "",
) -> Tuple[List[str], Dict[str, int]]:
    clean_pool = [str(k).strip() for k in (pool_keywords or []) if str(k).strip()] or list(EXPANDED_TOPIC_KEYWORDS)
    cats_allowed = set(normalize_seed_categories(allowed_categories)) if allowed_categories is not None else set(ALL_SEED_CATEGORY_IDS)

    filtered = [k for k in clean_pool if KEYWORD_TO_CATEGORY.get(k, ALL_SEED_CATEGORY_IDS[0]) in cats_allowed]
    if not filtered:
        filtered = list(clean_pool)

    counts = dict(usage_counts or {})
    rng = random.Random(int(hashlib.sha256(seed_salt.encode("utf-8")).hexdigest()[:8], 16) if seed_salt else None)

    by_cat: Dict[str, List[str]] = {}
    for kw in filtered:
        cat = KEYWORD_TO_CATEGORY.get(kw, "other")
        by_cat.setdefault(cat, []).append(kw)
    for lst in by_cat.values():
        rng.shuffle(lst)
        lst.sort(key=lambda x: int(counts.get(x, 0)))

    selected: List[str] = []
    target_n = max(1, min(len(filtered), int(batch_size or 14)))
    cat_keys = list(by_cat.keys())
    rng.shuffle(cat_keys)
    while len(selected) < target_n and any(by_cat.values()):
        for ck in cat_keys:
            if len(selected) >= target_n:
                break
            if by_cat[ck]:
                kw = by_cat[ck].pop(0)
                selected.append(kw)
                counts[kw] = int(counts.get(kw, 0)) + 1
    return selected, counts


def build_shuffled_keyword_pack(
    batch_size: int = 14,
    allowed_categories: Optional[List[str]] = None,
    usage_counts: Optional[Dict[str, int]] = None,
    *,
    seed_categories: Optional[List[str]] = None,
    limit: Optional[int] = None,
) -> List[str]:
    eff_cats = seed_categories if seed_categories is not None else allowed_categories
    eff_n = int(limit if limit is not None else batch_size or 14)
    sel, _ = select_rotated_research_keywords(
        EXPANDED_TOPIC_KEYWORDS,
        usage_counts=usage_counts,
        batch_size=eff_n,
        allowed_categories=eff_cats,
        seed_salt=str(random.random()),
    )
    return sel


def allocate_story_seed_cards(
    count: int = 20,
    start_card_id: int = 1,
    seed: int = 20261204,
    root_dir: Optional[Path] = None,
    allowed_categories: Optional[List[str]] = None,
    *,
    branch: Optional[str] = None,
    portfolio_rows: Optional[List[Dict[str, Any]]] = None,
    keywords_pool: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Cấp phát `count` thẻ hạt giống từ bộ PADRE MX V5.2 (80 trục / 545 lựa chọn, không trùng Hard Triple)
    kết hợp phân loại 8 ngách và 48 tín hiệu vật chứng pháp lý Mexico.
    """
    base_root = Path(root_dir) if root_dir else Path(__file__).resolve().parent.parent
    portfolio = portfolio_rows if portfolio_rows is not None else load_portfolio_dna_rows(base_root)
    res = sample_v52_design_seeds(
        base_root,
        count=max(1, min(500, int(count or 20))),
        seed=int(seed) + int(start_card_id or 1),
        branch=branch,
        portfolio_rows=portfolio,
    )
    cats = normalize_seed_categories(allowed_categories)
    cards: List[Dict[str, Any]] = []
    cur_id = int(start_card_id or 1)
    for idx, s_obj in enumerate(res["seeds"]):
        cat_id = cats[idx % len(cats)]
        cat_meta = next((c for c in SEED_CATEGORIES if c["id"] == cat_id), SEED_CATEGORIES[0])
        prop_cue = MX_DRAMA_PROP_CUES[(cur_id - 1 + idx * 7) % len(MX_DRAMA_PROP_CUES)]
        card_code = f"V52-{cur_id:05d}"
        s_copy = dict(s_obj)
        s_copy["diversity_seed_id"] = card_code
        brief = format_seed_brief_lines(s_copy) + f"\n  + Vat chung goi y: {prop_cue}"
        kw_src = keywords_pool or cat_meta.get("keywords") or EXPANDED_TOPIC_KEYWORDS
        kw_es = kw_src[idx % len(kw_src)] if kw_src else ""
        cards.append({
            "card_id": card_code,
            "seed_card_id": card_code,
            "seed_id": cur_id,
            "category_id": cat_id,
            "seed_category": cat_id,
            "category_label_vi": cat_meta["label_vi"],
            "prop_cue": prop_cue,
            "seed_keyword_es": kw_es,
            "v52_seed": s_copy,
            "prompt_brief": brief,
            "seed_summary": brief,
        })
        cur_id += 1
    return cards, cur_id
