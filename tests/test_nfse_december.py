"""Homologação da NT 009 no período de convivência dos leiautes."""

from dataclasses import replace
from pathlib import Path
from runpy import run_path

import pytest

from tax_reform_impact_simulator.nfse_nacional import (
    NFSE_102_REVISION,
    NFSE_SCHEMA_REVISION,
    NfseError,
    parse_nfse,
)
from tax_reform_impact_simulator.normalization import ingest_fiscal_batch
from tax_reform_impact_simulator.simulation_input import preview_inputs


generate = run_path(str(Path(__file__).parents[1] / "scripts" / "nfse_december.py"))["generate"]
COMPANY = "99999999000191"
NOTE = "SYNTH-NFSE-OUT-0001.xml"
EVENT = "SYNTH-NFSE-CANCEL-0001.xml"


def _ingest(efd, docs, company=COMPANY):
    return ingest_fiscal_batch(efd, docs, company_cnpj=company, competence="2026-12")


def test_transition_preserves_economics_and_identifies_sources():
    legacy = _ingest(*generate("1.01")[:2])
    current = _ingest(*generate()[:2])
    assert current.publishable and legacy.publishable
    assert current.schema_revision == NFSE_102_REVISION
    assert legacy.schema_revision == NFSE_SCHEMA_REVISION
    assert legacy.schema_sha256 != current.schema_sha256
    assert legacy.batch_id != current.batch_id
    assert legacy.parser_version == current.parser_version
    assert legacy.coverage == current.coverage
    assert current.coverage.exact_links == 4
    assert current.coverage.alternate_links == 1
    assert not current.issues
    assert all(doc.document.fields["NFSe/@versao"] == "1.02" for doc in current.documents)
    assert current.events[0].event.fields["evento/@versao"] == "1.02"
    _, old_operations = preview_inputs(legacy)
    _, new_operations = preview_inputs(current)
    assert len(new_operations) == len(old_operations) == 5
    for old, new in zip(old_operations, new_operations, strict=True):
        assert old.source_sha256 != new.source_sha256
        assert new == replace(old, nfse_key=new.nfse_key, source_sha256=new.source_sha256,
                              efd_record_id=new.efd_record_id, event_source_sha256=new.event_source_sha256)
    software, = [op for op in new_operations if op.service_value == 100000]
    assert (software.cst, software.cclasstrib, software.cindop) == ("000", "000001", "100501")
    assert software.rtc_base == 87850
    assert _ingest(*generate()[:2]).batch_id == current.batch_id


def test_alpha_cnpj_in_efd_key_document_and_event():
    efd, docs, _ = generate()
    alpha = "12ABC34501DE35"

    def convert(data):
        return data.replace(COMPANY.encode(), alpha.encode())

    lot = _ingest(convert(efd), {name: convert(data) for name, data in docs.items()}, alpha)
    assert lot.publishable and not lot.issues
    assert lot.coverage.exact_links == 4
    cancelled, = [op for op in lot.operations if op.status == "CANCELLED"]
    assert alpha in cancelled.nfse_key == lot.events[0].event.key


@pytest.mark.parametrize("layout", ["1.01", "1.02"])
def test_substitution_chain_blocks_entire_lot(layout):
    efd, docs, keys = generate(layout)
    other = next(key for key in keys.values() if key[23:36].endswith("1002"))
    subst = f"<subst><chSubstda>{other}</chSubstda><cMotivo>01</cMotivo></subst>"
    docs[NOTE] = docs[NOTE].replace(b"<prest>", subst.encode() + b"<prest>")
    lot = _ingest(efd, docs)
    assert not lot.publishable
    assert any("substituição" in issue.detail and issue.blocking for issue in lot.issues)


def test_mixed_layouts_and_duplicates_block_publication():
    efd, docs, _ = generate()
    mixed = _ingest(efd, {**docs, "outra.xml": generate("1.01")[1][NOTE]})
    assert not mixed.publishable
    assert "MIXED_NFSE_LAYOUTS" in {issue.code for issue in mixed.issues}
    duplicate = _ingest(efd, {**docs, "outra.xml": docs[NOTE] + b"\n"})
    assert not duplicate.publishable
    assert "DUPLICATE_NFSE_KEY" in {issue.code for issue in duplicate.issues}
    replica = _ingest(efd, {**docs, "outra.xml": docs[NOTE].replace(b"AB12", b"BN91", 1)})
    assert not replica.publishable
    assert "DUPLICATE_DPS" in {issue.code for issue in replica.issues}


@pytest.mark.parametrize(("field", "replacement", "expected"), [
    (b"2026-12-10", b"2026-12-02", "anterior"),
    (b"<serie>00001", b"<serie>90000", "XSD"),
    (b"<serie>00001", b"<serie>00002", "Chave"),
    (b"<nNFSe>1001", b"<nNFSe>1002", "Chave"),
    (b"<CNPJ>99999999000191", b"<CNPJ>12ABC34501DE35", "Chave"),
    (b'versao="1.02"', b'versao="1.03"', "versão"),
    (b"http://www.sped.fazenda.gov.br/nfse", b"urn:municipal", "Namespace"),
])
def test_layout_102_refuses_incompatible_documents(field, replacement, expected):
    data = generate()[1][NOTE]
    assert field in data
    with pytest.raises(NfseError, match=expected):
        parse_nfse(data.replace(field, replacement, 1))


def test_explicit_revision_and_cancellation_key():
    _, docs, _ = generate()
    with pytest.raises(NfseError, match="Revisão"):
        parse_nfse(docs[NOTE], revision=NFSE_SCHEMA_REVISION)
    with pytest.raises(NfseError, match="Identificadores"):
        parse_nfse(docs[EVENT].replace(b"AB12", b"AB13", 1))
