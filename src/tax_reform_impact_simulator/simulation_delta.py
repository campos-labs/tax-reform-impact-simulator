"""Publicação serial em Gold, com manifesto gravado por último."""

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import re

from .simulation import Simulation, canonical_json


RUNS = "gold.simulation_runs"
DETAIL = "gold.simulation_detail"
SUMMARY = "gold.simulation_summary"
TRACE = "gold.source_trace"
KEY = "simulation_run_id STRING"
CASE = KEY + ", scenario_year INT, simple_share DECIMAL(7,6)"
MONEY = "DECIMAL(24,2)"
SCHEMAS = {
    RUNS: KEY + ", batch_id STRING, batch_fingerprint STRING, version STRING, contract_version INT, "
    "catalog_sha256 STRING, assumptions_json STRING, company_cnpj STRING, competence STRING, "
    "efd_regime STRING, catalog_version STRING, result_sha256 STRING, status STRING, published_at TIMESTAMP",
    DETAIL: CASE + ", nfse_key STRING, direction STRING, operation_status STRING, component STRING, "
    f"service_value {MONEY}, base {MONEY}, nominal_rate DECIMAL(12,6), effective_rate DECIMAL(12,4), "
    f"observed_value {MONEY}, debit {MONEY}, regular_credit_potential {MONEY}, credit_potential {MONEY}, "
    f"credit_appropriable {MONEY}, withholding_mode STRING, regular_fraction DECIMAL(7,6), regular_base {MONEY}, "
    f"simple_base {MONEY}, supplier_option STRING, reason STRING, value_origin STRING, legacy_document_projected {MONEY}",
    SUMMARY: CASE + ", active_operations BIGINT, cancelled_operations BIGINT, coverage_status STRING, "
    f"coverage_reasons_json STRING, legacy_pis_observed {MONEY}, legacy_cofins_observed {MONEY}, "
    f"legacy_iss_observed {MONEY}, legacy_pis_projected {MONEY}, legacy_cofins_projected {MONEY}, "
    f"legacy_iss_projected {MONEY}, rtc_debit_known {MONEY}, rtc_credit_potential_known {MONEY}, "
    f"rtc_credit_appropriable_known {MONEY}, rtc_net {MONEY}, test_relief_assumed BOOLEAN",
    TRACE: CASE + ", nfse_key STRING, source_sha256 STRING, efd_record_id STRING, event_source_sha256 STRING, "
    "service_code STRING, nbs STRING, cindop STRING, classification STRING, rule_source STRING, assumptions_json STRING",
}


@dataclass(frozen=True)
class Receipt:
    simulation_run_id: str
    reused: bool
    result_sha256: str


def publish_simulation(result: Simulation, store, *, before_complete=None) -> Receipt:
    rows = {DETAIL: result.detail, SUMMARY: result.summary, TRACE: result.trace}
    digest = sha256(canonical_json({"run": result.run, "tables": rows}).encode()).hexdigest()
    previous = store.completed_run(result.run_id)
    if previous is not None:
        if previous["result_sha256"] != digest:
            raise ValueError("O cálculo diverge da execução imutável com a mesma assinatura.")
        return Receipt(result.run_id, True, digest)

    for name, records in rows.items():
        store.replace_run(name, result.run_id, records)
    if before_complete is not None:
        before_complete()
    store.replace_run(RUNS, result.run_id, (result.run | {
        "result_sha256": digest, "status": "COMPLETED",
        "published_at": datetime.now(timezone.utc).replace(tzinfo=None),
    },))
    return Receipt(result.run_id, False, digest)


class SparkSimulationStore:
    """Um escritor por Lakehouse. Cada tentativa substitui apenas sua partição."""

    def __init__(self, spark):
        self.spark = spark
        spark.conf.set("spark.sql.session.timeZone", "UTC")

    @staticmethod
    def _id(run_id):
        if not re.fullmatch(r"[a-f0-9]{64}", run_id):
            raise ValueError("Identificador de simulação inválido.")
        return run_id

    def completed_run(self, run_id):
        self._id(run_id)
        if not self.spark.catalog.tableExists(RUNS):
            return None
        rows = self.spark.table(RUNS).where(
            f"simulation_run_id = '{run_id}' AND status = 'COMPLETED'"
        ).limit(2).collect()
        if len(rows) > 1:
            raise ValueError("Mais de um manifesto publicado para a mesma simulação.")
        return rows[0].asDict() if rows else None

    def replace_run(self, table, run_id, rows):
        self._id(run_id)
        if table not in SCHEMAS or any(row["simulation_run_id"] != run_id for row in rows):
            raise ValueError("Tabela ou partição incompatível com a execução.")
        self.spark.sql("CREATE SCHEMA IF NOT EXISTS gold")
        frame = self.spark.createDataFrame(list(rows), schema=SCHEMAS[table])
        writer = frame.write.format("delta")
        if self.spark.catalog.tableExists(table):
            writer.mode("overwrite").option("replaceWhere", f"simulation_run_id = '{run_id}'").saveAsTable(table)
        else:
            writer.mode("errorifexists").partitionBy("simulation_run_id").saveAsTable(table)
