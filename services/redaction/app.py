"""Redaction service -- HTTP contract over the detectors and the mapper.

Two endpoints and one invariant: the mapping table never appears in a
response body. `/redact` returns sanitized text and an opaque `mapping_id`;
`/restore` takes that id back. A caller outside the cluster can hold the id
all day and learn nothing from it.
"""
from __future__ import annotations

import logging, os, sys, time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))
from recognizers import SUPPORTED_ENTITIES, detect, expand_occurrences
from pseudonymizer import INLINE_MARKER, Pseudonymizer

log = logging.getLogger("redaction")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")

ENGINE = os.getenv("REDACTION_ENGINE", "builtin")
TTL = int(os.getenv("MAPPING_TTL_SECONDS", "900"))

app = FastAPI(title="redaction-service", version="1.0.0")
_mapper = Pseudonymizer(ttl_seconds=TTL)


class RedactIn(BaseModel):
    text: str
    request_id: str = ""


class RestoreIn(BaseModel):
    text: str
    mapping_id: str
    annotate: bool = True
    footer: bool = True
    forget: bool = Field(default=True, description="Drop the map after restoring. PHI lifetime should be the request, not the TTL.")


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "engine": ENGINE, "active_mappings": _mapper.active()}


@app.get("/entities")
def entities() -> dict:
    return {"engine": ENGINE, "supported": sorted(SUPPORTED_ENTITIES)}


@app.post("/redact")
def redact(body: RedactIn) -> dict:
    t0 = time.perf_counter()
    spans = expand_occurrences(body.text, detect(body.text))
    sanitized, mapping = _mapper.redact(body.text, spans)
    # Counts and types only. Logging the values would move the leak into the
    # log pipeline, which is both a real breach and a much harder one to find.
    log.info("redact request_id=%s entities=%d types=%s", body.request_id, len(spans), sorted({s.entity_type for s in spans}))
    return {
        "mapping_id": mapping.mapping_id,
        "sanitized_text": sanitized,
        "entity_count": len(spans),
        "entity_types": sorted({s.entity_type for s in spans}),
        "placeholders": sorted(mapping.table.keys()),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


@app.post("/restore")
def restore(body: RestoreIn) -> dict:
    try:
        text, report = _mapper.restore(body.text, body.mapping_id, annotate=body.annotate, footer=body.footer)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if body.forget:
        _mapper.forget(body.mapping_id)
    return {"restored_text": text, "inline_marker": INLINE_MARKER, **report}
