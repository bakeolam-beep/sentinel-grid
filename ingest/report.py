import json

from pipeline import queue
from pipeline.language import detect


def normalize(payload: dict, language: str | None = None) -> dict:
    client_id = payload.get("client_id")
    text = payload.get("text")
    if not isinstance(client_id, str) or not client_id.strip():
        raise ValueError("client_id is required")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required")
    lat = payload.get("lat")
    lon = payload.get("lon")
    geo_precision = None
    if lat is not None and lon is not None:
        lat = float(lat)
        lon = float(lon)
        if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
            raise ValueError("lat/lon out of range")
        geo_precision = "exact"
    if language is not None and isinstance(language, str) and len(language.strip()) == 2 and language.strip().isalpha():
        resolved = language.strip()
    else:
        resolved = detect(text)
    return {
        "source_id": "report-form",
        "source_type": "report",
        "external_id": client_id,
        "text": text,
        "language": resolved,
        "lat": lat,
        "lon": lon,
        "geo_precision": geo_precision,
        "raw_payload": json.dumps(payload),
    }


def ingest(conn, payload: dict, language: str | None = None) -> tuple[bool, str]:
    normalized = normalize(payload, language=language)
    return queue.enqueue(conn, **normalized)
