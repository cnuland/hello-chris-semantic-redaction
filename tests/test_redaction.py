"""PII detection and reversible pseudonymization."""
import pytest

from pseudonymizer import INLINE_MARKER, Pseudonymizer
from recognizers import detect, expand_occurrences

NOTE = (
    "Patient: Maria Delgado, DOB: 03/14/1962, MRN: A4471902. Seen by Dr. Alan Weiss "
    "(NPI: 1234567893) at 412 Oakmont Street, Pittsburgh 15213. Contact "
    "maria.delgado@example.com or (412) 555-0147. Member ID: UHC884213097. SSN 123-45-6789. "
    "Maria Delgado presents with exertional chest pain."
)
VALUES = ["Maria Delgado", "03/14/1962", "A4471902", "Alan Weiss", "1234567893", "412 Oakmont Street",
          "Pittsburgh", "15213", "maria.delgado@example.com", "(412) 555-0147", "UHC884213097", "123-45-6789"]


def redact(text, p=None):
    p = p or Pseudonymizer()
    out, m = p.redact(text, expand_occurrences(text, detect(text)))
    return p, out, m


def test_every_identifier_is_removed_from_the_egress_text():
    _, out, _ = redact(NOTE)
    for v in VALUES:
        assert v not in out, f"{v!r} survived redaction"


def test_repeat_mentions_are_redacted_too():
    # Regression: the second bare "Maria Delgado" used to leak.
    _, out, _ = redact(NOTE)
    assert out.count("<PERSON_1>") == 2


def test_placeholders_number_in_reading_order():
    _, out, _ = redact(NOTE)
    assert out.index("<PERSON_1>") < out.index("<PERSON_2>")


def test_city_next_to_a_street_is_removed():
    # Safe Harbor: geographic units smaller than a state must go.
    _, out, _ = redact("Lives at 9 Elm Ave, Apt 3B, Cherry Hill, NJ 08002 with family")
    assert "Cherry Hill" not in out and "08002" not in out


@pytest.mark.parametrize("text", [
    "Patient born in the spring reports fatigue.",          # 'born' is not a name
    "Referred by Dr. to cardiology.",                         # bare title, no name
    "Take 3 tablets every morning way before food.",          # not an address
    "What is a normal resting heart rate for a healthy adult?",
])
def test_no_false_positives_on_ordinary_clinical_text(text):
    assert detect(text) == []


def test_npi_and_dea_checksums_are_enforced():
    assert any(s.entity_type == "NPI" for s in detect("NPI: 1234567893"))
    assert not any(s.entity_type == "NPI" for s in detect("NPI: 1234567890"))  # bad Luhn


def test_restore_marks_every_value_and_appends_the_footer():
    p, out, m = redact(NOTE)
    answer = "Assessment for <PERSON_1> (<MRN_1>): likely stable angina."
    text, rep = p.restore(answer, m.mapping_id)
    assert f"Maria Delgado {INLINE_MARKER}" in text
    assert f"A4471902 {INLINE_MARKER}" in text
    assert "PRIVACY NOTE" in text
    # The original answer is preserved, not replaced.
    assert text.startswith("Assessment for Maria Delgado")
    assert "likely stable angina." in text
    assert rep["restored_count"] == 2


def test_identifiers_are_counted_once_in_the_report():
    p, out, m = redact(NOTE)
    _, rep = p.restore(out, m.mapping_id)
    person = next(r for r in rep["restored"] if r["placeholder"] == "<PERSON_1>")
    assert person["occurrences"] == 2
    assert len({r["placeholder"] for r in rep["restored"]}) == len(rep["restored"])


def test_invented_placeholders_are_never_substituted():
    p, _, m = redact(NOTE)
    text, rep = p.restore("Also see <PERSON_9>.", m.mapping_id)
    assert "<PERSON_9>" in text and rep["unknown_placeholders"] == ["<PERSON_9>"]


def test_mapping_is_forgotten_after_use():
    p, _, m = redact(NOTE)
    assert p.forget(m.mapping_id)
    with pytest.raises(KeyError):
        p.restore("<PERSON_1>", m.mapping_id)


def test_mappings_are_isolated_between_requests():
    p = Pseudonymizer()
    _, _, m1 = redact("Patient: Maria Delgado has a cough.", p)
    _, _, m2 = redact("Patient: John Park has a cough.", p)
    t1, _ = p.restore("<PERSON_1>", m1.mapping_id)
    t2, _ = p.restore("<PERSON_1>", m2.mapping_id)
    assert "Maria Delgado" in t1 and "John Park" in t2
