"use strict";
// Renders the policy service's exchange record. It computes nothing about the
// decision itself -- every label, verdict and string shown comes from the record.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const RAILS = {
  egress: [
    ["R1-residual-identifier", "Re-runs the redactor's detectors on the outgoing text. Catches a pipeline failure: a skipped or broken redaction step."],
    ["R1b-high-recall-sweep", "The guardrail's own detectors, tuned for recall rather than precision. Catches identifiers the redactor doesn't recognize."],
    ["R2-prohibited-category", "Content that may not leave even when de-identified: 42 CFR Part 2, HIV status, genetic info, psychotherapy notes, reproductive health."],
    ["R3-quasi-identifier", "Indirect identifiers that re-identify in combination (DOB + ZIP + diagnosis)."],
    ["R4-credential", "Secrets and tokens that must never reach a third party."],
  ],
  response: [
    ["R5-reconstruction", "Checks whether the external model guessed or reconstructed a redacted value, or invented placeholders."],
  ],
};

function outcome(rec) {
  if (rec.blocked) return "blocked";
  const d = rec.decision.destination;
  if (d === "external-redacted") return "redacted";
  if (d === "external-direct") return "direct";
  return "local";
}

// ---------------------------------------------------------------- flow diagram
function flow(rec) {
  const o = rec ? outcome(rec) : null;
  const d = rec ? rec.decision.destination : null;
  const col = { local: "var(--local)", redacted: "var(--redacted)", direct: "var(--direct)", blocked: "var(--blocked)" }[o] || "var(--muted)";
  const on = new Set();
  if (rec) {
    on.add("c-p").add("p-pol");
    if (d === "local-small") on.add("pol-ls");
    if (d === "local-large") on.add("pol-ll");
    if (d === "external-redacted") on.add("pol-r").add("r-g");
    if (d === "external-direct") on.add("pol-g");
    if ((d || "").startsWith("external") && !rec.blocked) on.add("g-x");
  }
  const node = (id, x, y, w, h, t1, t2, extra = "") => {
    const hit = rec && extra.includes(id);
    return `<g><rect x="${x}" y="${y}" width="${w}" height="${h}" rx="8" fill="var(--card)" stroke="${hit ? col : "var(--line)"}" stroke-width="${hit ? 2.5 : 1.2}"/>
      <text x="${x + w / 2}" y="${y + (t2 ? h / 2 - 3 : h / 2 + 5)}" text-anchor="middle" font-size="13" font-weight="600" fill="var(--ink)">${t1}</text>
      ${t2 ? `<text x="${x + w / 2}" y="${y + h / 2 + 13}" text-anchor="middle" font-size="10.5" fill="var(--muted)">${t2}</text>` : ""}</g>`;
  };
  const edge = (id, path) => `<path d="${path}" fill="none" stroke="${on.has(id) ? col : "var(--line)"}" stroke-width="${on.has(id) ? 3 : 1.5}" marker-end="url(#a${on.has(id) ? "on" : "off"})"/>`;
  const visited = [
    "client", "praxis", "policy",
    d === "local-small" ? "ls" : "", d === "local-large" ? "ll" : "",
    d === "external-redacted" ? "red" : "", (d || "").startsWith("external") ? "grd" : "",
    (d || "").startsWith("external") && !rec?.blocked ? "ext" : "",
  ].join(" ");
  $("flowsvg").innerHTML = `
    <defs>
      <marker id="aon" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" fill="${col}"/></marker>
      <marker id="aoff" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" fill="var(--line)"/></marker>
    </defs>
    <rect x="4" y="4" width="752" height="202" rx="12" fill="none" stroke="var(--line)" stroke-dasharray="2 4"/>
    <text x="16" y="22" font-size="11" fill="var(--muted)">INSIDE THE TRUST BOUNDARY (your cluster)</text>
    <line x1="770" y1="6" x2="770" y2="204" stroke="var(--blocked)" stroke-width="2" stroke-dasharray="6 5"/>
    <text x="778" y="22" font-size="11" fill="var(--blocked)">TRUST BOUNDARY</text>
    ${edge("c-p", "M100,105 L136,105")}
    ${edge("p-pol", "M270,105 L306,105")}
    ${edge("pol-ls", "M436,95 C455,60 460,52 486,52")}
    ${edge("pol-ll", "M436,115 C455,150 460,165 486,165")}
    ${edge("pol-r", "M436,105 L486,105")}
    ${edge("r-g", "M596,105 L626,105")}
    ${edge("pol-g", "M436,108 C470,140 600,140 660,126")}
    ${edge("g-x", "M736,105 L806,105")}
    ${rec?.blocked ? `<g stroke="var(--blocked)" stroke-width="4"><line x1="758" y1="93" x2="782" y2="117"/><line x1="782" y1="93" x2="758" y2="117"/></g>` : ""}
    ${node("client", 14, 80, 86, 50, "Client", "portal / CLI", visited)}
    ${node("praxis", 140, 80, 130, 50, "Praxis gateway", "llm-d-sc · sensitivity", visited)}
    ${node("policy", 310, 80, 126, 50, "Policy", "llm-d-sc · cost", visited)}
    ${node("ls", 490, 30, 120, 42, "local-small", "vLLM (sim)", visited)}
    ${node("ll", 490, 145, 120, 42, "local-large", "vLLM (sim)", visited)}
    ${node("red", 490, 85, 106, 42, "Redaction", "reversible", visited)}
    ${node("grd", 630, 85, 106, 42, "Guardrail", "egress check", visited)}
    ${node("ext", 810, 80, 156, 50, "External model", "vLLM (sim) · SaaS edge", visited)}`;
}

