"""The two-dimensional routing matrix.

Two questions, asked separately, because they have different answers and
different owners:

    SENSITIVITY  -- what is this request ALLOWED to do?
    COST         -- what is it WORTH doing?

Sensitivity is a compliance question. It is decided at the gateway, by Praxis,
using the llm-d-sc sensitivity classifier, and it selects a trust ZONE. A zone
is a hard boundary: NEVER_EGRESS content is not permitted to leave the cluster
no matter how hard the question is, and REGULATED content may leave only after
it has been de-identified.

Why REGULATED may egress at all: under HIPAA, information de-identified to the
Safe Harbor standard is no longer PHI. De-identification is precisely the
mechanism that makes clinical text shareable, so a policy that kept every
REGULATED request local would make redaction pointless. What redaction cannot
fix is a restriction on the CONTENT rather than the identifiers (42 CFR Part 2
substance-use records, psychotherapy notes, genetic information). Those are
NEVER_EGRESS, and the guardrail's R2 rail enforces that independently of the
classifier -- because, as the demo shows, a classifier trained on general text
rarely separates "regulated" from "never egress" reliably.

Cost is an economics question. It is decided here, inside the zone sensitivity
already permitted, using the llm-d-sc complexity classifier. Crossing a trust
boundary has a real price -- latency, money, and the standing risk of handing
text to a third party -- so a SIMPLE question is not worth paying it for even
when it is fully allowed to.

That ordering is the whole design. Sensitivity can only ever REMOVE options;
cost chooses among what is left. A matrix that let a cost signal re-open a
door sensitivity closed would be a compliance defect, and `decide()` makes
that structurally impossible rather than merely discouraged.
"""

from __future__ import annotations

from dataclasses import dataclass

#: llm-d-sc sensitivity taxonomy, least to most restricted.
SENSITIVITY_LEVELS = ("PUBLIC", "INTERNAL", "CONFIDENTIAL", "REGULATED", "NEVER_EGRESS")

#: llm-d-sc complexity taxonomy, cheapest to most expensive to serve well.
COST_TIERS = ("SIMPLE", "MEDIUM", "COMPLEX", "REASONING")

#: The three trust zones Praxis selects between. These are Praxis cluster
#: names; each maps to a distinct Service and a distinct port on this service,
#: so the gateway's decision physically routes the request.
ZONE_LOCAL = "local"
ZONE_REDACT_EGRESS = "redact-egress"
ZONE_DIRECT_EGRESS = "direct-egress"

#: Sensitivity -> the most permissive zone that level may use.
ZONE_BY_SENSITIVITY: dict[str, str] = {
    "PUBLIC": ZONE_DIRECT_EGRESS,
    # INTERNAL is redacted, not sent direct. The classifier's PUBLIC/INTERNAL
    # margin is routinely a few hundredths, and redacting text that turns out
    # to carry no identifiers costs nothing, while the reverse is a disclosure.
    "INTERNAL": ZONE_REDACT_EGRESS,
    "CONFIDENTIAL": ZONE_REDACT_EGRESS,
    "REGULATED": ZONE_REDACT_EGRESS,
    "NEVER_EGRESS": ZONE_LOCAL,
}

#: Destinations. `local-small` and `local-large` never leave the cluster.
DEST_LOCAL_SMALL = "local-small"
DEST_LOCAL_LARGE = "local-large"
DEST_EXTERNAL_REDACTED = "external-redacted"
DEST_EXTERNAL_DIRECT = "external-direct"

#: Cost tiers cheap enough that egress is not worth its price, even when the
#: sensitivity level would permit it. This is the knob an operator actually
#: tunes: widen it to spend less, narrow it to send more to the frontier model.
NOT_WORTH_EGRESS = frozenset({"SIMPLE", "MEDIUM"})


@dataclass(frozen=True)
class Decision:
    sensitivity: str
    cost: str
    zone: str
    destination: str
    crosses_boundary: bool
    redacted: bool
    rationale: str


