import re

KEYWORD_RULES_VERSION = "v1"

KEYWORD_RULES: dict[str, dict[str, list[str]]] = {
    "en": {
        "fire":     ["fire", "blaze", "flames", "wildfire", "inferno", "burning", "smoke"],
        "accident": ["crash", "collision", "accident", "pileup", "wreck"],
        "security": ["gunshot", "shooting", "robbery", "burglary", "assault",
                     "stabbing", "hostage", "armed"],
        "protest":  ["protest", "demonstration", "march", "rally", "riot", "strike"],
        "utility":  ["outage", "blackout", "power cut", "water main", "gas leak",
                     "water outage", "burst pipe"],
        "flood":    ["flood", "flooding", "overflow", "storm surge", "rising water"],
        "weather":  ["storm", "hurricane", "tornado", "cyclone", "thunderstorm",
                     "blizzard", "heatwave"],
        "health":   ["outbreak", "epidemic", "disease", "quarantine", "public health",
                     "hospital emergency"],
    },
    "es": {
        "fire":     ["fuego", "incendio", "llama", "llamas", "humo", "quema"],
        "accident": ["accidente", "choque", "colisión", "colision", "vuelco"],
        "security": ["disparo", "tiroteo", "robo", "asalto", "secuestro", "arma"],
        "protest":  ["protesta", "manifestación", "manifestacion", "marcha", "huelga", "disturbios"],
        "utility":  ["apagón", "apagon", "corte de luz", "fuga de gas", "sin agua"],
        "flood":    ["inundación", "inundacion", "desbordamiento", "crecida"],
        "weather":  ["tormenta", "huracán", "huracan", "tornado", "ciclón", "ciclon", "nevada"],
        "health":   ["brote", "epidemia", "cuarentena", "enfermedad", "salud pública"],
    },
}

DEFAULT_CATEGORY = "other"
CATEGORY_ORDER = list(KEYWORD_RULES["en"].keys())


def classify(text: str, language: str = "en") -> tuple[str, float, dict]:
    language_used = language
    rules = KEYWORD_RULES.get(language)
    if rules is None:
        language_used = "en"
        rules = KEYWORD_RULES["en"]

    counts = {cat: 0 for cat in rules}
    matched_terms = {}
    best_cat = DEFAULT_CATEGORY
    best_count = 0
    best_order = len(CATEGORY_ORDER)

    for cat, keywords in rules.items():
        matched = []
        count = 0
        for kw in keywords:
            pattern = r"\b" + re.escape(kw) + r"\b"
            hits = re.findall(pattern, text, flags=re.IGNORECASE)
            n = len(hits)
            if n:
                count += n
                matched.extend([kw] * n)
        counts[cat] = count
        if matched:
            matched_terms[cat] = matched
        if count > best_count:
            best_cat = cat
            best_count = count
            best_order = CATEGORY_ORDER.index(cat)
        elif count == best_count and count > 0:
            order = CATEGORY_ORDER.index(cat)
            if order < best_order:
                best_cat = cat
                best_order = order

    if best_count == 0:
        basis = {
            "rules_version": KEYWORD_RULES_VERSION,
            "language_used": language_used,
            "counts": counts,
            "matched_terms": {},
            "winner": "other",
            "confidence": 0.0,
            "runner_up": None,
            "ambiguous": False,
        }
        return ("other", 0.0, basis)

    conf = min(0.9, 0.5 + 0.1 * (best_count - 1))

    runner_up = None
    runner_count = 0
    for cat, count in counts.items():
        if cat == best_cat:
            continue
        if count > 0 and count > runner_count:
            runner_count = count
            runner_up = cat
    ambiguous = runner_up is not None and runner_count == best_count

    basis = {
        "rules_version": KEYWORD_RULES_VERSION,
        "language_used": language_used,
        "counts": counts,
        "matched_terms": matched_terms,
        "winner": best_cat,
        "confidence": conf,
        "runner_up": runner_up,
        "ambiguous": ambiguous,
    }
    return (best_cat, conf, basis)
