"""Guardrail service -- the independent check on both directions of egress."""
from __future__ import annotations

import logging, os, sys, time
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rails import QUASI_THRESHOLD, check_egress, check_response

log = logging.getLogger("guardrail")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="guardrail-service", version="1.0.0")


class EgressIn(BaseModel):
    sanitized_text: str
    request_id: str = ""


class ResponseIn(BaseModel):
    response_text: str
    issued_placeholders: list[str] = []
    request_id: str = ""


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "quasi_threshold": QUASI_THRESHOLD}


@app.post("/check/egress")
def egress(body: EgressIn) -> dict:
    t0 = time.perf_counter()
    verdict = check_egress(body.sanitized_text)
    log.info("egress request_id=%s action=%s rails=%s", body.request_id, verdict.action.value, [f.rail for f in verdict.findings])
    return {**verdict.as_dict(), "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2)}


@app.post("/check/response")
def response(body: ResponseIn) -> dict:
    t0 = time.perf_counter()
    verdict = check_response(body.response_text, set(body.issued_placeholders))
    log.info("response request_id=%s action=%s", body.request_id, verdict.action.value)
    return {**verdict.as_dict(), "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2)}
