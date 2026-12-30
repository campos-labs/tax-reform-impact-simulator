"""Projeções fiscais imutáveis e publicação atômica de cada versão gerencial."""

from .analytics import project
from .analytical_tax import TAX_SCHEMA
from .managerial import BRIDGE_SCHEMA, CASH_SCHEMA
from .simulation_delta import DETAIL, SUMMARY, TRACE, SCHEMAS, CASE, SparkSimulationStore


SCENARIOS = "gold.impact_scenarios"
COMPONENTS = "gold.impact_components"
MANAGEMENT = "gold.impact_management"
KEYS = "simulation_run_id STRING, scenario_year INT, share_ppm INT, scenario_key STRING"
CONTRACTS = {
    SCENARIOS: (
        KEYS + ", company_cnpj STRING, competence STRING, batch_id STRING, catalog_sha256 STRING, "
        "version STRING, fiscal_sha256 STRING" + SCHEMAS[SUMMARY].removeprefix(CASE) + ", " + TAX_SCHEMA
        + ", scenario_date STRING, tax_phase STRING"
    ),
    COMPONENTS: (
        KEYS + ", nfse_key STRING, direction STRING, operation_status STRING, component STRING, "
        "document_value DECIMAL(24,2), document_base DECIMAL(24,2), component_base DECIMAL(24,2), "
        "nominal_rate_scaled BIGINT, effective_rate_scaled BIGINT, regular_ppm INT, "
        "observed_value DECIMAL(24,2), debit DECIMAL(24,2), regular_credit_potential DECIMAL(24,2), "
        "credit_potential DECIMAL(24,2), credit_appropriable DECIMAL(24,2), withholding_mode STRING, "
        "regular_base DECIMAL(24,2), simple_base DECIMAL(24,2), supplier_option STRING, reason STRING, "
        "value_origin STRING, legacy_document_projected DECIMAL(24,2), source_sha256 STRING, "
        "event_source_sha256 STRING, efd_record_id STRING, service_code STRING, nbs STRING, cindop STRING, "
        "classification STRING, rule_source STRING"
    ),
    MANAGEMENT: (
        KEYS + ", analytical_version_id STRING, analytical_version INT, version_scenario_key STRING, "
        + BRIDGE_SCHEMA + ", " + CASH_SCHEMA
    ),
}


def read_projection(spark, run_id, management):
    from pyspark.sql import functions as F

    run = SparkSimulationStore(spark).completed_run(run_id)
    if run is None:
        raise ValueError("Selecione uma simulação concluída.")
    batch = spark.table("bronze.ingestion_batches").where(
        (F.col("batch_id") == run["batch_id"]) & (F.col("status") == "COMPLETED")
    ).limit(2).collect()
    if len(batch) != 1 or any(batch[0][field] != run[field] for field in ("company_cnpj", "competence")) or (
        batch[0]["result_sha256"] != run["batch_fingerprint"]
    ):
        raise ValueError("O lote concluído diverge do manifesto da simulação.")

    def scoped(name):
        return spark.table(name).where(F.col("simulation_run_id") == run_id)

    summary = scoped(SUMMARY)
    detail = scoped(DETAIL)
    trace = scoped(TRACE)
    sources = spark.table("silver.service_operations").where(F.col("batch_id") == run["batch_id"])
    cases = F.broadcast(summary.select("scenario_year", "simple_share"))
    expected = sources.select("nfse_key", F.col("nfse_source_sha256").alias("source_sha256"),
                              "efd_record_id", "event_source_sha256", "service_value", "direction",
                              F.col("status").alias("operation_status")).crossJoin(cases)
    keys = ["nfse_key", "scenario_year", "simple_share"]
    documents = detail.where(F.col("component") == "cbs").select(
        *keys, "service_value", "direction", "operation_status",
    )
    observed = trace.join(documents, keys, "full_outer")
    _same(expected, observed.select(*expected.columns), "origens na Silver e na Gold")
    return project(run, *([r.asDict() for r in frame.collect()] for frame in (summary, detail, trace)), management)


def _same(left, right, label):
    # EXCEPT ALL preserva multiplicidades e compara nulos, inclusive nas origens opcionais.
    if left.exceptAll(right).unionByName(right.exceptAll(left)).take(1):
        raise ValueError(f"Divergência em {label}.")


def _check_frames(scenarios, components):
    from pyspark.sql import functions as F

    key = F.sha2(F.concat_ws("|", "simulation_run_id", "scenario_year", "share_ppm"), 256)
    if scenarios.where(~key.eqNullSafe(F.col("scenario_key"))).take(1):
        raise ValueError("Chave de cenário divergente.")
    active = components.where(F.col("operation_status") == "ACTIVE")
    values = active.groupBy("scenario_key").agg(
        F.sum(F.when(F.col("direction") == "REVENUE", F.col("document_value")).otherwise(0)).alias("revenue"),
        F.sum(F.when(F.col("direction") == "PURCHASE", F.col("document_value")).otherwise(0)).alias("purchases"),
        F.count("document_value").alias("operations"),
    )
    expected = scenarios.select("scenario_key", "active_revenue", "active_purchases", "active_operations")
    _same(expected.where("active_operations > 0"), values.toDF(*expected.columns), "valores por documento")


def publish_projection(spark, projection):
    """Chamado sob a trava de publicação. A ponte e o caixa compartilham um único commit Delta."""
    from pyspark.sql import functions as F

    def frame(table, rows):
        return spark.createDataFrame(rows, schema=CONTRACTS[table])

    scenarios = frame(SCENARIOS, projection.scenarios)
    components = frame(COMPONENTS, projection.documents)
    management = frame(MANAGEMENT, projection.management)
    _check_frames(scenarios, components)
    pending = []
    if spark.catalog.tableExists(SCENARIOS):
        schema = dict(spark.table(SCENARIOS).dtypes)
        if any(schema.get(k) != "string" for k in ("scenario_date", "tax_phase")):
            raise ValueError("Aplique a extensão de vigência em gold.impact_scenarios antes da publicação.")
    for name, data, field, identifier in (
        (COMPONENTS, components, "simulation_run_id", projection.run_id),
        (SCENARIOS, scenarios, "simulation_run_id", projection.run_id),
        (MANAGEMENT, management, "analytical_version_id", projection.version_id),
    ):
        if spark.catalog.tableExists(name):
            existing = spark.table(name).where(F.col(field) == identifier)
            if existing.take(1):
                _same(data, existing.select(*data.columns), name)
                continue
        pending.append((name, data, field, identifier))

    if pending and pending[-1][0] != MANAGEMENT:
        raise ValueError("Versão publicada sem projeções fiscais íntegras.")
    for name, data, field, identifier in pending:
        data.write.format("delta").mode("append").saveAsTable(name)
        if name != MANAGEMENT:
            _same(data, spark.table(name).where(F.col(field) == identifier).select(*data.columns), name)
    return not pending