#: Zones from most to least restrictive. Used to apply a cap.
ZONE_ORDER = (ZONE_LOCAL, ZONE_REDACT_EGRESS, ZONE_DIRECT_EGRESS)


def tighter(a: str, b: str | None) -> str:
    """The more restrictive of two zones. `None` imposes no cap."""
    if b is None:
        return a
    if b not in ZONE_ORDER:
        return ZONE_LOCAL  # an unrecognised cap fails closed
    return min(a, b, key=ZONE_ORDER.index)


def decide(sensitivity: str, cost: str, zone_cap: str | None = None) -> Decision:
    """Resolve one cell of the matrix.

    Unknown labels fail CLOSED -- to local, the most restrictive zone. A
    classifier that returns something we do not recognise is a classifier we
    cannot reason about, and the safe reading of "I do not know how sensitive
    this is" is "assume the worst".
    """
    sensitivity = (sensitivity or "").upper()
    cost = (cost or "").upper()

    zone = ZONE_BY_SENSITIVITY.get(sensitivity)
    if zone is None:
        return Decision(
            sensitivity=sensitivity or "UNKNOWN",
            cost=cost or "UNKNOWN",
            zone=ZONE_LOCAL,
            destination=DEST_LOCAL_LARGE,
            crosses_boundary=False,
            redacted=False,
            rationale=f"unrecognised sensitivity {sensitivity!r}; failing closed to local",
        )

    if cost not in COST_TIERS:
        cost = "REASONING"  # unknown difficulty -> assume it needs the better model

    # A cap can only TIGHTEN the zone. This is how the gateway's decision is
    # enforced here: a request that arrived on the local-zone port stays local
    # even if this service, classifying for itself, would have allowed more.
    capped = tighter(zone, zone_cap)
    cap_note = f" (capped from {zone} to {capped} by the gateway)" if capped != zone else ""
    zone = capped

    # Zone LOCAL: nothing crosses. Cost only picks which local model.
    if zone == ZONE_LOCAL:
        dest = DEST_LOCAL_SMALL if cost == "SIMPLE" else DEST_LOCAL_LARGE
        return Decision(
            sensitivity, cost, zone, dest,
            crosses_boundary=False,
            redacted=False,
            rationale=f"{sensitivity} may not leave the cluster{cap_note}; {cost} served by {dest}",
        )

    # Zones that PERMIT egress still have to justify it on cost.
    if cost in NOT_WORTH_EGRESS:
        dest = DEST_LOCAL_SMALL if cost == "SIMPLE" else DEST_LOCAL_LARGE
        return Decision(
            sensitivity, cost, zone, dest,
            crosses_boundary=False,
            redacted=False,
            rationale=(
                f"{sensitivity} permits egress but {cost} does not justify its cost; "
                f"kept local on {dest}"
            ),
        )

    if zone == ZONE_DIRECT_EGRESS:
        return Decision(
            sensitivity, cost, zone, DEST_EXTERNAL_DIRECT,
            crosses_boundary=True,
            redacted=False,
            rationale=f"{sensitivity} carries no identifiers; {cost} sent to the external model as-is{cap_note}",
        )

    return Decision(
        sensitivity, cost, zone, DEST_EXTERNAL_REDACTED,
        crosses_boundary=True,
        redacted=True,
        rationale=f"{sensitivity} permits egress only pseudonymized; {cost} sent redacted{cap_note}",
    )


def render_matrix() -> list[dict]:
    """The full 20-cell matrix, for the portal and for the tests.

    Generated from `decide()` rather than written out as a table, so the
    documented matrix cannot drift from the enforced one.
    """
    return [
        {
            "sensitivity": s,
            "cost": c,
            **{
                k: v
                for k, v in vars(decide(s, c)).items()
                if k not in ("sensitivity", "cost")
            },
        }
        for s in SENSITIVITY_LEVELS
        for c in COST_TIERS
    ]
