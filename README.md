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
| **Any Kubernetes cluster** | `kubectl apply -k deploy/base -n hcsr` | `kubectl` |
| **OpenShift** | `oc apply -k deploy/overlays/openshift -n hcsr` | `oc` |
| **GitOps** | `deploy/argocd/` (Argo CD or OpenShift GitOps) | Argo CD |
| **Demo from a terminal** | `demo/hcsr run --all` | Python 3 (stdlib only) |
| **Demo in a browser** | the portal: `http://localhost:8088`, a port-forward, or its Route | |

Images are published multi-arch (amd64 + arm64) at `quay.io/cnuland/hcsr-*` and
`ghcr.io/cnuland/hcsr-*` (byte-identical mirrors), so nothing has to be built to run
the pattern. Building from source is optional.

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

For local development and laptop demos. It runs the same containers, the same
Praxis config file and the same scenarios as the Kubernetes deployment.

```bash
git clone https://github.com/cnuland/hello-chris-semantic-redaction.git
cd hello-chris-semantic-redaction
local/up.sh            # pulls the published images from quay.io/cnuland (~2.3 GB download) and starts the stack
demo/hcsr run --all    # every scenario, explained
open http://localhost:8088   # macOS; on Linux use xdg-open, or just browse to it
local/down.sh          # stop (keeps the images and the 'hcsr' network, so the next up.sh is fast)
```

`local/up.sh` starts 11 containers on a Podman network called `hcsr`:

