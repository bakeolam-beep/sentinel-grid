import re
import h3

H3_R7 = 7
H3_R8 = 8


def snap_to_h3(lat: float, lon: float) -> tuple[str, str]:
    if lat is None or lon is None:
        raise ValueError("lat/lon cannot be None")
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"lat out of range: {lat}")
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"lon out of range: {lon}")
    r8 = h3.latlng_to_cell(lat, lon, H3_R8)
    r7 = h3.latlng_to_cell(lat, lon, H3_R7)
    return (r8, r7)


def point_in_geometry(lon: float, lat: float, geometry: dict) -> bool:
    if not isinstance(geometry, dict):
        return False
    gtype = geometry.get("type")
    if gtype == "Polygon":
        return _polygon_contains(lon, lat, geometry.get("coordinates", []))
    if gtype == "MultiPolygon":
        for rings in geometry.get("coordinates", []):
            if _polygon_contains(lon, lat, rings):
                return True
        return False
    return False


def _polygon_contains(lon: float, lat: float, rings: list) -> bool:
    if not rings or len(rings) < 1:
        return False
    outer = rings[0]
    if not _ray_cast(lon, lat, outer):
        return False
    for hole in rings[1:]:
        if _ray_cast(lon, lat, hole):
            return False
    return True


def _ray_cast(lon: float, lat: float, ring: list) -> bool:
    if len(ring) < 3:
        return False
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if xi == xj and yi == yj:
            j = i
            continue
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


_CAP_WORD = re.compile(r"[A-Z][A-Za-z]{2,}")

_PLACE_STOPWORDS = frozenset({
    "The", "This", "That", "These", "Those",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
    "USA", "UK", "PM", "AM", "CEO", "CFO", "CTO", "ATM", "GPS", "LIVE",
    "BREAKING", "URGENT", "WARNING", "ALERT", "NOW", "UPDATE", "NEWS", "REPORT",
    "Please", "Breaking", "UPDATE",
    "Many", "Several", "Multiple", "Two", "Three", "Four", "Five", "Six", "Ten",
    "Scores", "Dozens", "Hundreds", "Thousands",
    "Police", "Firefighters", "Officials", "Residents", "Emergency",
    "Witnesses", "Sources", "Reports", "Authorities",
    "Gunmen", "Suspected", "Armed",
    "LASTMA", "FRSC", "NPF", "NEMA", "NCDC", "EFCC", "NSCCD",
    "Exclusive", "Video", "Photo", "Photos", "Watch", "Read",
    "Also", "However", "Meanwhile", "According", "Following", "After", "Before",
    "During", "Since", "Despite", "Tragic", "Tragedy",
    "Tanker", "Bus", "Truck", "Car", "Vehicle", "Driver", "Passengers",
})

_PLACE_STOPWORDS_LOWER = frozenset(w.lower() for w in _PLACE_STOPWORDS)


def extract_place_candidates(text: str, max_candidates: int = 4) -> list[str]:
    """Extract capitalized place-name candidates from text.

    Phrases of consecutive capitalized words are grouped. A leading stopword
    (e.g. 'The' in 'The Guardian') is dropped; phrases starting with a
    stopword after that drop are skipped entirely. Stopword matching is
    case-insensitive on the first word.
    """
    if not text:
        return []
    matches = list(_CAP_WORD.finditer(text))
    phrases = []
    i = 0
    while i < len(matches):
        phrase = matches[i].group()
        end = matches[i].end()
        j = i + 1
        while j < len(matches) and text[end:matches[j].start()].strip() == "":
            phrase += " " + matches[j].group()
            end = matches[j].end()
            j += 1
        subwords = phrase.split()
        if subwords and subwords[0].lower() in _PLACE_STOPWORDS_LOWER:
            if len(subwords) > 1:
                phrases.append(" ".join(subwords[1:]))
        else:
            phrases.append(phrase)
        i = j
    seen = set()
    result = []
    for phrase in phrases:
        first_word = phrase.split()[0]
        if first_word.lower() in _PLACE_STOPWORDS_LOWER:
            continue
        if phrase not in seen:
            seen.add(phrase)
            result.append(phrase)
            if len(result) >= max_candidates:
                break
    return result
