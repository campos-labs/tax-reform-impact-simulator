from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest

from tax_reform_impact_simulator import normalization
from tax_reform_impact_simulator.normalization import ingest_fiscal_batch, normalize_cnpj

DATA = Path(__file__).resolve().parents[1] / "examples" / "data"


@pytest.fixture
def inputs():
    efd = (DATA / "efd_contribuicoes_reference.txt").read_bytes()
    documents = {path.name: path.read_bytes() for path in (DATA / "nfse_nacional").glob("*.xml")}
    return efd, documents


def ingest(efd, documents, company="99999999000191", competence="2026-01"):
    return ingest_fiscal_batch(efd, documents, company_cnpj=company, competence=competence)


def test_reference_batch(inputs):
    result = ingest(*inputs)
    assert result.publishable, result.issues
    coverage = result.coverage
    assert (coverage.document_count, coverage.exact_links, coverage.alternate_links) == (5, 4, 1)
    assert coverage.unlinked_documents == coverage.unresolved_efd_documents == 0
    assert coverage.active_revenue == Decimal("150000.00")
    assert coverage.active_purchases == Decimal("60000.00")
    assert coverage.cancelled_revenue == Decimal("25000.00")
    assert coverage.observed_pis_payable == Decimal("1815.00")
    assert coverage.observed_cofins_payable == Decimal("8360.00")
    assert coverage.observed_iss_revenue == Decimal("4350.00")
    cancelled, = [operation for operation in result.operations if operation.status == "CANCELLED"]
    assert cancelled.number == "1003"
    assert cancelled.link_method == "CANCELLED_DOCUMENT_CONTEXT"
    assert cancelled.event_source_sha256 == result.events[0].source_sha256
    assert not any(issue.code == "EFD_MOVEMENT_OUTSIDE_SCOPE" for issue in result.issues)
    for source in result.sources:
        assert sha256(source.content).hexdigest() == source.sha256


def test_identity_is_independent_of_file_order_and_changes_with_input(inputs):
    efd, files = inputs
    original = ingest(efd, files)
    reordered = ingest(efd, dict(reversed(list(files.items()))))
    renamed = ingest(efd, {f"copy-{name}": value for name, value in files.items()})
    assert original.batch_id == reordered.batch_id == renamed.batch_id
    with_new_bytes = ingest(efd, {name: raw + b"\n" for name, raw in files.items()})
    assert with_new_bytes.batch_id != original.batch_id


def test_parser_version_changes_batch_identity(inputs, monkeypatch):
    original = ingest(*inputs)
    monkeypatch.setattr(normalization, "PARSER_VERSION", "99.0.0")
    updated = ingest(*inputs)
    assert updated.parser_version == "99.0.0" != original.parser_version
    assert updated.batch_id != original.batch_id
    assert updated.sources == original.sources
    assert updated.operations == original.operations


def test_duplicate_and_invalid_xml_block_publication(inputs):
    efd, files = inputs
    duplicate = files["SYNTH-NFSE-OUT-0001.xml"]
    result = ingest(efd, {**files, "copy.xml": duplicate, "invalid.xml": b"<invalid/>"})
    assert not result.publishable
    assert {"DUPLICATE_XML", "NFSE_INVALID"} <= {issue.code for issue in result.issues}
    assert len(result.sources) == 9


def test_event_without_note_blocks_publication(inputs):
    efd, documents = inputs
    del documents["SYNTH-NFSE-OUT-0003.xml"]
    result = ingest(efd, documents)
    assert not result.publishable
    assert any(issue.code == "ORPHAN_EVENT" for issue in result.issues)


@pytest.mark.parametrize("link_method", ["CHV_NFSE", "CANCELLED_DOCUMENT_CONTEXT"])
def test_cancelled_efd_without_event_blocks_and_excludes_active_revenue(inputs, link_method):
    efd, documents = inputs
    documents.pop("SYNTH-NFSE-CANCEL-0001.xml")
    if link_method == "CHV_NFSE":
        original = ingest(efd, documents)
        key = next(note.document.key for note in original.documents if note.document.number == "1003")
        efd = efd.replace(b"|02|SYN||1003||", f"|02|SYN||1003|{key}|".encode(), 1)
    result = ingest(efd, documents)
    operation = next(op for op in result.operations if op.number == "1003")
    assert (operation.status, operation.link_method) == ("UNRESOLVED", link_method)
    assert operation.event_source_sha256 is None
    assert result.coverage.active_revenue == Decimal("150000.00")
    assert result.coverage.cancelled_revenue == 0
    assert any(issue.code == "CANCELLATION_DIVERGENCE" and issue.blocking for issue in result.issues)
    assert not result.publishable


