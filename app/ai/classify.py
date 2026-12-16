"""Issue classification + severity.

Signal fusion (all explainable):
  1. CLIP zero-shot on the photo (prompt ensemble per category)          -> p_img
  2. Citizen note: multilingual keyword lexicon (+ e5 zero-shot if loaded) -> p_txt
  p = (1 - w) * p_img + w * p_txt,  w = 0.35 with keyword evidence, 0.2 with only e5, 0 without a note.

Safety bias: if the model is not sure but an open manhole / live wire is plausible, the report is
treated as danger-to-life until an officer clears it. "I'm not sure" is reported, never hidden.
"""
from __future__ import annotations

import threading

import numpy as np

from .. import config
from . import lexicon
from . import models

CLASS_PROMPTS: dict[str, list[str]] = {
    "pothole": ["a photo of a pothole in an asphalt road", "a damaged road with a deep hole",
                "a broken road surface with a pit full of gravel", "a pothole filled with muddy water on a street"],
    "open_manhole": ["a photo of an open manhole on a street", "an uncovered sewer manhole in the road",
                     "a missing manhole cover leaving a deep round hole", "an open drain chamber on a footpath"],
    "live_wire": ["a photo of a fallen electric wire on a road", "electric cables hanging low over a street",
                  "a snapped power line lying on the ground", "sparking electrical wires on a pole"],
    "waterlogging": ["a photo of a flooded road", "a waterlogged underpass with vehicles in water",
                     "a street submerged in rain water", "knee deep water on a city road"],
    "garbage": ["a photo of a garbage dump on the roadside", "an overflowing garbage bin on a street",
                "a pile of plastic waste and trash", "litter and rubbish dumped in an open plot"],
    "streetlight": ["a photo of a broken street light pole", "a dark street at night with a street lamp not working",
                    "a damaged street lamp", "a street light pole with a broken lamp"],
    "fallen_tree": ["a photo of a fallen tree blocking a road", "a large tree branch fallen on a street",
                    "an uprooted tree lying on vehicles", "a tree collapsed across a road"],
    "other": ["a photo of a broken footpath", "a photo of a damaged public property in a city",
              "a photo of an illegal encroachment on a footpath", "a photo of a broken road divider"],
}
NOT_CIVIC_PROMPTS = ["a selfie of a person", "a photo of food on a plate", "a photo of an indoor room",
                     "a screenshot of a mobile phone app", "a cartoon illustration", "a photo of a document with text",
                     "a photo of a pet animal at home"]
STOCK_PROMPTS = ["a stock photo with a watermark", "an image with text overlay from a news website",
                 "a professional edited stock image"]
CANDID_PROMPTS = ["a candid smartphone photo taken on a street", "an amateur mobile phone photo of a road"]

CATEGORY_DESCRIPTIONS: dict[str, str] = {
    "pothole": "pothole, broken road, hole in the road surface",
    "open_manhole": "open manhole, drain cover missing, uncovered sewer",
    "live_wire": "fallen live electric wire, sparking cable, electric shock danger",
    "waterlogging": "flooded road, waterlogging, water standing on the street or underpass",
    "garbage": "garbage dump, trash, overflowing waste bin",
    "streetlight": "street light not working, dark street, broken lamp",
    "fallen_tree": "fallen tree or branch blocking the road",
    "other": "other civic problem, broken footpath, damaged public property",
}

_prompt_lock = threading.Lock()
_class_emb: np.ndarray | None = None      # (n_classes, d) CLIP text embeddings, mean over prompt ensemble
_not_civic_emb: np.ndarray | None = None
_stock_emb: np.ndarray | None = None
_candid_emb: np.ndarray | None = None
_desc_emb: np.ndarray | None = None       # e5 embeddings of CATEGORY_DESCRIPTIONS


def _mean_emb(enc, prompts: list[str]) -> np.ndarray:
    e = enc(prompts).mean(axis=0)
    return e / np.linalg.norm(e)


