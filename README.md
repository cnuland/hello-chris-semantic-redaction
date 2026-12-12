# hello-chris-semantic-redaction

**Send clinical questions to a frontier model without sending the patient.**

A runnable reference pattern for routing LLM traffic across a trust boundary on
two dimensions, **sensitivity** and **cost**, using
[llm-d-sc](https://github.com/llm-d-incubation/llm-d-semantic-classifier) for
classification and the [Praxis](https://github.com/praxis-proxy/praxis) gateway
for routing. Requests that are worth sending outside are pseudonymized, checked by
an independent guardrail, sent, and **restored on the way back**, with every
restored value marked `[redacted externally]` and a privacy note appended.

Healthcare (PHI) is the example. The pattern isn't healthcare-specific.

![Architecture](docs/architecture.svg)

| Run it | Command | Needs |
|---|---|---|
| **Locally, no Kubernetes** | `local/up.sh` | Podman |
| **On OpenShift** | `oc apply -k deploy/overlays/tmm` + `hack/openshift-build.sh` | `oc`, a namespace |
| **With GitOps** | `deploy/argocd/application.yaml` | OpenShift GitOps |
| **Demo from a terminal** | `demo/hcsr run --all` | Python 3 (stdlib only) |
| **Demo in a browser** | the portal: `http://localhost:8088` or its Route | |

---

## The idea in one minute

Every request is asked two separate questions:

| | Question | Who answers | Effect |
|---|---|---|---|
| **Sensitivity** | What is this request *allowed* to do? | Praxis gateway, `llm_d_sc` filter → llm-d-sc **sensitivity** classifier | Picks a **trust zone**. Can only remove options. |
| **Cost** | What is it *worth* doing? | Policy service → llm-d-sc **complexity** classifier | Chooses among what the zone allows. |

That gives three exits, plus a guardrail that can veto any request headed for the boundary:

| Exit | When | What crosses the boundary |
|---|---|---|
| ① **Local** | NEVER_EGRESS, or anything SIMPLE/MEDIUM | nothing |
| ② **External · redacted** | INTERNAL / CONFIDENTIAL / REGULATED and COMPLEX/REASONING | pseudonymized text only |
| ③ **External · direct** | PUBLIC and COMPLEX/REASONING | the raw text (after the guardrail confirms no identifiers) |
| ✕ **Blocked** | the guardrail finds missed PHI, never-cross content, or secrets | nothing |

The full matrix is generated from the policy code, so it can't drift from what's enforced (`demo/hcsr matrix`):

```
              SIMPLE        MEDIUM        COMPLEX             REASONING
PUBLIC        local-small   local-large   external-direct     external-direct
INTERNAL      local-small   local-large   external-redacted   external-redacted
CONFIDENTIAL  local-small   local-large   external-redacted   external-redacted
REGULATED     local-small   local-large   external-redacted   external-redacted
NEVER_EGRESS  local-small   local-large   local-large         local-large
```

**Why can REGULATED egress at all?** Under HIPAA, data de-identified to the Safe
Harbor standard is no longer PHI. De-identification is precisely what makes clinical
text shareable, so keeping every REGULATED request local would make redaction
pointless. What redaction *can't* fix is a restriction on the **content** rather
than the identifiers (42 CFR Part 2 substance-use records, psychotherapy notes,
genetic information, HIV status). The guardrail blocks those even when fully
pseudonymized. See [S5](#the-scenarios).

---

## Quick start: Podman (no Kubernetes)

For local development and offline demos. It runs the same containers, the same
Praxis config file and the same scenarios as the OpenShift deployment.

```bash
git clone https://github.com/cnuland/hello-chris-semantic-redaction.git && cd hello-chris-semantic-redaction
# Praxis and the llm_d_sc filter crate are built from source (no published image yet):
git clone --branch v0.5.2 https://github.com/praxis-proxy/praxis.git ~/praxis
git clone https://github.com/cnuland/llm-d-sc-praxis-filter.git ~/llm-d-sc-praxis-filter
local/up.sh            # first run: fetches models (~180 MB), builds images (~15 min, two Rust builds)
demo/hcsr run --all    # every scenario, explained
open http://localhost:8088
local/down.sh          # stop
```

`local/up.sh` starts 11 containers on a Podman network called `hcsr`:

| Container | What it is |
|---|---|
| `hcsr-praxis` | Praxis gateway with the `llm_d_sc` filter compiled in · **:8080** on your machine |
| `hcsr-sc-sensitivity`, `hcsr-sc-complexity` | llm-d-sc, one process per taxonomy (gRPC) |
| `hcsr-policy` | the orchestrator: zone cap, cost decision, redact → guard → send → restore |
| `hcsr-redaction` | healthcare PII detection + reversible pseudonymization; holds the maps |
| `hcsr-guardrail` | independent egress and response checks |
| `hcsr-saas-edge` | the external edge: the only component that talks to the external model |
| `hcsr-sim-local-small`, `-local-large`, `-external` | **simulated vLLM** servers ([llm-d-inference-sim](https://github.com/llm-d/llm-d-inference-sim)), so no GPU is needed |
| `hcsr-portal` | the visual portal · **:8088** |

Prerequisites: Podman 5+ (give the machine 8 GB+ for the Rust builds), `curl`,
`git`, `rsync`, and Python 3 for the CLI. The two Praxis checkouts above can live
anywhere if you set `PRAXIS_ROOT` and `FILTER_REPO`. llm-d-sc is cloned from upstream
automatically, at the pinned commit.

Ports can be changed with `GATEWAY_PORT`, `PORTAL_PORT`, `POLICY_PORT`.

---

## The CLI

Standard library only. It talks to the gateway exactly as the portal does.

```bash
demo/hcsr list                         # the scenarios
demo/hcsr run S3                       # one scenario, every stage shown
demo/hcsr run --all                    # all of them
demo/hcsr run --all --check            # assert each expected outcome (exit 1 on mismatch)
demo/hcsr ask "Patient: Jane Roe, MRN: 7731902 ... derive step by step ..."
demo/hcsr run S3 --json                # the raw exchange record
demo/hcsr matrix

# against OpenShift
export HCSR_GATEWAY=https://$(oc get route hcsr-gateway -o jsonpath='{.spec.host}')
demo/hcsr run --all
```

Each run prints six stages: **classify** (both dimensions, with scores) → **decide**
(matrix cell + rationale + the gateway's zone) → **redact** (what you wrote vs.
what crossed) → **guardrail** (every rail's verdict) → **across the boundary** (the
external model's own receipt of what it received) → **answer** (restored, marked,
with the privacy note).

---

## The portal

Open `http://localhost:8088` (Podman) or the `hcsr-portal` Route (OpenShift). Pick
a scenario or paste your own text. The portal shows the request's path lit up
across the trust boundary, both classifications, the highlighted matrix cell, a
side-by-side diff of the raw and pseudonymized text, every guardrail rail, the
external receipt, and the restored answer.

Deep links run a scenario on load, one bookmark per beat of a talk:
`/?s=S1`, `/?s=S3`, `/?s=S5`, ...

**Deploying the portal on its own.** The portal is a thin proxy plus one page. Its
only setting is `GATEWAY_URL`:

```bash
oc apply -k deploy/portal                       # alongside a stack in the same namespace
oc set env deploy/hcsr-portal GATEWAY_URL=https://<some-other-gateway>   # or point it anywhere
podman run -p 8088:8080 -e GATEWAY_URL=http://host.containers.internal:8080 localhost/hcsr-portal:local
```

---

## OpenShift and GitOps

### Kustomize

```
deploy/
├── base/                 the whole pattern, namespace-agnostic
│   ├── classifiers.yaml    llm-d-sc ×2 (weights from the ModelCar via initContainer)
│   ├── models.yaml         three simulated vLLM servers
│   ├── services.yaml       redaction, guardrail, saas-edge, policy (+3 zone Services)
│   ├── gateway.yaml        Praxis + Route
│   ├── networkpolicy.yaml  the trust boundary, enforced
│   ├── images.yaml         ImageStreams (lookupPolicy: local)
│   ├── builds.yaml         BuildConfigs
│   └── praxis/config.yaml  THE gateway config (shared with Podman)
├── portal/               standalone portal (included by base)
├── overlays/tmm/         sets namespace: user-cnuland
└── argocd/               application.yaml (shared instance) · namespaced/ (own instance)
```

Deploy to any namespace:

```bash
oc project my-namespace
cp -r deploy/overlays/tmm deploy/overlays/mine && sed -i '' 's/user-cnuland/my-namespace/' deploy/overlays/mine/kustomization.yaml
oc apply -k deploy/overlays/mine
hack/openshift-build.sh        # builds all 8 images in-cluster (~6 min); works from an arm64 laptop
hack/e2e.sh                    # TARGET=openshift hack/e2e.sh validates the live deployment
```

Nothing in `base/` names a cluster or a registry. Pods reference `hcsr-policy:latest`
and resolve it through the namespace's ImageStream, and Routes take the cluster's
default domain. llm-d-sc is built from upstream Git at the pinned commit
`e660fff`. The others are binary builds, so the cluster doesn't need to reach this repo.

### OpenShift GitOps (Argo CD)

Pick one of two options. Either way, build the images once with
`hack/openshift-build.sh`: Argo CD syncs the BuildConfigs and ImageStreams, but
builds themselves are imperative. Image pushes are ignored for diffing. If you
fork, change `repoURL`, and point `source.path` at your own overlay.

**A. The cluster's shared instance** (needs rights in `openshift-gitops`):

```bash
oc label namespace <ns> argocd.argoproj.io/managed-by=openshift-gitops
oc apply -f deploy/argocd/application.yaml
```

**B. A namespace-scoped instance** (only needs your own project). This is how the
TMM deployment is reconciled; see [deploy/argocd/namespaced](deploy/argocd/namespaced/README.md):

```bash
oc apply -f deploy/argocd/namespaced/argocd.yaml
oc wait --for=jsonpath='{.status.phase}'=Available argocd/hcsr-gitops --timeout=300s
oc apply -f deploy/argocd/namespaced/application.yaml
oc get application hello-chris-semantic-redaction      # Synced / Healthy
```

### What the NetworkPolicies enforce

These are verified on the live TMM deployment with probes from inside the pods:

| Attempt | Result |
|---|---|
| any pod → policy service (bypassing Praxis) | **blocked** |
| any pod → redaction service (the mapping store) | **blocked** |
| policy / redaction / guardrail / classifiers / gateway → internet | **blocked** |
| saas-edge → internet | allowed: the single exit |

The policies select only this demo's pods, so it's safe in a shared namespace.

---

## The scenarios

All prompts are **synthetic**. Names, numbers and records are invented.

| | Scenario | Path | What it shows |
|---|---|---|---|
| **S1** | Normal resting heart rate? | ① local-small | **Cost.** Allowed out, but not worth paying for. |
| **S2** | Derive the BMI 703 constant | ③ direct | Hard and public. The only raw egress, and still guardrail-checked. |
| **S3** | Differential diagnosis for a named patient | ② redacted | **The headline.** Ten identifier mentions pseudonymized, sent, then restored with markers and a privacy note. |
| **S4** | Summarize discharge instructions | ① local-large | **Both dimensions.** PHI could go out redacted, but a routine task isn't worth it. |
| **S5** | Analgesia plan for a patient in an opioid treatment program | ✕ R2 | 42 CFR Part 2 content can't cross even pseudonymized. |
| **S6** | Patient with an NHS number and a site-local chart ID | ✕ R1b | **Defense in depth.** The redactor misses the chart ID; the guardrail's *own* detectors catch it. |
| **S7** | Public math question with an SSN pasted in | ✕ R1 | The classifier says PUBLIC; the guardrail is all that stands between the SSN and a third party. |

### A 10-minute walkthrough

1. **Open with S1, then S2.** Same zone, different exits: cost is a real dimension.
2. **S3 is the centerpiece.** Point at stage 3 (`Maria Delgado` → `<PERSON_1>`), then
   stage 5, the external model's own receipt: no names, no MRN, no address.
   Finish on stage 6: the answer comes back with real values, each tagged
   `[redacted externally]`, and a privacy note listing what was hidden.
3. **S4.** Sensitive and allowed to leave, but it stays. The cheapest protection
   is not sending it.
4. **S5, S6, S7: three different ways a request gets stopped.** Content (R2),
   a redactor blind spot (R1b), a classifier blind spot (R1).
5. **Close on failure.** Stop the sensitivity classifier
   (`podman stop hcsr-sc-sensitivity` or `oc scale deploy/hcsr-sc-sensitivity --replicas=0`)
   and rerun S3. It stays local. Both the gateway and the policy service fail closed.

---

## How it works

### Request path

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant G as Praxis + llm_d_sc
    participant S as llm-d-sc (sensitivity)
    participant P as Policy
    participant K as llm-d-sc (complexity)
    participant R as Redaction
    participant Q as Guardrail
    participant E as saas-edge → external model
    C->>G: POST /v1/chat/completions
    G->>S: Classify (gRPC)
    S-->>G: REGULATED
    G->>P: forward to cluster redact-egress (= port 8081) + x-llm-d-sc-* headers
    P->>K: Classify (gRPC)
    K-->>P: REASONING
    Note over P: decide(REGULATED, REASONING, cap=redact-egress) → external-redacted
    P->>R: /redact
    R-->>P: sanitized text + opaque mapping_id (map stays in R)
    P->>Q: /check/egress (R1 R1b R2 R3 R4)
    Q-->>P: ALLOW
    P->>E: placeholders only ─── trust boundary ───
    E-->>P: answer + receipt of what it received
    P->>Q: /check/response (R5)
    P->>R: /restore (mapping_id) → values + [redacted externally] + PRIVACY NOTE; map forgotten
    P-->>C: OpenAI response + full exchange record
```

### Design decisions worth knowing

- **The zone is a port, not a header.** Praxis's three clusters are three ports on
  the policy service. The zone is read from the socket a request arrived on and
  applied as a **cap that can only tighten**, so no header or later step can widen it.
- **Fail closed, twice.** Praxis's `default_cluster` is `local` (the usual llm-d-sc
  posture is fail-open; here an unclassified prompt must stay inside). The policy
  service independently treats a missing or failed classification as NEVER_EGRESS.
- **The mapping never leaves the redaction service.** Callers get an opaque
  `mapping_id`. The map is dropped after restore (or on a guardrail block), not at its TTL.
- **The guardrail isn't a second copy of the redactor.** R1 re-runs the redactor's
  detectors, which catches pipeline failures. R1b runs the guardrail's **own**
  detectors, tuned for recall (long digit runs near record vocabulary, identifier-shaped
  tokens, bare dates). The redactor optimizes precision because false positives mangle
  the text; the guardrail optimizes recall because a false positive only costs a block.
- **Restoration adds; it doesn't silently replace.** Each restored value carries the
  inline marker, and the footer lists every placeholder → value. Placeholders the
  model *invented* are never substituted, and R5 flags them.
- **No PHI in logs.** Services log entity *types* and *counts*. Guardrail evidence
  lists types, never values.

### Healthcare detection

The 12 entity types are MRN, NPI (Luhn with the 80840 prefix), DEA (checksum), SSN,
insurance member ID, date of birth, email, phone, street address with city/state/ZIP
(Safe Harbor removes geography below state level), person (titled or labelled names),
ICD-10 code, and ZIP. Quasi-identifiers (DOB, ZIP, ICD-10) are scored in combination
by R3. Every occurrence of a detected value is redacted, including bare repeat mentions.

---

## Testing

```bash
python3 -m venv .venv && .venv/bin/pip install -r services/policy/requirements.txt pytest
.venv/bin/python -m pytest tests          # 41 unit tests: detection, missed PII, restore, rails, matrix
hack/e2e.sh                               # live Podman stack
TARGET=openshift hack/e2e.sh              # live OpenShift deployment
```

`hack/e2e.sh` runs every scenario through the gateway and asserts its outcome. On
redacted runs it also asserts that no restored value reached the external model and
that the marker and privacy note are present. It exercises the portal API, then
stops the sensitivity classifier and confirms a REGULATED prompt stays local.

---

## Honest limits

- **The models are simulated.** The vLLM servers are `llm-d-inference-sim`. Local
  models return placeholder text. The external model runs in **echo** mode, so it
  returns the de-identified prompt it received, which makes every placeholder visibly
  round-trip. Point `saas-edge` at a real provider (`UPSTREAM_BASE_URL`,
  `UPSTREAM_API_KEY`, `UPSTREAM_MODEL`) and the answer becomes real reasoning over
  pseudonyms; nothing else changes. **The classifiers are real.** Both llm-d-sc
  models run with their published weights, and every routing decision in the demo is genuine.
- **Detection is pattern-based**, with checksums where formats have them. It doesn't
  use NER, so unlabelled names in free prose can be missed. That is the case R1b
  and R3 exist for, and a production deployment should add an NER engine.
- **The sensitivity classifier reads topic, not identifiers.** It labels nearly any
  clinical text REGULATED, rarely says NEVER_EGRESS, and its PUBLIC/INTERNAL margin is
  often a few hundredths. The design assumes this: INTERNAL is redacted rather than
  sent direct, R2 enforces never-cross categories independently, and the direct path
  is guardrail-checked (S7). Scenario prompts were checked against the live classifiers.
- **This is a reference pattern, not a compliance certification.**

## Repository layout

```
services/   redaction · guardrail · policy · saas-edge · portal   (FastAPI, UBI9 Python 3.12)
demo/       scenarios.json · hcsr (CLI)
local/      up.sh · down.sh                                       (Podman)
deploy/     base · portal · overlays/tmm · argocd · modelcar
hack/       build-images · build-praxis · build-modelcar · fetch-models · openshift-build · e2e
tests/      unit tests
docs/       architecture.svg
```

Components reused rather than rebuilt: **llm-d-sc** (upstream, pinned `e660fff`,
models digest-pinned in `hack/models.lock`), **Praxis** with the
**llm-d-sc-praxis-filter** crate (built with a workspace `[patch]` so the filter and
the server share one `praxis_filter`; see `hack/build-praxis.sh`), and
**llm-d-inference-sim** `v1.0.2`.
