"""Demo portal -- a visual front end for the semantic-redaction pattern.

Independently deployable: it is a thin proxy plus one static page, and the only
thing it needs to know is where the gateway is.

    GATEWAY_URL   Praxis gateway (OpenAI-compatible). Every demo request goes
                  through it, so the portal shows the real routing decision.
    POLICY_URL    Optional. Where to read the routing matrix; defaults to the
                  gateway, which forwards GET /matrix to the policy service.

The portal adds nothing to the exchange record; it renders exactly what the
policy service returned, so what you see is what the stack did.
"""
from __future__ import annotations

import json, os, uuid
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

GATEWAY_URL = os.getenv("GATEWAY_URL", "http://localhost:8080").rstrip("/")
# The matrix is served on every policy port, and a body-less GET through the
# gateway lands on the local zone, so by default the portal needs ONE URL.
POLICY_URL = os.getenv("POLICY_URL", GATEWAY_URL).rstrip("/")
HERE = Path(__file__).resolve().parent
SCENARIOS = Path(os.getenv("SCENARIOS_FILE", HERE / "scenarios.json"))

app = FastAPI(title="semantic-redaction-portal", version="1.0.0")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
_client = httpx.AsyncClient(timeout=180)


class RunIn(BaseModel):
    prompt: str


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(HERE / "static" / "index.html")


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "gateway": GATEWAY_URL}


@app.get("/api/scenarios")
async def scenarios() -> list:
    return json.loads(SCENARIOS.read_text())


@app.get("/api/matrix")
async def matrix() -> dict:
    try:
        r = await _client.get(f"{POLICY_URL}/matrix")
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"policy service unreachable: {type(exc).__name__}") from exc


@app.post("/api/run")
async def run(body: RunIn) -> dict:
    rid = uuid.uuid4().hex[:12]
    try:
        r = await _client.post(
            f"{GATEWAY_URL}/v1/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": body.prompt}]},
            headers={"x-request-id": rid},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"gateway unreachable at {GATEWAY_URL}: {type(exc).__name__}") from exc
    if r.status_code != 200:
        raise HTTPException(r.status_code, f"gateway returned {r.status_code}: {r.text[:300]}")
    out = r.json()
    rec = out.get("exchange")
    if rec is None:
        raise HTTPException(502, "gateway response carried no exchange record -- is GATEWAY_URL the Praxis gateway?")
    return rec