def prepare_prompt_embeddings() -> None:
    """Text prompts are fixed, so their embeddings are computed once and cached."""
    global _class_emb, _not_civic_emb, _stock_emb, _candid_emb, _desc_emb
    with _prompt_lock:
        clip = models.clip.get()
        if clip is not None and _class_emb is None:
            _class_emb = np.stack([_mean_emb(clip.encode_texts, CLASS_PROMPTS[c]) for c in config.CATEGORY_KEYS])
            _not_civic_emb = _mean_emb(clip.encode_texts, NOT_CIVIC_PROMPTS)
            _stock_emb = _mean_emb(clip.encode_texts, STOCK_PROMPTS)
            _candid_emb = _mean_emb(clip.encode_texts, CANDID_PROMPTS)
        e5 = models.text.get()
        if e5 is not None and _desc_emb is None:
            _desc_emb = e5.encode([CATEGORY_DESCRIPTIONS[c] for c in config.CATEGORY_KEYS])


def _softmax(x: np.ndarray) -> np.ndarray:
    x = x - x.max()
    e = np.exp(x)
    return e / e.sum()


_fewshot_key = None
_fewshot: tuple[np.ndarray, dict] | None = None     # (class embeddings blended with examples, counts)


def fewshot_class_embeddings() -> tuple[np.ndarray, dict]:
    """Few-shot adaptation from officer-confirmed labels (Tip-Adapter style prototype blending):
        class_c = normalize(text_c + lambda_c * mean(confirmed photo embeddings of c)),  lambda_c = min(1.5, n_c / 5)
    With no labels this is exactly the zero-shot classifier; every correction pulls the class towards real
    local photos. Recomputed only when labels change."""
    global _fewshot_key, _fewshot
    from .. import db
    key = tuple(db.q1("SELECT COUNT(*) n, COALESCE(MAX(id), 0) m FROM reports WHERE label IS NOT NULL "
                      "AND img_emb_kind = ?", (models.ClipWrapper.kind,)))
    if _fewshot is not None and key == _fewshot_key:
        return _fewshot
    embs = _class_emb.copy()
    counts: dict[str, int] = {}
    rows = db.q("SELECT label, img_emb FROM reports WHERE label IS NOT NULL AND img_emb_kind = ?",
                (models.ClipWrapper.kind,))
    by: dict[str, list] = {}
    for r in rows:
        if r["label"] in config.CATEGORY_KEYS:
            by.setdefault(r["label"], []).append(db.blob_to_emb(r["img_emb"]))
    for c, vs in by.items():
        i = config.CATEGORY_KEYS.index(c)
        proto = np.mean(vs, axis=0)
        proto /= np.linalg.norm(proto)
        lam = min(1.5, len(vs) / 5)
        e = embs[i] + lam * proto
        embs[i] = e / np.linalg.norm(e)
        counts[c] = len(vs)
    _fewshot_key, _fewshot = key, (embs, counts)
    return _fewshot


def image_probs(img_emb: np.ndarray) -> dict | None:
    """CLIP zero-shot (+ few-shot from officer labels). Returns category probs plus 'not a civic photo'
    and 'stock image' probabilities."""
    if _class_emb is None:
        prepare_prompt_embeddings()
    if _class_emb is None or img_emb is None:
        return None
    class_emb, shots = fewshot_class_embeddings()
    logits = 100.0 * np.concatenate([class_emb @ img_emb, [_not_civic_emb @ img_emb]])   # CLIP logit scale
    p = _softmax(logits)
    p_cat = p[:-1] / p[:-1].sum()
    stock = _softmax(100.0 * np.array([_stock_emb @ img_emb, _candid_emb @ img_emb]))[0]
    return {"p": p_cat, "not_civic": float(p[-1]), "stock": float(stock), "fewshot": shots}


def text_probs(texts: list[str], txt_emb: np.ndarray | None) -> dict:
    """Keyword lexicon first; e5 zero-shot as a softer second opinion."""
    joined = " \n ".join(t for t in texts if t)
    scan = lexicon.scan(joined)
    n = len(config.CATEGORY_KEYS)
    lex = np.zeros(n, dtype=np.float32)
    for i, c in enumerate(config.CATEGORY_KEYS):
        lex[i] = len(scan["categories"].get(c, []))
    has_lex = lex.sum() > 0
    p_lex = (lex + 0.1) / (lex + 0.1).sum() if has_lex else None

    p_e5 = None
    if txt_emb is not None and _desc_emb is not None and joined.strip() and txt_emb.shape[0] == _desc_emb.shape[1]:
        p_e5 = _softmax((_desc_emb @ txt_emb) / 0.02)      # e5 cosine sims are tightly packed -> low temperature

    if p_lex is not None and p_e5 is not None:
        p, weight, source = 0.7 * p_lex + 0.3 * p_e5, 0.35, "keywords+e5"
    elif p_lex is not None:
        p, weight, source = p_lex, 0.35, "keywords"
    elif p_e5 is not None:
        p, weight, source = p_e5, 0.20, "e5"
    else:
        p, weight, source = None, 0.0, None
    return {"p": p, "weight": weight, "source": source, "scan": scan}


