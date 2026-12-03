"""Persistência serial Bronze/Silver, com publicação explícita por lote."""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any, Mapping, Protocol, Sequence

if TYPE_CHECKING:
    from .normalization import IngestionResult


# Não inferir tipos de colunas totalmente nulas nem converter dinheiro para float.
CONTEXT = "batch_id STRING, company_cnpj STRING, competence STRING"
TABLE_SCHEMAS = {
    "bronze.file_manifest": CONTEXT + ", source_name STRING, source_kind STRING, "
    "source_sha256 STRING, original_path STRING, byte_count BIGINT, efd_layout_sha256 STRING",
    "bronze.efd_lines": CONTEXT + ", source_sha256 STRING, record_id STRING, "
    "parent_record_id STRING, source_line BIGINT, register STRING, raw_line STRING, "
    "raw_values_json STRING",
    "bronze.ingestion_issues": CONTEXT + ", code STRING, source STRING, "
    "detail STRING, blocking BOOLEAN",
    "bronze.ingestion_coverage": CONTEXT + ", document_count BIGINT, exact_links BIGINT, "
    "alternate_links BIGINT, unlinked_documents BIGINT, unresolved_efd_documents BIGINT, "
    "active_revenue DECIMAL(24,2), active_purchases DECIMAL(24,2), cancelled_revenue DECIMAL(24,2), "
    "observed_pis_payable DECIMAL(24,2), observed_cofins_payable DECIMAL(24,2), "
    "observed_iss_revenue DECIMAL(24,2), active_document_value DECIMAL(24,2), "
    "linked_active_document_value DECIMAL(24,2), unmatched_efd_value DECIMAL(24,2)",
    "silver.efd_documents": CONTEXT + ", source_sha256 STRING, record_id STRING, "
    "source_line BIGINT, parent_record_id STRING, document_number STRING, "
    "document_date DATE, operation_indicator STRING, participant_code STRING, "
    "status_code STRING, document_value DECIMAL(24,2), pis_value DECIMAL(24,2), "
    "cofins_value DECIMAL(24,2), iss_value DECIMAL(24,2), fields_json STRING",
    "silver.efd_items": CONTEXT + ", source_sha256 STRING, record_id STRING, "
    "source_line BIGINT, parent_record_id STRING, item_number STRING, item_code STRING, "
    "item_value DECIMAL(24,2), pis_base DECIMAL(24,2), pis_rate DECIMAL(24,6), "
    "pis_value DECIMAL(24,2), cofins_base DECIMAL(24,2), cofins_rate DECIMAL(24,6), "
    "cofins_value DECIMAL(24,2), fields_json STRING",
    "silver.nfse_documents": CONTEXT + ", source_sha256 STRING, nfse_key STRING, "
    "document_number STRING, dps_series STRING, dps_number STRING, environment STRING, "
    "document_competence DATE, issued_at TIMESTAMP, "
    "emitter_cnpj STRING, emitter_cpf STRING, provider_cnpj STRING, provider_cpf STRING, "
    "taker_cnpj STRING, taker_cpf STRING, "
    "service_value DECIMAL(24,2), iss_value DECIMAL(24,2), pis_value DECIMAL(24,2), "
    "cofins_value DECIMAL(24,2), declared_json STRING, observed_json STRING, "
    "regimes_json STRING, rtc_json STRING, fields_json STRING",
    "silver.nfse_events": CONTEXT + ", source_sha256 STRING, nfse_key STRING, "
    "event_id STRING, event_code STRING, environment STRING, occurred_at TIMESTAMP, fields_json STRING",
    "silver.service_operations": CONTEXT + ", nfse_key STRING, document_number STRING, "
    "direction STRING, status STRING, service_value DECIMAL(24,2), "
    "nfse_source_sha256 STRING, efd_record_id STRING, link_method STRING, "
    "event_source_sha256 STRING",
    "bronze.ingestion_batches": CONTEXT + ", schema_revision STRING, schema_sha256 STRING, "
    "efd_layout_sha256 STRING, result_sha256 STRING, status STRING, published_at TIMESTAMP, "
    "parser_version STRING",
}
DATA_TABLES = tuple(name for name in TABLE_SCHEMAS if name != "bronze.ingestion_batches")


