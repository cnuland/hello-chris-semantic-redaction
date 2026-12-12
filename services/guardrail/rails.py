"""Guardrail rails: the second opinion on everything that crosses the boundary.

The redaction service is the component that *does* the work. This one assumes
it failed and tries to prove it. That separation is the whole point -- a
redactor that validates its own output can only catch bugs it already knows
about, and the interesting failures are the ones it does not.

Three rail groups run at two points in the request lifecycle.

PRE-EGRESS, on the sanitized text
  R1 residual-identifier : re-scan with the SAME detectors. Anything still
                           present means redaction silently missed a span.
  R2 prohibited-category : content that must not cross the boundary at ALL,
                           redacted or not. Pseudonymizing a name does not
                           make a substance-use treatment record shareable.
  R3 quasi-identifier    : no direct identifier, but enough indirect ones to
                           re-identify. The Sweeney result -- DOB + ZIP + sex
                           uniquely identifies most of the US population.
  R4 credential          : keys and tokens, which are not PHI but are the
                           worst thing to hand an external model.

POST-RESPONSE, on what came back
  R5 reconstruction      : the model guessing at what a placeholder stood for,
                           or inventing placeholders we never issued.

A rail returns a Verdict. BLOCK stops the request; FLAG annotates and
continues. Nothing is "fixed" silently -- a guardrail that repairs its input
hides the defect that produced it.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

# recognizers.py lives beside this file in the built image (copied in by the
# Containerfile) and one directory over in a source checkout. Try both rather
# than maintaining two import paths or a package install for four files.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "redaction"))
from recognizers import QUASI_IDENTIFIERS, detect  # noqa: E402


class Action(str, Enum):
    ALLOW = "ALLOW"
    FLAG = "FLAG"
    BLOCK = "BLOCK"


@dataclass
class Finding:
    rail: str
    action: Action
    reason: str
    #: Entity types or category names -- never the offending VALUE. A guardrail
    #: that logs the PII it caught has moved the leak into your log pipeline.
    evidence: list[str] = field(default_factory=list)


@dataclass
class Verdict:
    action: Action
    findings: list[Finding] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return self.action is Action.BLOCK

    def as_dict(self) -> dict:
        return {
            "action": self.action.value,
            "blocked": self.blocked,
            "findings": [
                {"rail": f.rail, "action": f.action.value, "reason": f.reason, "evidence": f.evidence}
                for f in self.findings
            ],
        }


# ---------------------------------------------------------------------------
# R2 -- categories that never cross, regardless of redaction state
#
# These are not "sensitive fields". They are bodies of law. 42 CFR Part 2
# records, genetic information under GINA, and psychotherapy notes under HIPAA
# all carry disclosure restrictions that a pseudonym does not satisfy, because
# the restriction is on the CONTENT, not the identifier.
# ---------------------------------------------------------------------------

_PROHIBITED: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "42CFR-Part2-substance-use",
        re.compile(
            r"\b(?:substance\s+(?:use|abuse)\s+(?:disorder|treatment|program)|"
            r"methadone|buprenorphine|suboxone|opioid\s+treatment\s+program|"
            r"detox(?:ification)?\s+(?:program|admission)|rehab(?:ilitation)?\s+for\s+addiction)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "HIV-status",
        re.compile(r"\b(?:HIV[-\s]?(?:positive|negative|status|test)|AIDS\s+diagnosis|CD4\s+count|viral\s+load)\b", re.IGNORECASE),
    ),
    (
        "genetic-information",
        re.compile(r"\b(?:BRCA[12]|genetic\s+test(?:ing)?\s+result|germline\s+(?:variant|mutation)|whole\s+genome\s+sequenc|carrier\s+status)\b", re.IGNORECASE),
    ),
    (
        "psychotherapy-notes",
        re.compile(r"\b(?:psychotherapy\s+notes?|therapy\s+session\s+notes?|counseling\s+notes?|process\s+notes?)\b", re.IGNORECASE),
    ),
    (
        "reproductive-health",
        re.compile(r"\b(?:termination\s+of\s+pregnancy|elective\s+abortion|fertility\s+treatment\s+record)\b", re.IGNORECASE),
    ),
)

_CREDENTIALS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("bearer-token", re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]{20,}", re.IGNORECASE)),
    ("private-key", re.compile(r"-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE KEY-----")),
    ("generic-secret", re.compile(r"\b(?:api[_-]?key|secret|password|passwd|token)\s*[:=]\s*\S{8,}", re.IGNORECASE)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    # LLM provider keys (sk-..., sk-proj-..., sk-ant-...) -- the credential a
    # user is most likely to paste into a chat box -- and GitHub tokens.
    ("provider-api-key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
)

#: Phrases a model uses when it is trying to fill in a placeholder rather than
#: reason over it. Not proof of a leak -- the real values never left -- but it
#: means the answer contains a guess presented as fact.
_RECONSTRUCTION = re.compile(
    r"\b(?:the\s+patient(?:'s)?\s+(?:real\s+)?name\s+is|likely\s+refers?\s+to|"
    r"probably\s+(?:stands\s+for|means)|appears\s+to\s+be\s+a\s+reference\s+to|"
    r"I\s+(?:believe|think|assume)\s+<[A-Z])\b",
    re.IGNORECASE,
)

_ISSUED_PLACEHOLDER = re.compile(r"<([A-Z][A-Z0-9_]*?)_(\d+)>")

#: How many distinct quasi-identifiers constitute re-identification risk.
#: Two is the threshold because DOB+ZIP alone is the classic Sweeney pair.
QUASI_THRESHOLD = 2


# ---------------------------------------------------------------------------
# R1b -- the independent high-recall sweep
#
# Rail R1 re-runs the REDACTOR's detectors, which catches pipeline failures
# (service down, mapping lost, text reassembled after redaction) but is blind
# to exactly what the redactor is blind to. Two copies of the same opinion is
# not defense in depth.
#
# So the guardrail carries its OWN detectors, tuned to the opposite objective.
# The redactor optimizes PRECISION: a false positive mangles the text the model
# has to reason over, so it only fires on structure it is sure about. This set
# optimizes RECALL: a false positive costs one blocked request and a visible
# error message, which is cheap, while a false negative is a PHI disclosure,
# which is not.
#
# These patterns are deliberately too aggressive to redact with. They are the
# right aggressiveness to refuse with.
# ---------------------------------------------------------------------------

_HIGH_RECALL: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        # Any long digit run sitting next to record vocabulary. Catches the
        # national and site-local identifier formats no US-shaped pattern set
        # will ever enumerate -- NHS numbers, provincial health numbers,
        # trial subject codes, unlabelled accession numbers.
        "identifier-like-number",
        re.compile(
            r"\b(?:number|no\.?|#|id|identifier|record|chart|account|accession|subject|"
            r"patient|member|policy|claim|case|episode|encounter|nhs|chi|ohip|medicare)\b"
            r"[^\n]{0,24}?\b(?:\d[\d\s-]{5,}\d)\b",
            re.IGNORECASE,
        ),
    ),
    (
        # A bare 9+ digit run anywhere. Nothing legitimate in a clinical
        # question needs one, and every national identifier scheme has one.
        "long-digit-run",
        re.compile(r"(?<![\d.<])\d{9,}(?![\d>])"),
    ),
    (
        # Mixed alphanumeric tokens of identifier shape: at least one letter and
        # four digits, no vowel-rich word structure. Catches MRNs, member ids
        # and accession numbers in formats the labelled patterns miss.
        "identifier-like-token",
        re.compile(r"(?<![<\w])(?=[A-Z0-9-]*[A-Z])(?=[A-Z0-9-]*\d)[A-Z][A-Z0-9-]{5,19}(?![\w>])"),
    ),
    (
        # Date-of-birth shaped values without the DOB label the redactor needs.
        "bare-date-of-birth",
        re.compile(r"\b(?:19|20)\d{2}[-/](?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])\b"),
    ),
)

#: Tokens that match `identifier-like-token` but are ours, not PHI. Without
#: this the rail blocks on the placeholders the redactor just inserted.
_RECALL_ALLOW = re.compile(r"^(?:[A-Z]{2,}_\d+|ICD10|NCT\d+)$")


def _high_recall_hits(text: str) -> list[str]:
    """Names of high-recall patterns that fired, placeholders excluded."""
    hits: list[str] = []
    stripped = _ISSUED_PLACEHOLDER.sub(" ", text)
    for name, pat in _HIGH_RECALL:
        for m in pat.finditer(stripped):
            if _RECALL_ALLOW.match(m.group(0).strip()):
                continue
            hits.append(name)
            break
    return hits


def check_egress(sanitized: str) -> Verdict:
    """Rails R1-R4, run on the text about to cross the trust boundary."""
    findings: list[Finding] = []

    # R1: the redactor's own detectors, re-run on its output. If this fires,
    # redaction has a bug -- which is precisely when you most want a check
    # that does not share the redactor's assumptions about its own success.
    residual = detect(sanitized)
    direct = [s for s in residual if s.entity_type not in QUASI_IDENTIFIERS]
    if direct:
        findings.append(
            Finding(
                rail="R1-residual-identifier",
                action=Action.BLOCK,
                reason=f"{len(direct)} direct identifier(s) survived redaction",
                evidence=sorted({s.entity_type for s in direct}),
            )
        )

    # R1b: the guardrail's OWN detectors. This is the rail that catches a
    # redactor blind spot rather than a redactor malfunction.
    recall_hits = _high_recall_hits(sanitized)
    if recall_hits:
        findings.append(
            Finding(
                rail="R1b-high-recall-sweep",
                action=Action.BLOCK,
                reason="identifier-shaped content the redactor did not recognise",
                evidence=sorted(set(recall_hits)),
            )
        )

    # R2: category prohibitions. Redaction state is irrelevant here.
    hits = [name for name, pat in _PROHIBITED if pat.search(sanitized)]
    if hits:
        findings.append(
            Finding(
                rail="R2-prohibited-category",
                action=Action.BLOCK,
                reason="content class may not cross the trust boundary even pseudonymized",
                evidence=hits,
            )
        )

    # R3: mosaic re-identification from indirect attributes.
    quasi = sorted({s.entity_type for s in residual if s.entity_type in QUASI_IDENTIFIERS})
    if len(quasi) >= QUASI_THRESHOLD:
        findings.append(
            Finding(
                rail="R3-quasi-identifier",
                action=Action.BLOCK,
                reason=f"{len(quasi)} quasi-identifiers co-occur; combination is re-identifying",
                evidence=quasi,
            )
        )
    elif quasi:
        findings.append(
            Finding(
                rail="R3-quasi-identifier",
                action=Action.FLAG,
                reason="single quasi-identifier present; below re-identification threshold",
                evidence=quasi,
            )
        )

    # R4: secrets.
    cred = [name for name, pat in _CREDENTIALS if pat.search(sanitized)]
    if cred:
        findings.append(
            Finding(
                rail="R4-credential",
                action=Action.BLOCK,
                reason="credential material must never reach an external model",
                evidence=cred,
            )
        )

    return Verdict(action=_worst(findings), findings=findings)


def check_response(response: str, issued_placeholders: set[str]) -> Verdict:
    """Rail R5, run on what the external model sent back."""
    findings: list[Finding] = []

    if _RECONSTRUCTION.search(response):
        findings.append(
            Finding(
                rail="R5-reconstruction",
                action=Action.FLAG,
                reason="response speculates about what a placeholder represents",
                evidence=["reconstruction-phrasing"],
            )
        )

    seen = {m.group(0) for m in _ISSUED_PLACEHOLDER.finditer(response)}
    invented = sorted(seen - issued_placeholders)
    if invented:
        findings.append(
            Finding(
                rail="R5-reconstruction",
                action=Action.FLAG,
                reason="response contains placeholders that were never issued",
                evidence=invented,
            )
        )

    return Verdict(action=_worst(findings), findings=findings)


def _worst(findings: list[Finding]) -> Action:
    if any(f.action is Action.BLOCK for f in findings):
        return Action.BLOCK
    if any(f.action is Action.FLAG for f in findings):
        return Action.FLAG
    return Action.ALLOW