def classify(img_emb: np.ndarray | None, img_emb_kind: str | None, texts: list[str],
             txt_emb: np.ndarray | None) -> dict:
    keys = config.CATEGORY_KEYS
    n = len(keys)
    img = image_probs(img_emb) if img_emb_kind == models.ClipWrapper.kind else None
    txt = text_probs(texts, txt_emb)

    reasons: list[str] = []
    clip_name = "CLIP + %d officer examples" % sum(img["fewshot"].values()) if img and img["fewshot"] else "CLIP"
    if img is not None and txt["p"] is not None:
        w = txt["weight"]
        p = (1 - w) * img["p"] + w * txt["p"]
        source = f"photo ({clip_name}) + note ({txt['source']})"
    elif img is not None:
        p, source = img["p"], f"photo ({clip_name})"
    elif txt["p"] is not None:
        p, source = txt["p"], f"note only ({txt['source']}) - image model unavailable"
    else:
        p, source = np.full(n, 1.0 / n), "no usable signal"
        reasons.append("Image model unavailable and no note - needs a human to classify")

    order = np.argsort(-p, kind="stable")
    top, second = int(order[0]), int(order[1])
    confidence = float(p[top])
    uncertain = confidence < config.CLS_UNCERTAIN_TOP or (confidence - float(p[second])) < config.CLS_UNCERTAIN_MARGIN
    category = keys[top]
    has_signal = img is not None or txt["p"] is not None
    if not has_signal:            # nothing to go on: say so instead of picking an arbitrary category
        category, confidence, uncertain = "other", 0.0, True

    not_civic = img["not_civic"] if img else 0.0
    if not_civic > 0.5:
        uncertain = True
        reasons.append(f"Photo may not show a street issue (p={not_civic:.2f})")

    # ---- danger-to-life ----
    danger, danger_reason = False, None
    cat_cfg = config.CATEGORIES[category]
    if cat_cfg["danger"] and not uncertain:
        danger, danger_reason = True, f"{cat_cfg['label']} - danger to life"
    p_danger = float(p[keys.index("open_manhole")] + p[keys.index("live_wire")])
    if not danger and has_signal and p_danger >= config.DANGER_SAFETY_P:
        danger = True
        danger_reason = (f"AI is not certain, but an open manhole / live wire is plausible (p={p_danger:.2f}) - "
                         "treated as dangerous until an officer checks")
        uncertain = True
    if txt["scan"]["danger"]:
        danger = True
        danger_reason = f"Citizen note mentions: {', '.join(txt['scan']['danger'][:3])}"

    # ---- severity 1..5 ----
    severity = cat_cfg["base_sev"]
    if txt["scan"]["urgent"]:
        severity += 1
        reasons.append(f"Urgent words in note: {', '.join(txt['scan']['urgent'][:3])}")
    if danger:
        severity = 5
    severity = int(max(1, min(5, severity)))

    top3 = [{"category": keys[i], "p": round(float(p[i]), 3)} for i in order[:3]]
    return {
        "category": category,
        "confidence": round(confidence, 3),
        "uncertain": bool(uncertain),
        "top3": top3,
        "probs": {keys[i]: round(float(p[i]), 4) for i in range(n)},
        "severity": severity,
        "danger": danger,
        "danger_reason": danger_reason,
        "source": source,
        "not_civic": round(not_civic, 3),
        "stock_p": round(img["stock"], 3) if img else None,
        "keywords": txt["scan"],
        "reasons": reasons,
        "has_signal": has_signal,
        "urgent": bool(txt["scan"]["urgent"]),
    }