// ---------------------------------------------------------------- sections
function bars(ranked) {
  if (!ranked || !ranked.length) return "";
  const max = Math.max(...ranked.map((r) => Math.abs(r[1])), 1e-6);
  return ranked.map((r, i) => `<div class="bar ${i === 0 ? "top" : ""}"><span>${esc(r[0])}</span>
     <span class="track"><span class="fill" style="width:${Math.max(0, (r[1] / max) * 100)}%"></span></span><span>${Number(r[1]).toFixed(3)}</span></div>`).join("");
}

function classify(rec) {
  const s = rec.classification.sensitivity, c = rec.classification.cost;
  const dim = (name, q, x) => `<div class="dim"><div class="hd"><span>${name} <span class="note">· ${q}</span></span><span class="lbl">${esc(x.label)}</span></div>
     <div class="src">score ${Number(x.score).toFixed(3)} · ${esc(x.source)}${x.taxonomy_revision ? " · " + esc(x.taxonomy_revision) : ""}</div>${bars(x.ranked)}</div>`;
  $("classify").innerHTML = dim("Sensitivity", "what is it allowed to do?", s) + dim("Cost", "what is it worth doing?", c) +
    `<p class="note">Sensitivity is decided at the gateway by the Praxis <code>llm_d_sc</code> filter. Cost is decided by the policy service, inside the zone the gateway allowed.</p>`;
}

async function matrix(rec) {
  let cells = window.__mx;
  if (!cells) {
    try { cells = window.__mx = (await (await fetch("/api/matrix")).json()).cells; } catch { cells = []; }
  }
  const S = ["PUBLIC", "INTERNAL", "CONFIDENTIAL", "REGULATED", "NEVER_EGRESS"], C = ["SIMPLE", "MEDIUM", "COMPLEX", "REASONING"];
  const at = (s, c) => cells.find((x) => x.sensitivity === s && x.cost === c) || {};
  const d = rec.decision;
  let h = `<table class="mx"><tr><th></th>${C.map((c) => `<th>${c}</th>`).join("")}</tr>`;
  for (const s of S) {
    h += `<tr><th>${s}</th>` + C.map((c) => {
      const cell = at(s, c), hit = s === d.sensitivity && c === d.cost;
      return `<td class="${esc(cell.destination || "")} ${hit ? "hit" : ""}">${esc((cell.destination || "?").replace("external-", "ext-"))}</td>`;
    }).join("") + "</tr>";
  }
  h += "</table>";
  const g = rec.gateway || {};
  h += `<div class="why"><b>${esc(d.destination)}</b>: ${esc(d.rationale)}</div>`;
  if (g.zone_from_port) h += `<div class="note">Gateway zone: <code>${esc(g.zone_from_port)}</code> (arrived on policy port ${esc(g.port)}). It's applied as a cap that can only tighten.</div>`;
  $("matrix").innerHTML = h;
}