| Container | What it is |
|---|---|
| `hcsr-praxis` | Praxis gateway with the `llm_d_sc` filter compiled in · **:8080** on your machine |
| `hcsr-sc-sensitivity`, `hcsr-sc-complexity` | llm-d-sc, one process per taxonomy (gRPC); weights mounted from the ModelCar image |
| `hcsr-policy` | the orchestrator: zone cap, cost decision, redact → guard → send → restore |
| `hcsr-redaction` | healthcare PII detection + reversible pseudonymization; holds the maps |
| `hcsr-guardrail` | independent egress and response checks |
| `hcsr-saas-edge` | the external edge: the only component that talks to the external model |
| `hcsr-sim-local-small`, `-local-large`, `-external` | **simulated vLLM** servers ([llm-d-inference-sim](https://github.com/llm-d/llm-d-inference-sim)), so no GPU is needed |
| `hcsr-portal` | the visual portal · **:8088** |

Prerequisites: Podman 5+, `curl`, and Python 3.9+ for the CLI (standard library only;
the macOS `/usr/bin/python3` works). Ports can be changed
with `GATEWAY_PORT`, `PORTAL_PORT`, `POLICY_PORT`.

To remove everything afterwards, including the images and the network:

```bash
local/down.sh
podman network rm hcsr
podman images --format '{{.Repository}}:{{.Tag}}' | grep -E '/cnuland/hcsr-|llm-d-inference-sim' | xargs podman rmi
```

### Building from source (optional)

```bash
git clone --branch v0.5.2 https://github.com/praxis-proxy/praxis.git ~/praxis
git clone https://github.com/cnuland/llm-d-sc-praxis-filter.git ~/llm-d-sc-praxis-filter
BUILD=1 local/up.sh                       # builds all 8 images locally (~20 min: two Rust builds)
PREFIX=quay.io/me/hcsr- TAG=v1 PUSH=1 hack/build-images.sh   # build and push to your own registry
```

Give the Podman machine 8 GB+ of memory for the Rust builds. llm-d-sc is cloned from
upstream at a pinned commit; set `PRAXIS_ROOT` / `FILTER_REPO` if your Praxis
checkouts live elsewhere. `.github/workflows/images.yml` builds the published images
the same way, on native amd64 and arm64 runners.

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

# against a cluster
kubectl port-forward -n hcsr svc/hcsr-praxis 8080:8080 &                      # any Kubernetes
export HCSR_GATEWAY=https://$(oc get route hcsr-gateway -n hcsr -o jsonpath='{.spec.host}')   # or an OpenShift Route
demo/hcsr run --all
```

Each run prints six stages: **classify** (both dimensions, with scores) → **decide**
(matrix cell + rationale + the gateway's zone) → **redact** (what you wrote vs.
what crossed) → **guardrail** (every rail's verdict) → **across the boundary** (the
external model's own receipt of what it received) → **answer** (restored, marked,
with the privacy note).

---

## The portal

Open `http://localhost:8088` (Podman or a port-forward) or the `hcsr-portal` Route (OpenShift). Pick
a scenario or paste your own text. The portal shows the request's path lit up
across the trust boundary, both classifications, the highlighted matrix cell, a
side-by-side diff of the raw and pseudonymized text, every guardrail rail, the
external receipt, and the restored answer.

Deep links run a scenario on load, one bookmark per beat of a talk:
`/?s=S1`, `/?s=S3`, `/?s=S5`, ...

The page talks to a small JSON API, which is also handy for scripted checks:
`GET /api/scenarios`, `GET /api/matrix`, and `POST /api/run` with `{"prompt": "..."}`.

**Deploying the portal on its own.** The portal is a thin proxy plus one page. Its
only setting is `GATEWAY_URL`:

```bash
kubectl apply -k deploy/portal -n <ns>                                      # alongside a stack in the same namespace
kubectl set env -n <ns> deploy/hcsr-portal GATEWAY_URL=https://<some-other-gateway>   # or point it anywhere
podman run -p 8088:8080 -e GATEWAY_URL=https://<any-gateway> quay.io/cnuland/hcsr-portal:main
```

---

## Kubernetes, OpenShift and GitOps

### Layout

```
deploy/
├── base/                 the whole pattern, for ANY Kubernetes cluster (no namespace set)
│   ├── classifiers.yaml    llm-d-sc ×2 (weights from the ModelCar image via initContainer)
│   ├── models.yaml         three simulated vLLM servers
│   ├── services.yaml       redaction, guardrail, saas-edge, policy (+3 zone Services)
│   ├── gateway.yaml        Praxis
│   ├── networkpolicy.yaml  the trust boundary, enforced
│   ├── praxis/config.yaml  THE gateway config (shared with Podman)
│   └── kustomization.yaml  image pins (ghcr.io/cnuland/hcsr-*)
├── portal/               standalone portal (included by base)
├── overlays/openshift/   base + TLS Routes
└── argocd/               kubernetes.yaml · openshift.yaml · namespaced/
```

### Any Kubernetes cluster

```bash
kubectl create namespace hcsr
kubectl apply -k deploy/base -n hcsr
kubectl rollout status -n hcsr deploy/hcsr-praxis deploy/hcsr-policy deploy/hcsr-sc-sensitivity
kubectl port-forward -n hcsr svc/hcsr-portal 8088:8080 &     # portal
kubectl port-forward -n hcsr svc/hcsr-praxis 8080:8080 &     # gateway, for the CLI
TARGET=kubernetes NAMESPACE=hcsr hack/e2e.sh                 # validate
```

No namespace is baked in: pass any one with `-n`. For an Ingress, point it at
the `hcsr-portal` and `hcsr-praxis` Services (port 8080).

**CNI requirement.** The NetworkPolicies need a CNI that enforces them *statefully*,
meaning replies to connections a pod starts are allowed back in. OVN-Kubernetes
(OpenShift), Calico and Cilium all do. **kind's default CNI (kindnet) doesn't**: every
pod with an ingress policy loses its replies, DNS included, and nothing works. For
kind, use Calico:

```bash
cat > kind-calico.yaml <<'K'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
networking: {disableDefaultCNI: true, podSubnet: 192.168.0.0/16}
K
kind create cluster --name hcsr --config kind-calico.yaml
kubectl apply -f https://raw.githubusercontent.com/projectcalico/calico/v3.33.1/manifests/calico.yaml
kubectl -n kube-system rollout status ds/calico-node --timeout=300s
```

### OpenShift

```bash
oc new-project hcsr
oc apply -k deploy/overlays/openshift -n hcsr
oc get route hcsr-portal -n hcsr -o jsonpath='https://{.spec.host}{"\n"}'
TARGET=openshift NAMESPACE=hcsr hack/e2e.sh
```

Everything runs under the default `restricted-v2` SCC. No extra privileges.

### GitOps (Argo CD / Red Hat OpenShift GitOps)

| Your Argo CD | Apply | Syncs |
|---|---|---|
| Upstream Argo CD in `argocd` | `kubectl apply -n argocd -f deploy/argocd/kubernetes.yaml` | `deploy/base` → namespace `hcsr` |
| OpenShift GitOps (`openshift-gitops`) | `oc apply -f deploy/argocd/openshift.yaml` | `deploy/overlays/openshift` → namespace `hcsr` |
| None you can use cluster-wide | [deploy/argocd/namespaced](deploy/argocd/namespaced/README.md) | your own instance, in your own namespace |

All three auto-sync with prune and self-heal. If you fork, change `repoURL`. To pin
a release, set `targetRevision` to a tag and the image tags in
`deploy/base/kustomization.yaml` to match.

### Your own images

```bash
cd deploy/base
kustomize edit set image hcsr-policy=quay.io/me/hcsr-policy:v1    # repeat per image, or edit images: directly
```

### What the NetworkPolicies enforce

These were verified with probes from inside the pods, on OpenShift (OVN-Kubernetes)
and on Kubernetes (kind + Calico), with identical results:

| Attempt | Result |
|---|---|
| any pod → policy service (bypassing Praxis) | **blocked** |
| any pod → redaction service (the mapping store) | **blocked** |
| policy / redaction / guardrail / classifiers / gateway → internet | **blocked** |
| saas-edge → internet | allowed: the single exit |

The policies select only this pattern's pods, so it's safe in a shared namespace.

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
   (`podman stop hcsr-sc-sensitivity` or `kubectl scale -n hcsr deploy/hcsr-sc-sensitivity --replicas=0`)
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
TARGET=kubernetes NAMESPACE=hcsr hack/e2e.sh   # any cluster (port-forward); validated on kind + Calico
TARGET=openshift  NAMESPACE=hcsr hack/e2e.sh   # OpenShift (Routes)

# GitOps-managed? Self-heal would restore the classifier during the fail-closed
# test, so name the Application and the script pauses auto-sync for that step:
ARGOCD_APP=hello-chris-semantic-redaction ARGOCD_NS=openshift-gitops TARGET=openshift NAMESPACE=hcsr hack/e2e.sh
```

`hack/e2e.sh` runs every scenario through the gateway and asserts its outcome. On
redacted runs it also asserts that no restored value reached the external model and
that the marker and privacy note are present. It exercises the portal API, then
stops the sensitivity classifier and confirms a REGULATED prompt stays local.
Validated end to end on Podman, on Kubernetes (kind + Calico), and on OpenShift
deployed by Argo CD.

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
deploy/     base · portal · overlays/openshift · argocd · modelcar
hack/       build-images · build-praxis · build-modelcar · fetch-models · e2e
.github/    images.yml: multi-arch image builds to GHCR
tests/      unit tests
docs/       architecture.svg
```

Components reused rather than rebuilt: **llm-d-sc** (upstream, pinned `e660fff`,
models digest-pinned in `hack/models.lock`), **Praxis** with the
**llm-d-sc-praxis-filter** crate (built with a workspace `[patch]` so the filter and
the server share one `praxis_filter`; see `hack/build-praxis.sh`), and
**llm-d-inference-sim** `v1.0.2`.
