"""Stand-in for the external SaaS model, on the far side of the trust boundary.

It is deliberately NOT a mock that returns a fixed string. It echoes back the
exact text it received, which is the single most useful property for this
demo: whatever appears in `prompt_as_received` is what a third party would
have on their servers. If an identifier shows up there, the pattern failed,
and no amount of narration can talk around it.

Behind it sits any OpenAI-compatible model, set by `UPSTREAM_BASE_URL` (plus
`UPSTREAM_API_KEY`, `UPSTREAM_MODEL`). In the Podman and OpenShift stacks that
is an llm-d-inference-sim instance -- a simulated vLLM server -- in `echo`
mode, so the "external model" returns the de-identified text it was given and
every placeholder visibly comes back to be restored. Point it at a real
provider and the answer becomes real reasoning over the pseudonyms; nothing
else in the stack changes.

With no upstream at all it falls back to a canned clinical answer that
references the placeholders, so unit tests need no network.
"""
from __future__ import annotations

import os, re, time

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

UPSTREAM = os.getenv("UPSTREAM_BASE_URL", "").rstrip("/")
UPSTREAM_KEY = os.getenv("UPSTREAM_API_KEY", "")
UPSTREAM_MODEL = os.getenv("UPSTREAM_MODEL", "gpt-4o-mini")
LABEL = os.getenv("EDGE_LABEL", "simulated-external")

app = FastAPI(title="saas-edge", version="1.0.0")
_PLACEHOLDER = re.compile(r"<[A-Z][A-Z0-9_]*?_\d+>")


class Ask(BaseModel):
    prompt: str
    request_id: str = ""


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "mode": "proxy" if UPSTREAM else "template", "label": LABEL}


@app.post("/v1/ask")
async def ask(body: Ask) -> dict:
    t0 = time.perf_counter()
    seen = sorted(set(_PLACEHOLDER.findall(body.prompt)))

    if UPSTREAM:
        headers = {"Authorization": f"Bearer {UPSTREAM_KEY}"} if UPSTREAM_KEY else {}
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(
                f"{UPSTREAM}/v1/chat/completions",
                headers=headers,
                json={"model": UPSTREAM_MODEL, "messages": [{"role": "user", "content": body.prompt}]},
            )
            r.raise_for_status()
            out = r.json()
            answer = out["choices"][0]["message"]["content"]
            model = out.get("model", UPSTREAM_MODEL)
        mode = "proxy"
    else:
        # A plausible clinical answer that REFERENCES the placeholders, so the
        # restore path has something real to put back. It reasons over the
        # pseudonyms exactly as a real model would.
        who = seen[0] if seen else "the patient"
        answer = (
            f"Reviewing the record for {who}: the presentation is consistent with "
            f"stable angina rather than an acute coronary syndrome. Recommend an "
            f"outpatient stress echocardiogram within two weeks, continue the current "
            f"statin, and add a beta-blocker if blood pressure allows. "
            + (f"The identifiers {', '.join(seen[1:3])} were not needed to reach this. " if len(seen) > 1 else "")
            + "Escalate to the ED if symptoms occur at rest."
        )
        mode = "template"
        model = "none (template responder)"

    return {
        "answer": answer,
        "mode": mode,
        "label": LABEL,
        "model": model,
        # The receipt. This is what the third party actually holds.
        "prompt_as_received": body.prompt,
        "placeholders_seen": seen,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
