"""Routing: the sensitivity x cost matrix and its invariants."""
import pytest

from matrix import COST_TIERS, SENSITIVITY_LEVELS, decide, render_matrix


@pytest.mark.parametrize("s,c,dest", [
    ("PUBLIC", "SIMPLE", "local-small"),
    ("PUBLIC", "REASONING", "external-direct"),
    ("REGULATED", "REASONING", "external-redacted"),
    ("CONFIDENTIAL", "COMPLEX", "external-redacted"),
    ("REGULATED", "MEDIUM", "local-large"),
    ("NEVER_EGRESS", "REASONING", "local-large"),
])
def test_all_three_paths_are_reachable(s, c, dest):
    assert decide(s, c).destination == dest


def test_only_public_is_ever_sent_unredacted():
    for cell in render_matrix():
        if cell["destination"] == "external-direct":
            assert cell["sensitivity"] == "PUBLIC"


def test_never_egress_never_crosses():
    for c in COST_TIERS:
        assert not decide("NEVER_EGRESS", c).crosses_boundary


def test_cost_never_reopens_a_door_sensitivity_closed():
    # Raising cost must never move a request to a LESS restrictive zone.
    order = ["local-small", "local-large", "external-redacted", "external-direct"]
    for s in SENSITIVITY_LEVELS:
        ceiling = max(order.index(decide(s, c).destination) for c in COST_TIERS)
        assert ceiling <= order.index({"PUBLIC": "external-direct", "NEVER_EGRESS": "local-large"}.get(s, "external-redacted"))


def test_unknown_labels_fail_closed():
    assert not decide("WHO_KNOWS", "REASONING").crosses_boundary
    assert not decide("", "").crosses_boundary


@pytest.mark.parametrize("cap", ["local", "redact-egress"])
def test_gateway_zone_is_a_cap_that_only_tightens(cap):
    d = decide("PUBLIC", "REASONING", zone_cap=cap)
    assert d.destination == ("local-large" if cap == "local" else "external-redacted")


def test_a_cap_cannot_loosen():
    assert decide("NEVER_EGRESS", "REASONING", zone_cap="direct-egress").destination == "local-large"


def test_unrecognised_cap_fails_closed():
    assert not decide("PUBLIC", "REASONING", zone_cap="bogus").crosses_boundary


def test_every_decision_explains_itself():
    for cell in render_matrix():
        assert cell["rationale"] and cell["sensitivity"] not in ("", None)
