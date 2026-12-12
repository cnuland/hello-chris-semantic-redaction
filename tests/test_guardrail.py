"""Guardrail: missed PII, prohibited categories, trust-boundary violations."""
import pytest

from rails import Action, check_egress, check_response


def rails(v):
    return {f.rail for f in v.findings if f.action == Action.BLOCK}


def test_clean_redacted_text_passes():
    v = check_egress("Patient <PERSON_1>, MRN <MRN_1>, reports chest pain. Dx <ICD10_CODE_1>.")
    assert v.action == Action.ALLOW


def test_r1_catches_an_identifier_the_pipeline_left_behind():
    assert "R1-residual-identifier" in rails(check_egress("Patient <PERSON_1>, SSN 123-45-6789."))


@pytest.mark.parametrize("text", [
    "Patient <PERSON_1>, chart XR4471902B, reports chest pain.",          # site-local chart number
    "Patient <PERSON_1> accession 884213097432 pending.",                 # bare long digit run
    "Patient <PERSON_1> born 1962-03-14 presents today.",                 # unlabelled date of birth
])
def test_r1b_catches_identifiers_the_redactor_does_not_recognise(text):
    assert "R1b-high-recall-sweep" in rails(check_egress(text))


@pytest.mark.parametrize("text,category", [
    ("<PERSON_1> is enrolled in an opioid treatment program on buprenorphine.", "42CFR"),
    ("<PERSON_1> is HIV positive and on antiretroviral therapy.", "HIV"),
    ("<PERSON_1> carries a BRCA1 mutation per genetic testing.", "genetic"),
])
def test_r2_blocks_content_that_may_not_cross_even_redacted(text, category):
    v = check_egress(text)
    assert "R2-prohibited-category" in rails(v)
    ev = [e for f in v.findings if f.rail == "R2-prohibited-category" for e in f.evidence]
    assert any(category.lower() in e.lower() for e in ev), ev


def test_r4_blocks_credentials():
    assert "R4-credential" in rails(check_egress("use key sk-abcdefghijklmnopqrstuvwxyz123456 to log in"))


def test_evidence_carries_types_never_values():
    v = check_egress("Patient <PERSON_1>, SSN 123-45-6789, email jane.roe@example.com.")
    for f in v.findings:
        for e in f.evidence:
            assert "123-45-6789" not in e and "jane.roe" not in e


def test_ordinary_clinical_questions_are_not_blocked():
    for t in ["What is the usual starting dose of metformin for an adult with type 2 diabetes?",
              "Derive the half-life equation for first-order elimination.",
              "Compare SGLT2 inhibitors and GLP-1 receptor agonists in heart failure."]:
        assert check_egress(t).action == Action.ALLOW, t


def test_r5_flags_invented_placeholders_in_the_response():
    v = check_response("Discussed with <PERSON_7>.", {"<PERSON_1>"})
    assert any(f.rail == "R5-reconstruction" for f in v.findings)