def test_cancelled_efd_without_participant_is_not_linked_by_number_alone(inputs):
    efd, documents = inputs
    documents.pop("SYNTH-NFSE-CANCEL-0001.xml")
    result = ingest(efd.replace(b"|CLI_A|02|", b"||02|", 1), documents)
    operation = next(op for op in result.operations if op.number == "1003")
    assert (operation.status, operation.efd_record_id) == ("UNRESOLVED", None)
    assert result.coverage.active_revenue == Decimal("150000.00")
    assert any(issue.code == "CANCELLATION_CONTEXT_UNVERIFIED" and issue.blocking for issue in result.issues)


def test_cancelled_efd_for_another_participant_is_not_linked(inputs):
    efd, documents = inputs
    documents.pop("SYNTH-NFSE-CANCEL-0001.xml")
    result = ingest(efd.replace(b"|CLI_A|02|", b"|CLI_B|02|", 1), documents)
    operation = next(op for op in result.operations if op.number == "1003")
    assert (operation.status, operation.efd_record_id) == ("ACTIVE", None)
    assert result.publishable
    assert result.coverage.unresolved_efd_documents == 1


def test_cancellation_event_with_regular_efd_blocks_publication(inputs):
    efd, documents = inputs
    original = ingest(efd, documents)
    key = next(note.document.key for note in original.documents if note.document.number == "1003")
    regular = next(line for line in efd.splitlines() if b"|CLI_A|00|" in line).split(b"|")
    regular[8:10] = [b"1003", key.encode()]
    cancelled = next(line for line in efd.splitlines() if b"|CLI_A|02|" in line)
    result = ingest(efd.replace(cancelled, b"|".join(regular), 1), documents)
    operation = next(op for op in result.operations if op.number == "1003")
    assert (operation.status, operation.link_method) == ("UNRESOLVED", "CHV_NFSE")
    assert operation.event_source_sha256 is not None
    assert any(issue.code == "CANCELLATION_DIVERGENCE" and issue.blocking for issue in result.issues)


def test_mixed_nfse_environments_block_publication(inputs):
    efd, documents = inputs
    name = "SYNTH-NFSE-OUT-0001.xml"
    documents[name] = documents[name].replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>", 1)
    result = ingest(efd, documents)
    assert {note.document.environment for note in result.documents} == {"1", "2"}
    assert any(issue.code == "MIXED_NFSE_ENVIRONMENTS" and issue.blocking for issue in result.issues)
    assert not result.publishable


@pytest.mark.parametrize("opening", [b"|C001|0|", b"|C001|1|"])
def test_efd_movement_outside_block_a_is_reported_and_preserved(inputs, opening):
    efd, documents = inputs
    movement = b"|C100|0|1|"
    efd = efd.replace(b"|C001|1|", opening + b"\n" + movement, 1).replace(b"|9999|96|", b"|9999|97|")
    result = ingest(efd, documents)
    issue, = (issue for issue in result.issues if issue.code == "EFD_MOVEMENT_OUTSIDE_SCOPE")
    assert result.publishable and not issue.blocking
    assert "Blocos C " in issue.detail
    assert result.efd.by_register("C100")[0].raw_line == movement.decode()
    assert result.coverage.active_revenue == Decimal("150000.00")


def test_multiple_a100_for_a_key_block_the_batch(inputs):
    efd, documents = inputs
    a100 = next(line for line in efd.splitlines() if line.startswith(b"|A100|"))
    efd = efd.replace(a100, a100 + b"\n" + a100, 1).replace(b"|9999|96|", b"|9999|97|")
    result = ingest(efd, documents)
    assert not result.publishable
    assert any(issue.code == "AMBIGUOUS_EFD_KEY" for issue in result.issues)


def test_unlinked_note_records_coverage_without_fabricating_a_match(inputs):
    efd, documents = inputs
    altered = efd.replace(b"26011234567890", b"26011234567880")
    result = ingest(altered, documents)
    assert result.publishable, result.issues
    assert result.coverage.unlinked_documents == result.coverage.unresolved_efd_documents == 1
    assert result.coverage.linked_active_document_value == Decimal("110000.00")
    assert {issue.code for issue in result.issues} >= {"NFSE_WITHOUT_EFD_LINK", "EFD_WITHOUT_NFSE_LINK"}


def test_batch_scope_mismatch_blocks_publication(inputs):
    result = ingest(*inputs, competence="2026-02")
    assert not result.publishable
    assert not result.operations
    assert {issue.code for issue in result.issues} >= {"EFD_CONTEXT_MISMATCH", "NFSE_CONTEXT_MISMATCH"}


def test_official_alphanumeric_cnpj_example():
    assert normalize_cnpj("12.abc.345/01DE-35") == "12ABC34501DE35"
    with pytest.raises(ValueError):
        normalize_cnpj("12.ABC.345/01DE-36")
