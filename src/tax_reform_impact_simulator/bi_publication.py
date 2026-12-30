"""Liberação explícita, por versão gerencial, das projeções imutáveis para o BI."""

from collections import Counter
from decimal import Decimal
import json
import re

from .analytics import ANALYTICAL_VERSION, digest, millionths, scenario_key
from .analytics_delta import COMPONENTS, KEYS, MANAGEMENT, SCENARIOS, _check_frames, _same
from .managerial import GROUPS
from .operation_checks import _unique
from .rtc_rules import COMPONENTS as RTC
from .simulation import LEGACY
from .simulation_delta import SUMMARY, SparkSimulationStore
from .transition import periods


PUBLICATIONS = "gold.bi_publications"
SCHEMA = (
    "simulation_run_id STRING, analytical_version_id STRING, company_cnpj STRING, "
    "scenario_count BIGINT, component_count BIGINT, management_count BIGINT"
)
TAXES = LEGACY + RTC
LINES = tuple((name, None) for name in (*GROUPS, "RESULT")) + tuple(
    (None, name) for name in (*TAXES, "TOTAL")
)
CASE = ("simulation_run_id", "scenario_year", "share_ppm", "scenario_key")
METRICS = (*CASE, "analytical_version_id", "analytical_version", "version_scenario_key",
           "bridge_group", "cash_component")


def _matrix(run):
    config = json.loads(run["assumptions_json"])
    identifier = run["simulation_run_id"]
    cases = []
    for scenario in config["scenarios"]:
        year = int(scenario["date"][:4])
        for fraction in config["shares"]:
            share = Decimal(fraction)
            cases.append((identifier, year, millionths(share), scenario_key(identifier, year, share)))
    if not cases or len(cases) != len(set(cases)):
        raise ValueError("Matriz fiscal vazia ou duplicada.")
    return cases


def _check_management(cases, version_id, rows):
    rows = [tuple(row) for row in rows]
    version = rows[0][5] if rows else None
    if version != ANALYTICAL_VERSION and not (version == 1 and all(case[1] != 2027 for case in cases)):
        raise ValueError("Versão analítica incompatível com a ponte e o caixa.")
    expected = Counter(
        (*case, version_id, version, digest([version_id, case[-1]]), *line)
        for case in cases for line in LINES
    )
    if Counter(tuple(row) for row in rows) != expected:
        raise ValueError("Chaves, grupos da ponte ou componentes de caixa divergentes.")


def _inspect(spark, run_id, version_id):
    from pyspark.sql import functions as F

    run = SparkSimulationStore(spark).completed_run(run_id)
    if not run or not run["company_cnpj"] or not run["result_sha256"]:
        raise ValueError("Simulação sem manifesto fiscal válido.")
    cases = _matrix(run)
    keys = [case[-1] for case in cases]
    version_keys = [digest([version_id, key]) for key in keys]
    # Um registro com o identificador errado mas a chave correta também seria alcançado pelo modelo.
    fiscal = (F.col("simulation_run_id") == run_id) | F.col("scenario_key").isin(keys)
    scenarios = spark.table(SCENARIOS).where(fiscal)
    components = spark.table(COMPONENTS).where(fiscal)
    management = spark.table(MANAGEMENT).where(
        (F.col("analytical_version_id") == version_id) | F.col("version_scenario_key").isin(version_keys)
    )
    count = len(cases) * len(LINES)
    _check_management(cases, version_id, management.select(*METRICS).take(count + 1))

    matrix = spark.createDataFrame(cases, KEYS)
    _same(matrix, scenarios.select(*CASE), "matriz publicada")
    summary = spark.table(SUMMARY).where(F.col("simulation_run_id") == run_id).withColumn(
        "share_ppm", (F.col("simple_share") * 1_000_000).cast("int")
    ).drop("simple_share")
    for field in ("company_cnpj", "competence", "batch_id", "catalog_sha256", "version"):
        summary = summary.withColumn(field, F.lit(run[field]))
    summary = summary.withColumn("fiscal_sha256", F.lit(run["result_sha256"]))
    transition = periods(json.loads(run["assumptions_json"])).get(2027, {})
    for field in ("scenario_date", "tax_phase"):
        summary = summary.withColumn(field, F.when(F.col("scenario_year") == 2027,
                                                   F.lit(transition.get(field)).cast("string")))
    _same(summary, scenarios.select(*summary.columns), "resumo e manifesto fiscal")

    operations = spark.table("silver.service_operations").where(F.col("batch_id") == run["batch_id"]).select(
        "nfse_key", F.col("nfse_source_sha256").alias("source_sha256"),
        "event_source_sha256", "efd_record_id", "direction", F.col("status").alias("operation_status"),
    )
    _unique(operations, ["nfse_key"], "operações Silver")
    document_count = operations.count()
    if not document_count:
        raise ValueError("Execução sem documentos.")
    taxes = spark.createDataFrame([(name,) for name in TAXES], "component STRING")
    expected = operations.crossJoin(F.broadcast(matrix)).crossJoin(F.broadcast(taxes))
    _same(expected, components.select(*expected.columns), "componentes e proveniência")
    _check_frames(scenarios, components)
    return {
        "simulation_run_id": run_id, "analytical_version_id": version_id, "company_cnpj": run["company_cnpj"],
        "scenario_count": len(cases), "component_count": document_count * len(cases) * len(TAXES),
        "management_count": count,
    }


def _publication(spark, run_id, version_id, *, allow_insert):
    if not isinstance(version_id, str) or not re.fullmatch("[0-9a-f]{64}", version_id):
        raise ValueError("Identificador de versão analítica inválido.")
    expected = _inspect(spark, run_id, version_id)

    def lookup():
        if not spark.catalog.tableExists(PUBLICATIONS):
            return []
        rows = spark.table(PUBLICATIONS).where(f"analytical_version_id = '{version_id}'").take(2)
        return [row.asDict() for row in rows]

    found = lookup()
    if not found and allow_insert:
        frame = spark.createDataFrame([expected], schema=SCHEMA)
        frame.write.format("delta").mode("append").saveAsTable(PUBLICATIONS)
        found = lookup()
    if found != [expected]:
        raise ValueError("Liberação do BI ausente, duplicada ou divergente.")
    return expected


def release(spark, run_id, version_id):
    """Executar sob one_lake_writer, somente após a publicação gerencial completa."""
    return _publication(spark, run_id, version_id, allow_insert=True)


def verify(spark, run_id, version_id):
    """Repete as conferências sem liberar versões nem recalcular resultados."""
    return _publication(spark, run_id, version_id, allow_insert=False)
