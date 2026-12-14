import re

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
}

DEFAULT_CATEGORY = "other"
CATEGORY_ORDER = list(KEYWORD_RULES["en"].keys())


def classify(text: str, language: str = "en") -> tuple[str, float]:
    if not text:
        return (DEFAULT_CATEGORY, 0.0)
    rules = KEYWORD_RULES.get(language) or KEYWORD_RULES["en"]
    best_cat = DEFAULT_CATEGORY
    best_count = 0
    best_order = len(CATEGORY_ORDER)
    for cat, keywords in rules.items():
        count = 0
        for kw in keywords:
            pattern = r"\b" + re.escape(kw) + r"\b"
            count += len(re.findall(pattern, text, flags=re.IGNORECASE))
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
        return (DEFAULT_CATEGORY, 0.0)
    conf = min(0.9, 0.5 + 0.1 * (best_count - 1))
    return (best_cat, conf)
