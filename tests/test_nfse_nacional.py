"""Regressões da entrada NFS-e Nacional no recorte homologado."""

from datetime import date
from decimal import Decimal
from hashlib import sha256
from importlib.resources import files
from pathlib import Path

import pytest

from tax_reform_impact_simulator.nfse_nacional import (
    MAX_XML_BYTES,
    NFSE_SCHEMA_REVISION,
    NfseDocument,
    NfseError,
    NfseEvent,
    nfse_schema_hash,
    parse_nfse,
)

FIXTURES = Path(__file__).resolve().parents[1] / "examples" / "data" / "nfse_nacional"


def _sample(name: str = "SYNTH-NFSE-OUT-0001.xml") -> bytes:
    return (FIXTURES / name).read_bytes()


def test_all_poc_xmls_pass_historical_schema() -> None:
    payloads = [parse_nfse(path.read_bytes()) for path in sorted(FIXTURES.glob("*.xml"))]
    documents = [item for item in payloads if isinstance(item, NfseDocument)]
    events = [item for item in payloads if isinstance(item, NfseEvent)]
    assert len(documents) == 5
    assert len(events) == 1
    assert events[0].code == "101101"
    assert events[0].key == next(item.key for item in documents if item.number == "1003")
    assert events[0].occurred_at.isoformat() == "2026-01-26T09:00:00-03:00"


def test_reads_declared_values_without_replacing_missing_values() -> None:
    document = parse_nfse(_sample())
    assert isinstance(document, NfseDocument)
    assert document.competence == date(2026, 1, 5)
    assert document.environment == "2"
    assert document.issued_at.isoformat() == "2026-01-05T10:30:00-03:00"
    assert document.emitter_cnpj == document.provider_cnpj == "99999999000191"
    assert document.taker_cnpj == "11111111000191"
    assert document.dps_series == "00001"
    assert document.service_value == Decimal("100000.00")
    assert document.iss_value == Decimal("2900.00")
    assert document.pis_value == Decimal("1650.00")
    assert document.cofins_value == Decimal("7600.00")
    assert document.observed["rtc_base"] == Decimal("87850.00")
    assert document.observed["withholding_total"] == Decimal("0.00")
    assert document.observed["irrf_withheld"] is None
    assert document.declared["infNFSe/DPS/infDPS/valores/trib/tribMun/tpRetISSQN"] == "1"
    assert document.rtc["infNFSe/DPS/infDPS/IBSCBS/cIndOp"] == "100501"

    absent = parse_nfse(_sample("SYNTH-NFSE-IN-0002.xml"))
    assert isinstance(absent, NfseDocument)
    assert absent.iss_value is None and absent.pis_value is None and absent.cofins_value is None
    assert absent.regimes["infNFSe/DPS/infDPS/prest/regTrib/regApTribSN"] == "1"


def test_schema_resource_matches_published_zip() -> None:
    package = files("tax_reform_impact_simulator").joinpath(
        "nfse_schemas", "esquemas-xsd-v1.01-20260209.zip"
    )
    assert sha256(package.read_bytes()).hexdigest() == nfse_schema_hash(NFSE_SCHEMA_REVISION)
    with pytest.raises(NfseError, match="Revisão"):
        parse_nfse(_sample(), revision="producao-restrita-20261124")


@pytest.mark.parametrize(
    ("search", "replacement", "message"),
    [
        (b'versao="1.01"', b'versao="1.00"', "Tipo ou versão"),
        (b"http://www.sped.fazenda.gov.br/nfse", b"urn:nao-nacional", "Namespace"),
        (b"<vServ>100000.00</vServ>", b"<vServ>valor</vServ>", "incompatível com o XSD"),
        (
            b"<CNPJ>99999999000191</CNPJ>",
            b"<CNPJ>12ABC34501DE35</CNPJ>",
            "incompatível com o XSD",
        ),
    ],
)
def test_refuses_bad_or_unhomologated_note(
    search: bytes, replacement: bytes, message: str
) -> None:
    altered = _sample().replace(search, replacement, 1)
    with pytest.raises(NfseError, match=message):
        parse_nfse(altered)


def test_rejects_doctype_unparseable_and_oversize_payloads() -> None:
    with pytest.raises(NfseError, match="DOCTYPE"):
        parse_nfse(b'<!DOCTYPE NFSe><NFSe/>')
    with pytest.raises(NfseError, match="malformado"):
        parse_nfse(b"<NFSe>")
    with pytest.raises(NfseError, match="10 MiB"):
        parse_nfse(b" " * (MAX_XML_BYTES + 1))


def test_cancel_event_key_matches_composed_identifiers() -> None:
    content = _sample("SYNTH-NFSE-CANCEL-0001.xml")
    old_key = b"35503082299999999000191000000000100326011234567898"
    content = content.replace(
        b"<chNFSe>" + old_key, b"<chNFSe>" + old_key[:-1] + b"9"
    )
    with pytest.raises(NfseError, match="Identificadores"):
        parse_nfse(content)
