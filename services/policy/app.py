"""Policy service -- the trust-boundary orchestrator.

Praxis has already made the SENSITIVITY decision before a request reaches
here. Its `llm_d_sc` filter classified the prompt and selected a cluster, and
each cluster is a different port on this process. So the zone is not a header
we could choose to ignore: it is which socket the bytes arrived on, and it is
applied as a CAP that no later step can loosen.

This service then:
  1. asks llm-d-sc for the COST tier (complexity classifier),
  2. resolves the matrix cell (matrix.py), capped by the gateway's zone,
  3. executes it.

Executing a boundary-crossing cell is the interesting path:

    redact -> guardrail(egress) -> external model -> guardrail(response)
           -> restore with annotation + disclosure footer

Every step produces evidence, and the exchange record returned to the caller
carries all of it: the raw prompt, the exact bytes that crossed, what the far
side acknowledged receiving, and the restored answer. A reviewer should never
have to trust this service's summary of what it did.

Model endpoints (local-small, local-large, and the external model behind the
saas-edge) are OpenAI-compatible. In this repo they are llm-d-inference-sim
instances -- simulated vLLM servers -- so the demo needs no GPU.
"""
from __future__ import annotations

import asyncio, logging, os, sys, time, uuid
from pathlib import Path

import grpc
import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
import classify_pb2, classify_pb2_grpc  # noqa: E402
from matrix import (  # noqa: E402
    DEST_EXTERNAL_REDACTED, DEST_LOCAL_SMALL, ZONE_DIRECT_EGRESS, ZONE_LOCAL,
    ZONE_REDACT_EGRESS, decide, render_matrix, tighter,
)

log = logging.getLogger("policy")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")

COST_ADDR = os.getenv("LLM_D_SC_COST_ADDR", "localhost:50051")
SENS_ADDR = os.getenv("LLM_D_SC_SENSITIVITY_ADDR", "localhost:50052")
REDACTION_URL = os.getenv("REDACTION_URL", "http://localhost:8101").rstrip("/")
GUARDRAIL_URL = os.getenv("GUARDRAIL_URL", "http://localhost:8102").rstrip("/")
EXTERNAL_URL = os.getenv("EXTERNAL_URL", "http://localhost:8103").rstrip("/")
LOCAL_SMALL_URL = os.getenv("LOCAL_SMALL_URL", "http://localhost:8201").rstrip("/")
LOCAL_SMALL_MODEL = os.getenv("LOCAL_SMALL_MODEL", "granite-3.3-2b-instruct")
LOCAL_LARGE_URL = os.getenv("LOCAL_LARGE_URL", "http://localhost:8202").rstrip("/")
LOCAL_LARGE_MODEL = os.getenv("LOCAL_LARGE_MODEL", "granite-3.3-8b-instruct")

#: Praxis cluster -> the port this process listens on for that cluster.
ZONE_PORTS: dict[str, int] = {
    ZONE_LOCAL: int(os.getenv("PORT_LOCAL", "8080")),
    ZONE_REDACT_EGRESS: int(os.getenv("PORT_REDACT_EGRESS", "8081")),
    ZONE_DIRECT_EGRESS: int(os.getenv("PORT_DIRECT_EGRESS", "8082")),
}
_PORT_TO_ZONE = {v: k for k, v in ZONE_PORTS.items()}

#: Development-only port with NO gateway cap: the service classifies
#: sensitivity itself. Used by tests and by running without Praxis. Set to 0 to
#: disable. The Kubernetes Service never exposes it.
PORT_STANDALONE = int(os.getenv("PORT_STANDALONE", "8090"))

app = FastAPI(title="policy-service", version="1.0.0")
_channels: dict[str, grpc.aio.Channel] = {}
_http: httpx.AsyncClient | None = None


def _client() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=120)
    return _http


class AskIn(BaseModel):
    prompt: str
    request_id: str = ""
    #: Optional extra cap from the caller. It can only TIGHTEN the zone --
    #: nothing a caller sends can open a door the policy closed.
    zone_cap: str | None = None