function markPlaceholders(t) { return esc(t).replace(/&lt;([A-Z][A-Z0-9_]*?_\d+)&gt;/g, '<mark class="ph">&lt;$1&gt;</mark>'); }

function redact(rec) {
  const raw = `<div class="pane"><h4>You wrote</h4><div class="text">${esc(rec.prompt_raw)}</div></div>`;
  let right;
  if (!rec.decision.crosses_boundary) {
    right = `<div class="pane"><h4>Sent across the boundary</h4><div class="text note">Nothing. This request never left the cluster. ${esc(rec.decision.destination)} answered it with the identifiers intact, so no redaction was needed.</div></div>`;
  } else {
    const r = rec.redaction || {};
    const label = rec.blocked ? "Prepared for egress (stopped by the guardrail)" : (r.mapping_id ? "Sent across the boundary (pseudonymized)" : "Sent across the boundary (unredacted)");
    right = `<div class="pane"><h4>${label}</h4><div class="text">${markPlaceholders(rec.prompt_at_boundary || "")}</div>
      <div class="note">${r.mapping_id ? `${r.entity_count} identifier occurrence(s) → ${(r.placeholders || []).length} placeholder(s): ${esc((r.entity_types || []).join(", "))}. The mapping table stays in the redaction service and never appears in any response.` : "Policy chose the direct path: no redaction."}</div></div>`;
  }
  $("redact").innerHTML = `<div class="cols">${raw}${right}</div>`;
}

function guard(rec) {
  const g = rec.guardrail || {};
  if (!g.egress) { $("guard").innerHTML = `<p class="note">Not invoked. Nothing approached the trust boundary.</p>`; return; }
  const render = (verdict, list) => {
    const by = {};
    for (const f of verdict.findings) (by[f.rail] = by[f.rail] || []).push(f);
    return list.map(([rail, desc]) => {
      const fs = by[rail] || [];
      const act = fs.some((f) => f.action === "BLOCK") ? "BLOCK" : fs.length ? "FLAG" : "ALLOW";
      const detail = fs.length ? fs.map((f) => `${esc(f.reason)} <code>${esc(f.evidence.join(", "))}</code>`).join("<br>") : `<span class="note">${esc(desc)}</span>`;
      return `<div class="rail"><code>${esc(rail)}</code><span class="pill ${act}">${act}</span><span>${detail}</span></div>`;
    }).join("");
  };
  let h = `<div class="verdict ${g.egress.action}">Egress check: ${g.egress.action === "BLOCK" ? "BLOCKED. Nothing left the cluster." : g.egress.action === "FLAG" ? "ALLOWED with flags" : "PASSED"}</div><div class="rails">${render(g.egress, RAILS.egress)}</div>`;
  if (g.response) h += `<div class="verdict ${g.response.action}" style="margin-top:14px">Response check: ${g.response.action}</div><div class="rails">${render(g.response, RAILS.response)}</div>`;
  h += `<p class="note">Evidence lists entity <i>types</i>, never values. The guardrail logs nothing that could leak PHI.</p>`;
  $("guard").innerHTML = h;
}

function external(rec) {
  const x = rec.external;
  if (!x) { $("external").innerHTML = `<p class="note">${rec.blocked ? "Nothing reached the external model. The guardrail stopped the request first." : "Not used. The request was served inside the cluster."}</p>`; return; }
  $("external").innerHTML = `<div class="cols">
    <div class="pane"><h4>What the third party holds (its receipt)</h4><div class="text">${markPlaceholders(x.prompt_as_received)}</div>
      <div class="note">Returned by the external edge itself, not reconstructed by us. ${esc(x.label)} · ${esc(x.model || "")} · mode ${esc(x.mode)}</div></div>
    <div class="pane"><h4>What it answered (before restore)</h4><div class="text">${markPlaceholders(rec.answer_before_restore || "")}</div></div></div>`;
}

