import json
from pathlib import Path

import pytest

from tax_reform_impact_simulator.fabric_delta import publish_ingestion
from tax_reform_impact_simulator.normalization import ingest_fiscal_batch
from tax_reform_impact_simulator.simulation import simulate
from tax_reform_impact_simulator.simulation_input import load_batch


DATA = Path(__file__).resolve().parents[1] / "examples" / "data"


@pytest.fixture
def fiscal_inputs() -> tuple[bytes, dict[str, bytes]]:
    efd = (DATA / "efd_contribuicoes_reference.txt").read_bytes()
    documents = {path.name: path.read_bytes() for path in (DATA / "nfse_nacional").glob("*.xml")}
    return efd, documents


class Frame:
    def __init__(self, rows):
        self.rows = rows

    def where(self, condition):
        clauses = [clause.split(" = ") for clause in condition.split(" AND ")]
        return Frame([row for row in self.rows if all(row[name] == value.strip("'") for name, value in clauses)])

    def collect(self):
        return [SparkRow(row) for row in self.rows]


class SparkRow(dict):
    def asDict(self):
        return dict(self)


class Tables(dict):
    def table(self, name):
        return Frame(self[name])

    def completed_batch(self, batch_id):
        return None

    def replace_batch(self, table, batch_id, rows):
        self[table] = rows


@pytest.fixture
def published(fiscal_inputs, tmp_path):
    parsed = ingest_fiscal_batch(*fiscal_inputs, company_cnpj="99999999000191", competence="2026-01")
    tables = Tables()
    publish_ingestion(parsed, tables, tmp_path)
    return tables


@pytest.fixture
def fiscal_batch(published):
    return load_batch(published, published["bronze.ingestion_batches"][0]["batch_id"])


@pytest.fixture
def fiscal_config():
    return json.loads((DATA / "scenarios_v1.json").read_text(encoding="utf-8"))


@pytest.fixture
def fiscal_simulation(fiscal_batch, fiscal_config):
    return simulate(fiscal_batch, fiscal_config)