async def _classify(addr: str, signal: str, text: str, request_id: str) -> tuple[str, float, str, list]:
    """One llm-d-sc Classify call. Returns (label, score, status, ranked).

    A classifier that is down must not quietly become 'PUBLIC'. On any failure
    we return UNAVAILABLE and the caller fails closed.
    """
    try:
        ch = _channels.get(addr)
        if ch is None:
            ch = _channels[addr] = grpc.aio.insecure_channel(addr)
        stub = classify_pb2_grpc.ClassifyStub(ch)
        resp = await stub.Classify(
            classify_pb2.ClassifyRequest(request_id=request_id, context=text, signals=[signal]),
            timeout=5,
        )
        status = classify_pb2.ClassificationStatus.Name(resp.status)
        ranked = sorted(([r.label, round(float(r.score), 4)] for r in resp.ranked), key=lambda x: -x[1])
        if not ranked:
            return "", 0.0, status, []
        return ranked[0][0], ranked[0][1], status, ranked
    except Exception as exc:  # noqa: BLE001
        log.warning("classify signal=%s addr=%s failed: %s", signal, addr, type(exc).__name__)
        return "", 0.0, "UNAVAILABLE", []


async def _post(url: str, payload: dict, headers: dict | None = None) -> dict:
    r = await _client().post(url, json=payload, headers=headers)
    r.raise_for_status()
    return r.json()


async def _chat(base: str, model: str, prompt: str, rid: str) -> dict:
    """OpenAI chat completion against a (simulated) vLLM server."""
    out = await _post(
        f"{base}/v1/chat/completions",
        {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 160},
        headers={"x-request-id": rid},
    )
    return {"answer": out["choices"][0]["message"]["content"], "model": out.get("model", model), "usage": out.get("usage", {})}


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "zones": ZONE_PORTS, "standalone_port": PORT_STANDALONE or None}


@app.get("/matrix")
async def matrix() -> dict:
    return {"cells": render_matrix()}


async def run_exchange(prompt: str, rid: str, request: Request, zone_cap: str | None) -> dict:
    t0 = time.perf_counter()
    port = (request.scope.get("server") or (None, 0))[1] or 0
    zone_from_port = _PORT_TO_ZONE.get(port)
    if zone_from_port is None and port != PORT_STANDALONE:
        raise HTTPException(500, f"request arrived on unmapped port {port}")

    # Sensitivity. Through the gateway, Praxis's llm_d_sc filter classified
    # the prompt and forwards its verdict upstream as x-llm-d-sc-* headers.
    # Without the gateway (standalone port), classify here.
    h = request.headers
    if h.get("x-llm-d-sc-label"):
        sens = {
            "label": h["x-llm-d-sc-label"].upper(),
            "score": float(h.get("x-llm-d-sc-score") or 0),
            "status": h.get("x-llm-d-sc-status", "OK"),
            "source": "praxis llm_d_sc filter",
            "classifier": h.get("x-llm-d-sc-classifier", ""),
            "taxonomy_revision": h.get("x-llm-d-sc-taxonomy-revision", ""),
        }
    else:
        label, score, status, ranked = await _classify(SENS_ADDR, "sensitivity", prompt, rid)
        sens = {"label": label, "score": score, "status": status, "ranked": ranked,
                "source": "policy (gRPC, no gateway)" if zone_from_port is None else "policy (gateway sent no label)"}
        if status != "OK" or not label:
            sens["label"], sens["source"] = "NEVER_EGRESS", "fail-closed: classifier unavailable"

    c_label, c_score, c_status, c_ranked = await _classify(COST_ADDR, "complexity", prompt, rid)
    cost = {"label": c_label, "score": c_score, "status": c_status, "ranked": c_ranked, "source": "policy (gRPC)"}
    if c_status != "OK" or not c_label:
        cost["label"], cost["source"] = "REASONING", "fallback: classifier unavailable"

    cap = tighter(zone_from_port, zone_cap) if zone_from_port else zone_cap
    d = decide(sens["label"], cost["label"], zone_cap=cap)

    record: dict = {
        "request_id": rid,
        "gateway": {"zone_from_port": zone_from_port, "port": port, "caller_cap": zone_cap},
        "classification": {"sensitivity": sens, "cost": cost},
        "decision": vars(d),
        "prompt_raw": prompt,
        "boundary": {"crossed": False},
        "guardrail": {},
        "answer": "",
    }

    def done() -> dict:
        record["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        log.info("exchange request_id=%s dest=%s crossed=%s blocked=%s", rid, d.destination,
                 record["boundary"]["crossed"], record.get("blocked", False))
        return record

    # ---- local: nothing crosses -------------------------------------------
    if not d.crosses_boundary:
        small = d.destination == DEST_LOCAL_SMALL
        out = await _chat(LOCAL_SMALL_URL if small else LOCAL_LARGE_URL,
                          LOCAL_SMALL_MODEL if small else LOCAL_LARGE_MODEL, prompt, rid)
        record["answer"] = out["answer"]
        record["served_by"] = {"destination": d.destination, "model": out["model"], "usage": out["usage"]}
        return done()

    # ---- egress paths ------------------------------------------------------
    mapping_id = None
    if d.destination == DEST_EXTERNAL_REDACTED:
        red = await _post(f"{REDACTION_URL}/redact", {"text": prompt, "request_id": rid})
        egress_text, mapping_id = red["sanitized_text"], red["mapping_id"]
        record["redaction"] = {k: red[k] for k in ("mapping_id", "entity_count", "entity_types", "placeholders")}
    else:
        egress_text = prompt
        record["redaction"] = {"mapping_id": None, "entity_count": 0, "entity_types": [], "placeholders": []}
    record["prompt_at_boundary"] = egress_text

    # The guardrail runs on BOTH egress paths. The direct path needs it most:
    # nothing redacted it, so the only thing between a misclassified prompt and
    # a third party is this check.
    g = await _post(f"{GUARDRAIL_URL}/check/egress", {"sanitized_text": egress_text, "request_id": rid})
    record["guardrail"]["egress"] = g

    if g["blocked"]:
        record["answer"] = (
            "BLOCKED at the trust boundary. The guardrail refused this request before any "
            "text left the cluster.\n\n"
            + "\n".join(f"  {f['rail']}: {f['reason']} ({', '.join(f['evidence'])})" for f in g["findings"] if f["action"] == "BLOCK")
        )
        record["blocked"] = True
        if mapping_id:  # the map is PHI; drop it now rather than at TTL
            await _post(f"{REDACTION_URL}/restore", {"text": "", "mapping_id": mapping_id, "forget": True, "footer": False})
        return done()

    ext = await _post(f"{EXTERNAL_URL}/v1/ask", {"prompt": egress_text, "request_id": rid})
    record["boundary"]["crossed"] = True
    record["external"] = {k: ext[k] for k in ("mode", "label", "model", "prompt_as_received", "placeholders_seen")}

    rg = await _post(
        f"{GUARDRAIL_URL}/check/response",
        {"response_text": ext["answer"], "issued_placeholders": record["redaction"]["placeholders"], "request_id": rid},
    )
    record["guardrail"]["response"] = rg
    record["answer_before_restore"] = ext["answer"]

    if mapping_id:
        res = await _post(f"{REDACTION_URL}/restore", {"text": ext["answer"], "mapping_id": mapping_id})
        record["answer"] = res["restored_text"]
        record["restoration"] = {k: res[k] for k in ("restored_count", "occurrences_restored", "restored", "unused_placeholders", "unknown_placeholders", "inline_marker")}
    else:
        record["answer"] = ext["answer"]

    record["served_by"] = {"destination": d.destination, "model": ext.get("model"), "label": ext["label"], "mode": ext["mode"]}
    return done()