function answer(rec) {
  const o = outcome(rec);
  let t = esc(rec.answer);
  const r = rec.restoration;
  if (r) {
    for (const item of r.restored) {
      const v = esc(item.value), m = esc(r.inline_marker);
      t = t.split(`${v} ${m}`).join(`<mark class="rv">${v}</mark> <mark class="mk">${m}</mark>`);
    }
  }
  let h = `<div class="text" style="max-height:none">${t}</div>`;
  if (r) {
    if (r.unknown_placeholders.length) h += `<p class="err">Placeholders the external model invented (left as-is): ${esc(r.unknown_placeholders.join(", "))}</p>`;
  }
  if (o === "local") h = `<p class="note">Served by <b>${esc(rec.served_by?.destination)}</b> (${esc(rec.served_by?.model)}). Simulated vLLM, so the text is placeholder output.</p>` + h;
  $("answer").innerHTML = h;
}

function explain(rec) {
  const o = outcome(rec), d = rec.decision;
  const head = {
    local: `Stayed inside the cluster on ${d.destination}`,
    redacted: `Crossed the trust boundary pseudonymized. ${rec.restoration?.restored_count ?? 0} identifier(s) restored on return.`,
    direct: "Crossed the trust boundary unredacted. No identifiers present, and the guardrail confirmed it.",
    blocked: "Blocked at the trust boundary. Nothing left the cluster.",
  }[o];
  const rails = rec.blocked ? (rec.guardrail.egress.findings || []).filter((f) => f.action === "BLOCK").map((f) => f.rail).join(", ") : "";
  $("explain").className = `card ${o}`;
  $("explain").innerHTML = `<h2><span class="chip ${o}">${o === "redacted" ? "external · redacted" : o === "direct" ? "external · direct" : o}</span> ${esc(head)}</h2>
    <p>${esc(rec.classification.sensitivity.label)} × ${esc(rec.classification.cost.label)} → ${esc(d.rationale)}${rails ? `. Stopped by ${esc(rails)}.` : ""} <span class="stamp">· ${esc(rec.elapsed_ms)} ms · request ${esc(rec.request_id)}</span></p>
    ${window.__shows ? `<p style="margin-top:8px;color:var(--ink)"><b>What this shows:</b> ${esc(window.__shows)}</p>` : ""}`;
}

// ---------------------------------------------------------------- driver
async function run(prompt) {
  const btn = $("run");
  btn.disabled = true; btn.textContent = "Running…";
  try {
    const res = await fetch("/api/run", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ prompt }) });
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || res.statusText);
    $("empty").hidden = true; $("result").hidden = false;
    flow(body); explain(body); classify(body); await matrix(body); redact(body); guard(body); external(body); answer(body);
    $("raw").textContent = JSON.stringify(body, null, 2);
  } catch (e) {
    $("empty").hidden = false; $("result").hidden = true;
    $("empty").innerHTML = `<span class="err">${esc(e.message)}</span>`;
  } finally {
    btn.disabled = false; btn.textContent = "Run through the stack";
  }
}

async function init() {
  flow(null);
  const list = await (await fetch("/api/scenarios")).json();
  const pathChip = { local: "local", "external-redacted": "redacted", "external-direct": "direct", blocked: "blocked" };
  $("scenarios").innerHTML = list.map((s) => `<button class="sc" data-id="${esc(s.id)}"><b>${esc(s.id)}</b><span class="t">${esc(s.title)}</span><br>
      <span class="chip ${pathChip[s.path] || ""}">${esc(s.path)}</span></button>`).join("");
  for (const b of document.querySelectorAll(".sc")) {
    b.onclick = () => {
      const s = list.find((x) => x.id === b.dataset.id);
      document.querySelectorAll(".sc").forEach((x) => x.classList.toggle("active", x === b));
      $("prompt").value = s.prompt;
      window.__shows = s.shows;
      run(s.prompt);
    };
  }
  // Deep link: /?s=S3 runs that scenario on load -- one bookmark per demo beat.
  const want = new URLSearchParams(location.search).get("s");
  const btn = want && document.querySelector(`.sc[data-id="${CSS.escape(want.toUpperCase())}"]`);
  if (btn) btn.click();
  $("run").onclick = () => {
    const p = $("prompt").value.trim();
    if (!p) return;
    const s = list.find((x) => x.prompt === p);
    window.__shows = s ? s.shows : "";
    if (!s) document.querySelectorAll(".sc").forEach((x) => x.classList.remove("active"));
    run(p);
  };
}
init();
