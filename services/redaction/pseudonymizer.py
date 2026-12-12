"""Reversible pseudonymization and annotated restoration.

Redaction is only half the pattern. The half that makes it usable is putting
the real values back when the response returns inside the trust boundary --
and being honest, in the returned text itself, about which spans made the
round trip as placeholders.

Design notes
------------
*Placeholders are stable per value, per request.* The same name appearing four
times becomes `<PERSON_1>` four times, so the external model can still reason
about coreference ("the patient", "she") without ever seeing the name. Two
different people become `<PERSON_1>` and `<PERSON_2>`.

*The map never leaves the cluster.* It is held in memory against an opaque
`mapping_id`, TTL-bounded, and the egress path carries only the sanitized text.
A map that outlives its request is a second copy of the PHI you just protected.

*Restoration annotates rather than silently swapping.* A reader of the final
answer cannot otherwise tell which facts the external model actually saw. Every
restored span is marked inline and summarized in a footer, so "this model knew
the patient's name" is never an assumption the reader has to make.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass, field

from recognizers import Span

#: Inline marker appended to each restored span.
INLINE_MARKER = "[redacted externally]"

#: Matches a placeholder like `<PERSON_1>` so restoration can find them even if
#: the model reformatted the surrounding text.
_PLACEHOLDER_RE = re.compile(r"<([A-Z][A-Z0-9_]*?)_(\d+)>")


@dataclass
class Mapping:
    """One request's placeholder table."""

    mapping_id: str
    created_at: float
    #: placeholder -> (original value, entity type)
    table: dict[str, tuple[str, str]] = field(default_factory=dict)

    def age(self) -> float:
        return time.monotonic() - self.created_at


