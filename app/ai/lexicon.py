"""Multilingual keyword lexicon for citizen notes.

Deterministic and explainable: it is the first text signal, and the only one when the text model is
missing. Covers English, Hinglish (romanised Hindi), Hindi, Kannada, Tamil, Telugu and Marathi.
Matching is case-insensitive substring matching on the note and on its English translation.
"""
from __future__ import annotations

import re

CATEGORY_WORDS: dict[str, list[str]] = {
    "pothole": [
        "pothole", "pot hole", "crater", "road damage", "broken road", "hole in road",
        "gadda", "gaddha", "khadda", "sadak tooti", "sadak tuti",
        "गड्ढा", "गड्ढे", "खड्डा", "खड्डे", "टूटी सड़क",            # hi / mr
        "ಗುಂಡಿ", "ಹೊಂಡ", "ರಸ್ತೆ ಹಾಳು",                              # kn
        "குழி", "பள்ளம்",                                          # ta
        "గుంత", "గుంతలు",                                          # te
    ],
    "open_manhole": [
        "manhole", "man hole", "open drain cover", "drain cover missing", "uncovered drain", "sewer hole",
        "dhakkan", "dhakan", "chamber khula", "gutter khula", "nala khula",
        "मैनहोल", "ढक्कन", "खुला नाला", "गटर",                         # hi / mr
        "ಮ್ಯಾನ್‌ಹೋಲ್", "ಮ್ಯಾನ್ ಹೋಲ್", "ಮುಚ್ಚಳ",                          # kn
        "மேன்ஹோல்", "மூடி",                                       # ta
        "మ్యాన్‌హోల్", "మూత",                                       # te
    ],
    "live_wire": [
        "live wire", "electric wire", "wire fallen", "fallen wire", "hanging wire", "sparking", "spark",
        "electric shock", "electric current", "current lag", "transformer", "electrocut", "power line",
        "bijli ka taar", "taar gira", "taar latak", "karant",
        "बिजली का तार", "तार", "करंट", "करेंट", "शॉर्ट सर्किट",              # hi / mr
        "ತಂತಿ", "ವಿದ್ಯುತ್", "ಕರೆಂಟ್",                                    # kn
        "மின்கம்பி", "மின்சாரம்",                                      # ta
        "కరెంట్", "తీగ", "విద్యుత్",                                      # te
    ],
    "waterlogging": [
        "waterlog", "water logging", "flood", "flooded", "water on road", "knee deep", "knee-deep",
        "underpass", "stagnant water", "rain water", "drain overflow", "overflowing drain",
        "paani bhar", "pani bhar", "paani bhara", "jal bharav", "ghutno tak",
        "पानी भर", "जलभराव", "बाढ़", "घुटनों तक", "पाणी साचले",              # hi / mr
        "ನೀರು ನಿಂತಿದೆ", "ಪ್ರವಾಹ", "ನೀರು ತುಂಬಿ",                           # kn
        "தண்ணீர் தேங்கி", "வெள்ளம்",                                  # ta
        "నీరు నిలిచి", "వరద",                                         # te
    ],
    "garbage": [
        "garbage", "trash", "rubbish", "waste", "dump", "litter", "overflowing bin", "dustbin", "stink",
        "kachra", "kooda", "kuda", "gandagi",
        "कचरा", "कूड़ा", "गंदगी", "कचरापेटी",                          # hi / mr
        "ಕಸ", "ತ್ಯಾಜ್ಯ",                                             # kn
        "குப்பை",                                                 # ta
        "చెత్త",                                                  # te
    ],
    "streetlight": [
        "streetlight", "street light", "street lamp", "lamp post", "light not working", "dark road",
        "no light", "bulb fused",
        "batti band", "light band", "andhera",
        "स्ट्रीट लाइट", "बत्ती", "अंधेरा", "दिवा बंद",                        # hi / mr
        "ಬೀದಿ ದೀಪ", "ದೀಪ",                                           # kn
        "தெருவிளக்கு", "விளக்கு",                                      # ta
        "వీధి దీపం", "లైట్",                                          # te
    ],
    "fallen_tree": [
        "tree fallen", "fallen tree", "tree fell", "branch fell", "uprooted", "tree on road", "branch",
        "ped gira", "per gira", "daal gir",
        "पेड़ गिरा", "पेड़", "डाली गिरी", "झाड पडले",                              # hi / mr
        "ಮರ ಬಿದ್ದಿದೆ", "ಮರ ಉರುಳಿ",                                           # kn
        "மரம் விழுந்தது", "மரம்",                                       # ta
        "చెట్టు",                                                  # te
    ],
}

# Mentions that make it a danger-to-life report regardless of the photo
DANGER_WORDS: list[str] = [
    "live wire", "sparking", "electric shock", "electrocut", "current lag", "karant", "करंट", "करेंट",
    "open manhole", "manhole open", "manhole khula", "खुला मैनहोल", "ढक्कन नहीं", "without cover",
    "ಕರೆಂಟ್", "ತೆರೆದ ಮ್ಯಾನ್‌ಹೋಲ್", "కరెంట్", "மின்சாரம் தாக்",
]

# Mentions that raise severity by one level
URGENT_WORDS: list[str] = [
    "accident", "injured", "injury", "fell", "child", "children", "school", "hospital",
    "ambulance", "dangerous", "danger", "deep", "urgent", "emergency", "bike slipped", "died",
    "girl", "boy", "elderly", "old man", "old woman",
    "durghatna", "chot lagi", "bacche", "bachcha", "khatarnak", "gehra", "gahra",
    "दुर्घटना", "चोट", "बच्चा", "बच्चे", "खतरनाक", "गहरा", "स्कूल", "अस्पताल", "फिसल",
    "ಅಪಘಾತ", "ಅಪಾಯ", "ಮಕ್ಕಳು", "விபத்து", "ஆபத்து", "ప్రమాదం",
]


_PATTERNS: dict[str, re.Pattern] = {}


def _pattern(word: str) -> re.Pattern:
    """Latin-script words must start at a word boundary ("pit" must not match "hospital");
    Indic-script words use plain substring matching (inflections attach at the end)."""
    p = _PATTERNS.get(word)
    if p is None:
        w = re.escape(word.lower())
        p = re.compile(r"(?<![a-z])" + w if word.isascii() else w)
        _PATTERNS[word] = p
    return p


def _hits(text: str, words: list[str]) -> list[str]:
    t = text.lower()
    return [w for w in words if _pattern(w).search(t)]


def scan(text: str) -> dict:
    """Return keyword hits per category plus danger/urgency hits."""
    text = text or ""
    cats = {c: _hits(text, ws) for c, ws in CATEGORY_WORDS.items()}
    return {
        "categories": {c: h for c, h in cats.items() if h},
        "danger": _hits(text, DANGER_WORDS),
        "urgent": _hits(text, URGENT_WORDS),
    }
