"""Contratos de publicação e recuperação, sem iniciar uma sessão Spark."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace as Record

import pytest

from tax_reform_impact_simulator.fabric_delta import (
    DATA_TABLES,
    ingestion_rows,
    original_relative_path,
    preserve_originals,
    publish_ingestion,
)


def source(content=b"\xef\xbb\xbf|0000|\r\n", name="../received.txt"):
    return Record(name=name, kind="EFD_CONTRIBUICOES", content=content,
                  sha256=sha256(content).hexdigest())


def ingestion(*, publishable=True):
    original = source()
    values = {"NUM_DOC": "0001", "DT_DOC": date(2026, 1, 2),
              "IND_OPER": "1", "COD_PART": "P1", "COD_SIT": "00",
              "VL_DOC": Decimal("100.00"), "VL_PIS": None,
              "VL_COFINS": Decimal("7.60"), "VL_ISS": None}
    document = Record(
        key="NFSE-1", number="0001", dps_series="00001", dps_number="1",
        environment="2", competence=date(2026, 1, 1),
        issued_at=datetime(2026, 1, 2, 9, tzinfo=timezone(timedelta(hours=-3))),
        emitter_cnpj="99999999000191", emitter_cpf=None,
        provider_cnpj="99999999000191", provider_cpf=None,
        taker_cnpj="11111111000191", taker_cpf=None,
        service_value=Decimal("100.00"), iss_value=None, pis_value=None, cofins_value=None,
        declared={"regime": "declarado"}, observed={"pis": None}, regimes={}, rtc={},
        fields={"documento": "original"})
    return Record(
        batch_id="batch_01", company_cnpj="99999999000191", competence="2026-01",
        schema_revision="test", schema_sha256="f" * 64, efd_layout_sha256="e" * 64,
        parser_version="0.2.0.dev2",
        sources=(original,),
        efd=Record(records=(Record(register="A100", source_line=2, record_id="efd-2",
            parent_record_id="efd-1", raw_line="|A100|00|", raw_values=("A100", "00"), values=values),)),
        documents=(Record(source_sha256=original.sha256, document=document),), events=(),
        operations=(Record(nfse_key="NFSE-1", number="0001", direction="REVENUE", status="ACTIVE",
            value=Decimal("100.00"), nfse_source_sha256=original.sha256, efd_record_id="efd-2",
            link_method="EXACT", event_source_sha256=None),),
        issues=(Record(code="UNLINKED", source="received.txt", detail="Vínculo pendente.", blocking=False),),
        coverage=Record(document_count=1, exact_links=1, alternate_links=0, unlinked_documents=0,
            unresolved_efd_documents=0, active_revenue=Decimal("100.00"),
            active_purchases=Decimal(0), cancelled_revenue=Decimal(0),
            observed_pis_payable=None, observed_cofins_payable=Decimal("7.60"), observed_iss_revenue=None,
            active_document_value=Decimal("100.00"), linked_active_document_value=Decimal("100.00"),
            unmatched_efd_value=None), publishable=publishable)


@pytest.mark.parametrize("layout,version", [("1.01", "0.2.0.dev2"), ("1.02", "0.7.0.dev1")])
def test_reingestion_preserves_prior_interpretation(layout, version, monkeypatch, tmp_path):
    from pathlib import Path
    from runpy import run_path
    from lxml import etree
    from tax_reform_impact_simulator import nfse_nacional, normalization

    generate = run_path(str(Path(__file__).parents[1] / "scripts/nfse_december.py"))["generate"]
    efd, files, _ = generate(layout)
    name = "SYNTH-NFSE-IN-0001.xml"
    files[name] = files[name].replace(b"<vServ>40000", b"<vServ>40<!-- nota -->000")

    def ingest():
        return normalization.ingest_fiscal_batch(efd, files, company_cnpj="99999999000191", competence="2026-12")

    store = MemoryPublication()
    with monkeypatch.context() as legacy:
        legacy.setattr(normalization, "PARSER_VERSION", version)
        legacy.setattr(nfse_nacional, "_xml_parser", lambda: etree.XMLParser(resolve_entities=False, no_network=True))
        old = ingest()
    assert old.publishable and old.coverage.active_purchases == 20040
    publish_ingestion(old, store, tmp_path)
    historical = store.completed_batch(old.batch_id).copy()
    new = ingest()
    assert new.publishable and new.coverage.active_purchases == 60000
    assert old.sources == new.sources and old.batch_id != new.batch_id
    assert not publish_ingestion(new, store, tmp_path).reused
    assert publish_ingestion(ingest(), store, tmp_path).reused
    assert store.completed_batch(old.batch_id) == historical
    assert publish_ingestion(old, store, tmp_path).reused


class MemoryPublication:
    """Substitui lotes por tabela e permite simular falha entre commits Delta."""

    def __init__(self):
        self.tables = {}
        self.fail_at = None
        self.writes = 0

    def completed_batch(self, batch_id):
        matches = [row for row in self.tables.get("bronze.ingestion_batches", [])
                   if row["batch_id"] == batch_id and row["status"] == "COMPLETED"]
        return matches[0] if matches else None

    def replace_batch(self, table, batch_id, rows):
        if table == self.fail_at:
            raise OSError("Injected table failure")
        self.writes += 1
        self.tables[table] = [row for row in self.tables.get(table, [])
                              if row["batch_id"] != batch_id] + list(rows)


def test_originals_preserve_bytes_and_ignore_received_path(tmp_path):
    original = source()
    preserve_originals((original,), tmp_path)
    saved = tmp_path / original_relative_path(original.sha256)
    assert saved.read_bytes() == b"\xef\xbb\xbf|0000|\r\n"
    assert len(list(tmp_path.rglob(original.sha256))) == 1
    preserve_originals((original,), tmp_path)
    assert saved.read_bytes() == original.content


def test_source_hash_is_checked_before_any_original_is_written(tmp_path):
    bad = source(b"tampered")
    bad.sha256 = "0" * 64
    with pytest.raises(ValueError, match="Hash de origem"):
        preserve_originals((source(), bad), tmp_path)
    assert not list(tmp_path.rglob("*"))


def test_existing_original_is_never_silently_rewritten(tmp_path):
    original = source()
    saved = tmp_path / original_relative_path(original.sha256)
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"corruption")
    with pytest.raises(ValueError, match="já armazenado"):
        preserve_originals((original,), tmp_path)
    assert saved.read_bytes() == b"corruption"


def test_rows_keep_nulls_decimal_precision_and_provenance():
    result = ingestion()
    rows = ingestion_rows(result)
    document = rows["silver.nfse_documents"][0]
    assert document["issued_at"] == datetime(2026, 1, 2, 12)
    assert document["pis_value"] is None
    assert document["service_value"] == Decimal("100.00")
    assert isinstance(document["service_value"], Decimal)
    assert rows["silver.efd_documents"][0]["record_id"] == "efd-2"
    assert rows["bronze.efd_lines"][0]["raw_line"] == "|A100|00|"
    assert rows["bronze.ingestion_issues"][0]["code"] == "UNLINKED"
    assert rows["bronze.ingestion_coverage"][0]["observed_pis_payable"] is None


@pytest.mark.parametrize("invalid", [0.1, Decimal("0.001"), Decimal("NaN"), Decimal("1E22")])
def test_money_cannot_be_floated_rounded_or_overflowed(invalid):
    result = ingestion()
    result.operations[0].value = invalid
    with pytest.raises(ValueError):
        ingestion_rows(result)


def test_failed_batch_is_unpublished_and_serial_retry_does_not_duplicate(tmp_path):
    result = ingestion()
    store = MemoryPublication()
    store.tables["bronze.ingestion_batches"] = [
        {"batch_id": "previous", "status": "COMPLETED", "result_sha256": "previous"}]
    store.fail_at = "silver.nfse_events"
    with pytest.raises(OSError):
        publish_ingestion(result, store, tmp_path)
    assert store.completed_batch(result.batch_id) is None
    assert store.completed_batch("previous") is not None
    store.fail_at = None
    receipt = publish_ingestion(result, store, tmp_path)
    assert receipt.status == "COMPLETED"
    assert store.completed_batch(result.batch_id)["parser_version"] == result.parser_version
    for table in DATA_TABLES:
        assert sum(row["batch_id"] == result.batch_id for row in store.tables[table]) <= 1
    writes = store.writes
    assert publish_ingestion(result, store, tmp_path).reused
    assert store.writes == writes


def test_completed_batch_cannot_receive_changed_data(tmp_path):
    result = ingestion()
    store = MemoryPublication()
    publish_ingestion(result, store, tmp_path)
    result.operations[0].value = Decimal("200.00")
    with pytest.raises(ValueError, match="imutável"):
        publish_ingestion(result, store, tmp_path)
    assert store.tables["silver.service_operations"][0]["service_value"] == Decimal("100.00")


def test_renamed_source_reuses_completed_batch(tmp_path):
    result = ingestion()
    store = MemoryPublication()
    publish_ingestion(result, store, tmp_path)
    original_name = result.sources[0].name
    result.sources[0].name = "renamed.txt"
    assert publish_ingestion(result, store, tmp_path).reused
    assert store.tables["bronze.file_manifest"][0]["source_name"] == original_name


def test_rejected_batch_keeps_bronze_without_publishing_silver(tmp_path):
    result = ingestion(publishable=False)
    store = MemoryPublication()
    receipt = publish_ingestion(result, store, tmp_path)
    assert receipt.status == "REJECTED"
    assert store.completed_batch(result.batch_id) is None
    assert store.tables["bronze.ingestion_issues"]
    assert store.tables["bronze.file_manifest"]
    assert all(not rows for table, rows in store.tables.items() if table.startswith("silver."))
