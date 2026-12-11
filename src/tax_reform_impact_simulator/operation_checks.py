"""Conferências distribuídas de chaves, proveniência e totais publicados."""

from functools import reduce
from operator import or_

from .simulation import LEGACY
from .rtc_rules import COMPONENTS
from .simulation_delta import DETAIL, SUMMARY, TRACE


def _nonempty(frame, message):
    if frame.limit(1).count():
        raise ValueError(message)


def _unique(frame, keys, table):
    from pyspark.sql import functions as F

    invalid_keys = reduce(or_, (F.col(key).isNull() for key in keys), F.col("count") != 1)
    invalid = frame.groupBy(*keys).count().where(invalid_keys)
    _nonempty(invalid, f"Chave duplicada ou nula em {table}.")


def check_silver(spark, batch_id, company, competence, expected_documents):
    from pyspark.sql import functions as F

    def scoped(table):
        rows = spark.table(table).where(F.col("batch_id") == batch_id)
        _nonempty(rows.where(~F.col("company_cnpj").eqNullSafe(F.lit(company)) |
                             ~F.col("competence").eqNullSafe(F.lit(competence))), f"Contexto divergente em {table}.")
        return rows

    docs = scoped("silver.nfse_documents").select("nfse_key", "source_sha256")
    operations = scoped("silver.service_operations").select("nfse_key", "nfse_source_sha256")
    bronze = scoped("bronze.file_manifest").where(F.col("source_kind") == "NFSE_XML").select("source_sha256").distinct()
    keys = ["nfse_key"]
    _unique(docs, keys, "documentos Silver")
    _unique(operations, keys, "operações Silver")
    both = operations.withColumn("operation_present", F.lit(True)).join(
        docs.withColumn("document_present", F.lit(True)), keys, "full_outer",
    )
    _nonempty(both.where(F.col("operation_present").isNull() | F.col("document_present").isNull() |
                         F.col("source_sha256").isNull() |
                         ~F.col("nfse_source_sha256").eqNullSafe(F.col("source_sha256"))),
              "Documento ou operação ausente, órfão ou com origem divergente na Silver.")
    _nonempty(docs.join(bronze, "source_sha256", "left_anti"), "Documento Silver sem origem no manifesto Bronze.")
    if operations.count() != expected_documents:
        raise ValueError("Cardinalidade Silver divergente da cobertura de ingestão.")


def check_gold(spark, plan, operations):
    from pyspark.sql import functions as F

    run_id = plan.run["simulation_run_id"]
    case = ["scenario_year", "simple_share"]
    expected = spark.createDataFrame(
        [(scenario["date"].year, share) for scenario in plan.scenarios for share in plan.shares],
        "scenario_year int, simple_share decimal(7,6)",
    )

    def scoped(table, keys):
        rows = spark.table(table).where(F.col("simulation_run_id") == run_id)
        _unique(rows, keys, table)
        _nonempty(rows.join(expected, case, "left_anti"), f"Cenário inesperado em {table}.")
        return rows

    summary = scoped(SUMMARY, case)
    detail = scoped(DETAIL, [*case, "nfse_key", "component"])
    traces = scoped(TRACE, [*case, "nfse_key"])
    _nonempty(expected.join(summary, case, "left_anti"), "Cenário ausente no resumo Gold.")

    expected_notes = spark.createDataFrame(
        [(op.nfse_key, op.source_sha256, op.status, op.direction) for op in operations],
        "nfse_key string, source_sha256 string, expected_status string, expected_direction string",
    )
    notes_per_case = expected.crossJoin(expected_notes)
    trace_keys = [*case, "nfse_key", "source_sha256"]
    _nonempty(notes_per_case.join(traces, trace_keys, "left_anti"), "Operação esperada ausente na rastreabilidade Gold.")
    _nonempty(traces.join(notes_per_case, trace_keys, "left_anti"), "Origem ou operação inesperada na Gold.")

    _nonempty(detail.where(~F.col("component").isin(*COMPONENTS, *LEGACY)), "Componente inesperado na Gold.")
    keys = [*case, "nfse_key"]
    counts = detail.groupBy(*keys).count()
    _nonempty(notes_per_case.join(counts, keys, "left").where(
        ~F.col("count").eqNullSafe(F.lit(len(COMPONENTS) + len(LEGACY)))), "Detalhe Gold incompleto.")
    comparison = detail.join(notes_per_case, keys, "left")
    _nonempty(comparison.where(~F.col("operation_status").eqNullSafe(F.col("expected_status")) |
                               ~F.col("direction").eqNullSafe(F.col("expected_direction"))),
              "Situação, direção ou chave divergente no detalhe Gold.")

    receipts = detail.where((F.col("component") == "iss") & (F.col("direction") == "REVENUE") &
                            (F.col("operation_status") == "ACTIVE"))
    iss = receipts.groupBy(*case).agg(F.count("*").alias("iss_rows"), F.count("legacy_document_projected").alias("known"),
                                    F.sum("legacy_document_projected").alias("iss_sum"))
    compared = summary.join(iss, case, "left")
    expected_iss = F.when(F.col("iss_rows").isNull(), F.lit(0)).when(F.col("iss_rows") == F.col("known"), F.col("iss_sum"))
    _nonempty(compared.where(~F.col("legacy_iss_projected").eqNullSafe(expected_iss)),
              "ISS projetado diverge entre detalhe e resumo Gold.")
