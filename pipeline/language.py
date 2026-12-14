import re

_SCRIPT_ARABIC = re.compile(r"[\u0600-\u06FF]")
_SCRIPT_LATIN = re.compile(r"[A-Za-z]")

_STOPWORDS = {
    "en": frozenset("the a an and or of to in on at for with is are was were this that it he she they we".split()),
    "es": frozenset("el la los y o de a en una es son que por para con del se".split()),
    "fr": frozenset("le la les et ou de à un une sont que pour avec dans ce cette il elle".split()),
    "pt": frozenset("o a os as e ou de um uma é são que para com em do da no na".split()),
}

SUPPORTED_LANGUAGES = ("en", "es", "fr", "pt", "ar")


def detect(text: str) -> str:
    """Returns a two-letter language code from SUPPORTED_LANGUAGES, or 'und'."""
    if not text or not text.strip():
        return "und"
    if _SCRIPT_ARABIC.search(text):
        return "ar"
    if not _SCRIPT_LATIN.search(text):
        return "und"
    words = re.findall(r"[A-Za-zÀ-ÿ]+", text.lower())
    scores = {}
    for lang in ("en", "es", "fr", "pt"):
        score = sum(1 for w in words if w in _STOPWORDS[lang])
        scores[lang] = score
    if max(scores.values()) == 0:
        return "und"
    max_score = max(scores.values())
    winners = [lang for lang, s in scores.items() if s == max_score]
    if len(winners) > 1:
        return "und"
    return winners[0]