@app.post("/v1/ask")
async def ask(body: AskIn, request: Request) -> dict:
    return await run_exchange(body.prompt, body.request_id or uuid.uuid4().hex[:12], request, body.zone_cap)


@app.post("/v1/chat/completions")
async def chat_completions(body: dict, request: Request) -> dict:
    """OpenAI-shaped entry point -- what Praxis forwards.

    The `llm_d_sc` filter reads the prompt out of an OpenAI chat body, so the
    gateway contract is the OpenAI one. The full exchange record rides along
    in a non-standard `exchange` field, which OpenAI clients ignore.
    """
    msgs = body.get("messages") or []
    prompt = next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")
    if not isinstance(prompt, str) or not prompt.strip():
        raise HTTPException(400, "no user message content")
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    rec = await run_exchange(prompt, rid, request, request.headers.get("x-zone-cap"))
    return {
        "id": f"chatcmpl-{rid}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": (rec.get("served_by") or {}).get("model") or rec["decision"]["destination"],
        "choices": [{"index": 0, "message": {"role": "assistant", "content": rec["answer"]},
                     "finish_reason": "stop" if not rec.get("blocked") else "content_filter"}],
        "exchange": rec,
    }


async def _serve() -> None:
    """One app, one port per Praxis cluster (+ the optional standalone port).

    The gateway's cluster choice physically determines which port the request
    lands on. A single port plus a zone header would make the Praxis decision
    advisory, and an advisory trust boundary is not one.
    """
    ports = list(ZONE_PORTS.values()) + ([PORT_STANDALONE] if PORT_STANDALONE else [])
    servers = [uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=p, log_level="warning")) for p in ports]
    log.info("policy listening: zones=%s standalone=%s", ZONE_PORTS, PORT_STANDALONE or "off")
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(_serve())