class Pseudonymizer:
    """Builds placeholder tables and restores them, with a TTL sweep."""

    def __init__(self, ttl_seconds: int = 900) -> None:
        self._ttl = ttl_seconds
        self._store: dict[str, Mapping] = {}
        self._lock = threading.Lock()

    # -- redact ------------------------------------------------------------

    def redact(self, text: str, spans: list[Span]) -> tuple[str, Mapping]:
        """Replace each span with a stable placeholder.

        Substitution runs right-to-left so that replacing a span never shifts
        the offsets of spans not yet processed. Doing it left-to-right and
        "adjusting" the remaining offsets is the classic way this goes subtly
        wrong on the second entity of a line.
        """
        mapping = Mapping(mapping_id=uuid.uuid4().hex, created_at=time.monotonic())
        counters: dict[str, int] = {}
        value_to_placeholder: dict[tuple[str, str], str] = {}

        # Two passes, and the split is load-bearing.
        #
        # Pass 1 allocates placeholder NUMBERS in reading order, so the first
        # person in the document is <PERSON_1>. Pass 2 substitutes in reverse
        # order, so replacing a span never shifts the offsets of spans not yet
        # processed. Doing both in one reverse loop numbers the document
        # backwards, which is merely confusing in a log and actively misleading
        # in a footer a clinician reads.
        for span in sorted(spans, key=lambda s: s.start):
            key = (span.entity_type, span.text)
            if key not in value_to_placeholder:
                counters[span.entity_type] = counters.get(span.entity_type, 0) + 1
                placeholder = f"<{span.entity_type}_{counters[span.entity_type]}>"
                value_to_placeholder[key] = placeholder
                mapping.table[placeholder] = (span.text, span.entity_type)

        out = text
        for span in sorted(spans, key=lambda s: s.start, reverse=True):
            placeholder = value_to_placeholder[(span.entity_type, span.text)]
            out = out[: span.start] + placeholder + out[span.end :]

        with self._lock:
            self._sweep_locked()
            self._store[mapping.mapping_id] = mapping
        return out, mapping

    # -- restore -----------------------------------------------------------

    def restore(
        self,
        text: str,
        mapping_id: str,
        *,
        annotate: bool = True,
        footer: bool = True,
    ) -> tuple[str, dict]:
        """Put the real values back, marking each one that crossed the boundary.

        Returns the restored text and a report. The report is what the portal
        and the CLI render; it is deliberately richer than the text itself so a
        reviewer can audit the exchange without parsing prose.
        """
        mapping = self.get(mapping_id)
        if mapping is None:
            raise KeyError(f"no mapping {mapping_id!r}: expired or never created")

        restored: list[dict] = []
        seen: dict[str, dict] = {}
        unknown: list[str] = []

        def _sub(m: re.Match[str]) -> str:
            placeholder = m.group(0)
            entry = mapping.table.get(placeholder)
            if entry is None:
                # The model invented a placeholder we never issued. That is a
                # reconstruction attempt or a hallucination; either way we must
                # not substitute anything, and the guardrail wants to know.
                unknown.append(placeholder)
                return placeholder
            value, entity_type = entry
            # One entry per IDENTIFIER, not per mention: "Maria Delgado" named
            # twice is one identifier restored twice, and the footer a
            # clinician reads should count it once.
            hit = seen.get(placeholder)
            if hit is None:
                hit = seen[placeholder] = {
                    "placeholder": placeholder, "value": value,
                    "entity_type": entity_type, "occurrences": 0,
                }
                restored.append(hit)
            hit["occurrences"] += 1
            return f"{value} {INLINE_MARKER}" if annotate else value

        out = _PLACEHOLDER_RE.sub(_sub, text)

        # Placeholders we issued that the model never echoed back. Not an
        # error -- the model simply did not need to mention them -- but it is
        # the difference between "the model saw 6 identifiers" and "the answer
        # depends on 2 of them", which is worth showing.
        echoed = {r["placeholder"] for r in restored}
        unused = [p for p in mapping.table if p not in echoed]

        if footer and restored:
            out = out.rstrip() + "\n\n" + self.render_footer(restored, unused)

        return out, {
            "mapping_id": mapping_id,
            "restored": restored,
            "restored_count": len(restored),
            "occurrences_restored": sum(r["occurrences"] for r in restored),
            "unused_placeholders": unused,
            "unknown_placeholders": unknown,
        }

    @staticmethod
    def render_footer(restored: list[dict], unused: list[str]) -> str:
        """The provenance footer appended to a restored response."""
        n = len(restored)
        mentions = sum(r.get("occurrences", 1) for r in restored)
        extra = f" ({mentions} mentions)" if mentions != n else ""
        lines = [
            "─" * 68,
            f"PRIVACY NOTE — {n} identifier{'s' if n != 1 else ''}{extra} in this answer "
            f"{'were' if n != 1 else 'was'} redacted before the prompt left the",
            "cluster and restored on return. The external model never saw the values below;",
            f"it saw only the placeholder. Restored spans are marked {INLINE_MARKER} inline.",
            "",
        ]
        width = max((len(r["placeholder"]) for r in restored), default=0)
        for r in restored:
            times = f", ×{r['occurrences']}" if r.get("occurrences", 1) > 1 else ""
            lines.append(f"  {r['placeholder']:<{width}}  →  {r['value']}   ({r['entity_type']}{times})")
        if unused:
            lines.append("")
            lines.append(
                f"  {len(unused)} further identifier(s) were redacted but not referenced "
                "in the answer:"
            )
            lines.append("  " + ", ".join(unused))
        lines.append("─" * 68)
        return "\n".join(lines)

    # -- store -------------------------------------------------------------

    def get(self, mapping_id: str) -> Mapping | None:
        with self._lock:
            self._sweep_locked()
            return self._store.get(mapping_id)

    def forget(self, mapping_id: str) -> bool:
        """Drop a map explicitly. The orchestrator calls this once the response
        has been restored, so PHI lifetime is the request, not the TTL."""
        with self._lock:
            return self._store.pop(mapping_id, None) is not None

    def active(self) -> int:
        with self._lock:
            self._sweep_locked()
            return len(self._store)

    def _sweep_locked(self) -> None:
        dead = [k for k, v in self._store.items() if v.age() > self._ttl]
        for k in dead:
            del self._store[k]