class PublicationStore(Protocol):
    """Adaptador de tabelas; usar um único escritor por implantação."""

    def completed_batch(self, batch_id: str) -> Mapping[str, Any] | None: ...

    def replace_batch(self, table: str, batch_id: str, rows: Sequence[dict]) -> None: ...


@dataclass(frozen=True)
class PublicationReceipt:
    batch_id: str
    status: str
    reused: bool
    result_sha256: str


def _json(value: Any) -> str:
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)

    def encode(item: Any) -> str:
        if isinstance(item, Decimal):
            return str(item)
        if isinstance(item, (date, datetime)):
            return item.isoformat()
        raise TypeError(f"Tipo não serializável: {type(item).__name__}")

    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=encode)


def _money(value: Any, scale: int = 2) -> Decimal | None:
    if value is None:
        return None
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("Valores monetários e percentuais devem ser Decimal finito.")
    with localcontext() as context:
        context.prec = 38
        quantized = value.quantize(Decimal(1).scaleb(-scale))
    if quantized != value or abs(value) >= Decimal(10) ** (24 - scale):
        raise ValueError(f"Valor não cabe em DECIMAL(24,{scale}) sem perda.")
    return quantized


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("Horário fiscal sem fuso explícito.")
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def original_relative_path(digest: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("SHA-256 inválido.")
    return f"fiscal_ingestion/originals/{digest[:2]}/{digest}"


def preserve_originals(sources: Sequence[Any], files_root: Path) -> None:
    """Preserva bytes, sem decodificar, higienizar ou confiar no nome recebido."""
    for source in sources:
        if sha256(source.content).hexdigest() != source.sha256:
            raise ValueError(f"Hash de origem divergente: {source.name}")
        original_relative_path(source.sha256)
    for source in sources:
        target = files_root / original_relative_path(source.sha256)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if sha256(target.read_bytes()).hexdigest() != source.sha256:
                raise ValueError("Original já armazenado está divergente; interrompa e investigue.")
            continue
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(dir=target.parent, prefix=".partial-", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(source.content)
            if sha256(temporary.read_bytes()).hexdigest() != source.sha256:
                raise OSError("Falha ao conferir os bytes gravados.")
            os.replace(temporary, target)
            if sha256(target.read_bytes()).hexdigest() != source.sha256:
                raise OSError("Falha ao conferir o original no destino.")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def ingestion_rows(result: IngestionResult) -> dict[str, list[dict]]:
    """Materializa e valida o contrato antes da primeira gravação de tabelas."""
    context = dict(batch_id=result.batch_id, company_cnpj=result.company_cnpj,
                   competence=result.competence)
    rows: dict[str, list[dict]] = {name: [] for name in DATA_TABLES}
    for source in result.sources:
        rows["bronze.file_manifest"].append(context | dict(
            source_name=source.name, source_kind=source.kind, source_sha256=source.sha256,
            original_path=original_relative_path(source.sha256), byte_count=len(source.content),
            efd_layout_sha256=result.efd_layout_sha256))
    rows["bronze.ingestion_issues"] = [context | dict(
        code=issue.code, source=issue.source, detail=issue.detail, blocking=issue.blocking)
        for issue in result.issues]
    counts = ("document_count", "exact_links", "alternate_links", "unlinked_documents",
              "unresolved_efd_documents")
    amounts = ("active_revenue", "active_purchases", "cancelled_revenue",
               "observed_pis_payable", "observed_cofins_payable", "observed_iss_revenue",
               "active_document_value", "linked_active_document_value", "unmatched_efd_value")
    rows["bronze.ingestion_coverage"] = [context | {
        name: getattr(result.coverage, name) for name in counts} | {
        name: _money(getattr(result.coverage, name, None)) for name in amounts}]
    efd_source = next((source for source in result.sources if source.kind == "EFD_CONTRIBUICOES"), None)
    if result.efd is not None:
        if efd_source is None:
            raise ValueError("EFD interpretada sem arquivo de origem.")
        for record in result.efd.records:
            identity = context | dict(source_sha256=efd_source.sha256, record_id=record.record_id,
                                      parent_record_id=record.parent_record_id, source_line=record.source_line)
            rows["bronze.efd_lines"].append(identity | dict(
                register=record.register, raw_line=record.raw_line,
                raw_values_json=_json(record.raw_values)))
            fields = record.values
            if record.register == "A100":
                rows["silver.efd_documents"].append(identity | dict(
                    document_number=fields.get("NUM_DOC"), document_date=fields.get("DT_DOC"),
                    operation_indicator=fields.get("IND_OPER"), participant_code=fields.get("COD_PART"),
                    status_code=fields.get("COD_SIT"), document_value=_money(fields.get("VL_DOC")),
                    pis_value=_money(fields.get("VL_PIS")), cofins_value=_money(fields.get("VL_COFINS")),
                    iss_value=_money(fields.get("VL_ISS")), fields_json=_json(fields)))
            elif record.register == "A170":
                rows["silver.efd_items"].append(identity | dict(
                    item_number=fields.get("NUM_ITEM"), item_code=fields.get("COD_ITEM"),
                    item_value=_money(fields.get("VL_ITEM")), pis_base=_money(fields.get("VL_BC_PIS")),
                    pis_rate=_money(fields.get("ALIQ_PIS"), 6), pis_value=_money(fields.get("VL_PIS")),
                    cofins_base=_money(fields.get("VL_BC_COFINS")),
                    cofins_rate=_money(fields.get("ALIQ_COFINS"), 6),
                    cofins_value=_money(fields.get("VL_COFINS")), fields_json=_json(fields)))
    for sourced in result.documents:
        document = sourced.document
        rows["silver.nfse_documents"].append(context | dict(
            source_sha256=sourced.source_sha256, nfse_key=document.key, document_number=document.number,
            dps_series=document.dps_series, dps_number=document.dps_number, environment=document.environment,
            document_competence=document.competence, issued_at=_utc(document.issued_at),
            emitter_cnpj=document.emitter_cnpj, emitter_cpf=document.emitter_cpf,
            provider_cnpj=document.provider_cnpj, provider_cpf=document.provider_cpf,
            taker_cnpj=document.taker_cnpj, taker_cpf=document.taker_cpf,
            service_value=_money(document.service_value),
            iss_value=_money(document.iss_value), pis_value=_money(document.pis_value),
            cofins_value=_money(document.cofins_value), declared_json=_json(document.declared),
            observed_json=_json(document.observed), regimes_json=_json(document.regimes),
            rtc_json=_json(document.rtc), fields_json=_json(document.fields)))
    for sourced in result.events:
        event = sourced.event
        rows["silver.nfse_events"].append(context | dict(
            source_sha256=sourced.source_sha256, nfse_key=event.key, event_id=event.event_id,
            event_code=event.code, environment=event.environment,
            occurred_at=_utc(event.occurred_at), fields_json=_json(event.fields)))
    rows["silver.service_operations"] = [context | dict(
        nfse_key=operation.nfse_key, document_number=operation.number, direction=operation.direction,
        status=operation.status, service_value=_money(operation.value),
        nfse_source_sha256=operation.nfse_source_sha256, efd_record_id=operation.efd_record_id,
        link_method=operation.link_method, event_source_sha256=operation.event_source_sha256)
        for operation in result.operations]
    if not result.publishable:
        for table in rows:
            if table.startswith("silver."):
                rows[table] = []
    return rows


def publish_ingestion(
    result: IngestionResult, store: PublicationStore, files_root: Path,
) -> PublicationReceipt:
    """Publica no fim; falha intermediária deixa o lote indisponível para consumo."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", result.batch_id):
        raise ValueError("Identificador de lote inválido.")
    rows = ingestion_rows(result)
    canonical_sources = [{key: value for key, value in row.items() if key != "source_name"}
                         for row in rows["bronze.file_manifest"]]
    canonical_rows = rows | {"bronze.file_manifest": canonical_sources}
    fingerprint = sha256(_json({
        "tables": {name: sorted(items, key=_json) for name, items in canonical_rows.items()},
        "schema_revision": result.schema_revision, "schema_sha256": result.schema_sha256,
        "efd_layout_sha256": result.efd_layout_sha256, "parser_version": result.parser_version,
    }).encode("utf-8")).hexdigest()
    previous = store.completed_batch(result.batch_id)
    if previous is not None and previous["result_sha256"] != fingerprint:
        raise ValueError("Lote concluído é imutável; o resultado recebido diverge.")
    preserve_originals(result.sources, files_root)
    if previous is not None:
        return PublicationReceipt(result.batch_id, "COMPLETED", True, fingerprint)
    for table, items in rows.items():
        store.replace_batch(table, result.batch_id, items)
    status = "COMPLETED" if result.publishable else "REJECTED"
    store.replace_batch("bronze.ingestion_batches", result.batch_id, [dict(
        batch_id=result.batch_id, company_cnpj=result.company_cnpj, competence=result.competence,
        schema_revision=result.schema_revision, schema_sha256=result.schema_sha256,
        efd_layout_sha256=result.efd_layout_sha256,
        result_sha256=fingerprint, status=status,
        published_at=datetime.now(timezone.utc).replace(tzinfo=None), parser_version=result.parser_version)])
    return PublicationReceipt(result.batch_id, status, False, fingerprint)


class SparkDeltaStore:
    """Usa a sessão Fabric e um Lakehouse padrão com schemas habilitados."""

    def __init__(self, spark: Any):
        self.spark = spark
        spark.conf.set("spark.sql.session.timeZone", "UTC")

    def completed_batch(self, batch_id: str) -> Mapping[str, Any] | None:
        from pyspark.sql import functions as F

        name = "bronze.ingestion_batches"
        if not self.spark.catalog.tableExists(name):
            return None
        records = (self.spark.table(name).filter(
            (F.col("batch_id") == batch_id) & (F.col("status") == "COMPLETED"))
            .limit(2).collect())
        if len(records) > 1:
            raise ValueError("Publicação duplicada no registro de lotes.")
        return records[0].asDict() if records else None

    def replace_batch(self, table: str, batch_id: str, rows: Sequence[dict]) -> None:
        if table not in TABLE_SCHEMAS or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", batch_id):
            raise ValueError("Tabela ou lote inválido.")
        if any(row["batch_id"] != batch_id for row in rows):
            raise ValueError("Gravação contém outro lote.")
        schema = table.split(".")[0]
        self.spark.sql(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        frame = self.spark.createDataFrame(list(rows), schema=TABLE_SCHEMAS[table])
        writer = frame.write.format("delta")
        if self.spark.catalog.tableExists(table):
            if table == "bronze.ingestion_batches" and "parser_version" not in self.spark.table(table).columns:
                self.spark.sql("ALTER TABLE bronze.ingestion_batches ADD COLUMNS (parser_version STRING)")
            writer.mode("overwrite").option("replaceWhere", f"batch_id = '{batch_id}'").saveAsTable(table)
        else:
            writer.mode("errorifexists").partitionBy("batch_id").saveAsTable(table)

    def published_rows(self, table: str) -> Any:
        """Consumidores devem usar este filtro, inclusive nas tabelas Silver."""
        from pyspark.sql import functions as F

        if table not in DATA_TABLES:
            raise ValueError("Tabela de dados desconhecida.")
        completed = (self.spark.table("bronze.ingestion_batches")
                     .filter(F.col("status") == "COMPLETED").select("batch_id"))
        return self.spark.table(table).join(completed, "batch_id", "left_semi")
