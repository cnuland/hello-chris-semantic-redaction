"""Healthcare entity recognizers.

Deterministic, auditable detectors for the identifier classes that actually
appear in clinical text. Every recognizer returns character spans so the
pseudonymizer can do a reversible, offset-exact substitution.

Why deterministic patterns and not a model by default
-----------------------------------------------------
This set is the `builtin` engine. It has no ML dependency, so the whole stack
boots in seconds under Podman and runs identically in CI. The service exposes
one HTTP contract and `REDACTION_ENGINE=presidio` swaps in Presidio + GLiNER
behind it (see engine_presidio.py) for deployments that want statistical NER.

The contract -- not the detector -- is the part of this pattern worth copying.

A note on what is deliberately NOT here
---------------------------------------
There is no "confidence" field that callers can threshold. A redactor that
emits maybe-PII at 0.4 invites someone downstream to let it through. Either a
span is redacted or it is not, and the guardrail independently re-scans the
output. Two cheap certain passes beat one expensive uncertain one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Span:
    """One detected entity: a half-open character range and its type."""

    start: int
    end: int
    entity_type: str
    text: str
    recognizer: str

    def overlaps(self, other: "Span") -> bool:
        return self.start < other.end and other.start < self.end


# ---------------------------------------------------------------------------
# Pattern recognizers
#
# Ordering matters only for overlap resolution (see `detect`), where a longer
# match wins. The patterns themselves are independent.
# ---------------------------------------------------------------------------

#: Medical Record Number. Site-specific by nature, so this covers the common
#: labelled forms rather than pretending there is a national format.
_MRN = re.compile(
    r"\b(?:MRN|Medical\s+Record\s+(?:Number|No\.?|#)|Record\s+#)\s*[:#]?\s*([A-Z]{0,3}\d{6,10})\b",
    re.IGNORECASE,
)

#: National Provider Identifier: exactly 10 digits, Luhn-checked below.
_NPI = re.compile(r"\b(?:NPI|National\s+Provider\s+(?:Identifier|ID))\s*[:#]?\s*(\d{10})\b", re.IGNORECASE)

#: US SSN. Excludes the ranges SSA never issues, so "000-12-3456" is not an SSN.
_SSN = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")

#: DEA registration: two letters, then 7 digits. Checksum validated below.
_DEA = re.compile(r"\b(?:DEA\s*[:#]?\s*)?([ABFGMPRH][A-Z]\d{7})\b")

#: Insurance member / policy identifiers, as labelled in claims text.
_MEMBER_ID = re.compile(
    r"\b(?:Member\s+ID|Policy\s+(?:Number|No\.?|#)|Subscriber\s+ID|Group\s+(?:Number|#))"
    r"\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{5,17})\b",
    re.IGNORECASE,
)

#: ICD-10-CM diagnosis codes. A diagnosis is not an identifier, but paired with
#: anything else it is re-identifying, and the guardrail treats it that way.
_ICD10 = re.compile(r"\b([A-TV-Z]\d{2}(?:\.\d{1,4})?)\b")

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_PHONE = re.compile(
    r"(?<!\d)(?:\+1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]?\d{3}[-.\s]?\d{4}(?!\d)"
)

#: Dates of birth, explicitly labelled. A bare date is not a DOB and redacting
#: every date destroys the clinical timeline the model needs to be useful.
_DOB = re.compile(
    r"\b(?:DOB|D\.O\.B\.?|Date\s+of\s+Birth|Born)\s*[:#]?\s*"
    r"(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2}"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4})",
    re.IGNORECASE,
)

#: Street address, plus the city / state / ZIP that follow it. Safe Harbor
#: requires removing every geographic subdivision smaller than a state, and a
#: city name next to a street is exactly that. Earlier versions stopped at the
#: street suffix and left "Pittsburgh" in the egress text. IGNORECASE is scoped
#: to the suffix words only: a case-insensitive `[A-Z][a-z]+` would match any
#: lowercase word and turn "3 tablets every morning" style text into addresses.
_ADDRESS = re.compile(
    r"\b\d{1,6}\s+(?:[A-Z][a-z]+\s+){1,3}"
    r"(?i:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Lane|Ln\.?|Drive|Dr\.?|Court|Ct\.?|Way)"
    r"(?:,?\s+(?i:Apt|Unit|Suite|Ste)\.?\s*[A-Z0-9-]+)?"
    r"(?:,\s*[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})?"   # city
    r"(?:,?\s+[A-Z]{2}\b)?"                          # state
    r"(?:,?\s+\d{5}(?:-\d{4})?)?"                   # ZIP
    r"(?![\w-])"
)

#: US ZIP. HIPAA Safe Harbor requires the last two digits of a 3-digit ZIP
#: prefix be dropped for sparse areas; we redact the whole thing instead.
_ZIP = re.compile(r"\b\d{5}(?:-\d{4})?\b")

#: Person names, by title or by explicit role label. A gazetteer-free approach:
#: we trust structure, not a name list, because name lists fail on exactly the
#: populations that most need protecting.
_PERSON_TITLED = re.compile(
    r"\b(?i:Dr|Doctor|Mr|Mrs|Ms|Miss|Prof|Nurse|RN|NP|PA)\.?\s+"
    r"([A-Z][a-z]+(?:[-'][A-Z][a-z]+)?(?:\s+[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?){0,2})\b"
)
# The label is case-insensitive; the NAME is deliberately not.
#
# A global re.IGNORECASE here is a real bug, not a style choice: it makes
# `[A-Z][a-z]+` match any lowercase word, so "Patient born 1962-03-14" yields a
# PERSON named "born". That is a false positive in the redactor, which becomes
# a BLOCK at guardrail rail R1, which rejects legitimate clinical text. The
# capitalization IS the signal that distinguishes a name from a English word,
# so the flag is scoped to the label with an inline group instead.
_PERSON_LABELLED = re.compile(
    r"\b(?i:Patient|Pt|Name|Guarantor|Emergency\s+Contact|Next\s+of\s+Kin|Spouse|Provider|Physician|Referred\s+by)"
    r"\s*[:#]?\s+([A-Z][a-z]+(?:[-'][A-Z][a-z]+)?(?:\s+[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?){0,2})\b"
)


#: Words that match the shape of a name but are not one.
#:
#: "Referred by Dr. Chen" makes `_PERSON_LABELLED` capture "Dr" (capital D,
#: lowercase r fits [A-Z][a-z]+) while `_PERSON_TITLED` correctly captures
#: "Chen". Redacting the honorific is not a leak, but it mangles the text the
#: external model reads and looks like a defect on a demo screen.
_NOT_A_NAME = frozenset(
    {
        "dr", "doctor", "mr", "mrs", "ms", "miss", "prof", "professor",
        "nurse", "rn", "np", "pa", "md", "do", "patient", "provider",
        "physician", "spouse", "unknown", "none", "self", "same",
    }
)


def _is_name(value: str) -> bool:
    """Reject captures that are only honorifics or placeholders."""
    parts = [p for p in re.split(r"[\s.'-]+", value) if p]
    return bool(parts) and not all(p.lower() in _NOT_A_NAME for p in parts)


def _luhn_ok(digits: str) -> bool:
    """Luhn check, used for NPI validation."""
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _npi_valid(npi: str) -> bool:
    """NPI check digit: Luhn over the number prefixed with the 80840 issuer."""
    return _luhn_ok("80840" + npi)


def _dea_valid(dea: str) -> bool:
    """DEA checksum: (d1+d3+d5) + 2*(d2+d4+d6) mod 10 == d7."""
    d = dea[2:]
    return (int(d[0]) + int(d[2]) + int(d[4]) + 2 * (int(d[1]) + int(d[3]) + int(d[5]))) % 10 == int(d[6])


#: (compiled, entity_type, capture_group, validator) -- group 0 means the whole match.
_PATTERN_SET: tuple[tuple[re.Pattern[str], str, int, object], ...] = (
    (_MRN, "MRN", 1, None),
    (_NPI, "NPI", 1, _npi_valid),
    (_DEA, "DEA_NUMBER", 1, _dea_valid),
    (_SSN, "US_SSN", 0, None),
    (_MEMBER_ID, "INSURANCE_ID", 1, None),
    (_DOB, "DATE_OF_BIRTH", 1, None),
    (_EMAIL, "EMAIL_ADDRESS", 0, None),
    (_PHONE, "PHONE_NUMBER", 0, None),
    (_ADDRESS, "STREET_ADDRESS", 0, None),
    (_PERSON_TITLED, "PERSON", 1, None),
    (_PERSON_LABELLED, "PERSON", 1, None),
    (_ICD10, "ICD10_CODE", 1, None),
    (_ZIP, "US_ZIP", 0, None),
)

#: Entity types that are re-identifying in combination but are not themselves
#: direct identifiers. The guardrail scores these differently (see guardrail).
QUASI_IDENTIFIERS = frozenset({"ICD10_CODE", "US_ZIP", "DATE_OF_BIRTH"})

#: Every entity type this engine can emit. Exposed so the guardrail and the
#: tests can assert coverage rather than hardcode a parallel list that drifts.
SUPPORTED_ENTITIES = frozenset(e for _, e, _, _ in _PATTERN_SET)


def detect(text: str) -> list[Span]:
    """Find every recognizable entity, longest-match-wins on overlap.

    Overlap resolution matters: `_PHONE` will happily match the last ten digits
    of an NPI line, and `_ZIP` matches inside a longer address. Sorting by
    length descending and greedily keeping non-overlapping spans means the more
    specific recognizer wins without needing a hand-tuned priority list.
    """
    found: list[Span] = []
    for pattern, entity_type, group, validator in _PATTERN_SET:
        for m in pattern.finditer(text):
            value = m.group(group)
            if not value:
                continue
            if validator is not None and not validator(value):
                continue
            if entity_type == "PERSON" and not _is_name(value):
                continue
            found.append(
                Span(
                    start=m.start(group),
                    end=m.end(group),
                    entity_type=entity_type,
                    text=value,
                    recognizer=pattern.pattern[:24],
                )
            )

    found.sort(key=lambda s: (-(s.end - s.start), s.start))
    kept: list[Span] = []
    for span in found:
        if not any(span.overlaps(k) for k in kept):
            kept.append(span)
    kept.sort(key=lambda s: s.start)
    return kept


def expand_occurrences(text: str, spans: list[Span]) -> list[Span]:
    """Redact EVERY occurrence of a value once any occurrence is identified.

    This closes a leak that structural recognizers cannot close on their own.
    `_PERSON_LABELLED` matches "Patient: Maria Delgado" and `_PERSON_TITLED`
    matches "Dr. Alan Weiss", but a later bare "Maria Delgado reports chest
    pain" has neither a title nor a label -- so the first mention is redacted
    and the second sails straight across the trust boundary.

    Clinical text does this constantly: the patient is introduced once with a
    label and referred to by bare name thereafter. Detecting only the
    introduction is worse than useless, because the output *looks* redacted.

    So: once a value is known to be an identifier anywhere in the document, it
    is an identifier everywhere in the document. We re-scan for the literal
    value on word boundaries and add the misses.

    Values shorter than four characters are skipped -- initials and short codes
    produce runaway substring matches that mangle unrelated text.
    """
    if not spans:
        return spans

    known: dict[str, str] = {}
    for s in spans:
        if len(s.text) >= 4:
            known.setdefault(s.text, s.entity_type)

    extra: list[Span] = []
    for value, entity_type in known.items():
        for m in re.finditer(rf"(?<!\w){re.escape(value)}(?!\w)", text):
            candidate = Span(m.start(), m.end(), entity_type, value, "occurrence-expansion")
            if not any(candidate.overlaps(s) for s in spans) and not any(
                candidate.overlaps(e) for e in extra
            ):
                extra.append(candidate)

    return sorted(spans + extra, key=lambda s: s.start)
