"""Liberação para o modelo semântico, independente da cobertura fiscal."""

import json
from types import SimpleNamespace

import pytest

from tax_reform_impact_simulator import bi_publication as bi
from tax_reform_impact_simulator.analytics import project
from tax_reform_impact_simulator.managerial import parse_management


@pytest.fixture
def management(fiscal_simulation):
    sim = fiscal_simulation
    run = sim.run | {"status": "COMPLETED", "result_sha256": "a" * 64}
    projection = project(run, sim.summary, sim.detail, sim.trace, parse_management(None, None))
    assert all(row["coverage_status"] == "PARTIAL" for row in projection.scenarios)
    cases = bi._matrix(run)
    assert {row["scenario_key"] for row in projection.scenarios} == {case[-1] for case in cases}
    return cases, projection.version_id, projection.management


def _validate(cases, version, rows):
    bi._check_management(cases, version, [tuple(row.get(key) for key in bi.METRICS) for row in rows])


def test_incomplete_coverage_allows_publication(management):
    cases, version, rows = management
    assert len(cases) == 9 and len(rows) == 117
    _validate(cases, version, reversed(rows))


@pytest.mark.parametrize("replacement", [
    {"bridge_group": "PAYROLL"}, {"cash_component": "TOTAL"}, {"scenario_key": None},
    {"simulation_run_id": "e" * 64}, {"analytical_version_id": "b" * 64},
    {"version_scenario_key": "a" * 64}, {"analytical_version": -1},
])
def test_rejects_corruption_even_with_unchanged_row_count(management, replacement):
    cases, version, rows = management
    next(row for row in rows if row.get("bridge_group") == "COSTS").update(replacement)
    with pytest.raises(ValueError, match="ponte"):
        _validate(cases, version, rows)


def test_missing_cash_component_replaced_by_duplicate(management):
    cases, version, rows = management
    next(row for row in rows if row.get("cash_component") == "iss")["cash_component"] = "cbs"
    with pytest.raises(ValueError, match="caixa"):
        _validate(cases, version, rows)


@pytest.mark.parametrize("shares", [[], ["0", "0.000000"]])
def test_invalid_matrix(shares):
    config = {"shares": shares, "scenarios": [{"date": "2033-01-01"}]}
    with pytest.raises(ValueError, match="Matriz"):
        bi._matrix({"simulation_run_id": "a" * 64, "assumptions_json": json.dumps(config)})


class Catalog:
    def __init__(self):
        self.rows = []
        self.catalog = self

    def tableExists(self, name):
        assert name == bi.PUBLICATIONS
        return bool(self.rows)

    def table(self, name):
        assert name == bi.PUBLICATIONS
        return self

    def where(self, clause):
        version = clause.split("'")[1]
        records = [SimpleNamespace(asDict=row.copy) for row in self.rows if row["analytical_version_id"] == version]
        return SimpleNamespace(take=lambda limit: records[:limit])

    def createDataFrame(self, rows, schema):
        assert schema == bi.SCHEMA

        def save(name):
            assert name == bi.PUBLICATIONS
            self.rows.extend(rows)

        writer = SimpleNamespace(saveAsTable=save)
        writer.mode = lambda mode: writer if mode == "append" else None
        writer.format = lambda fmt: writer if fmt == "delta" else None
        return SimpleNamespace(write=writer)


def test_release_and_refresh_are_independent(monkeypatch):
    spark = Catalog()
    run, first, second = "a" * 64, "b" * 64, "c" * 64

    def inspect(spark, run_id, version_id):
        return {"simulation_run_id": run_id, "analytical_version_id": version_id,
                "company_cnpj": "99999999000191", "scenario_count": 9,
                "component_count": 270, "management_count": 117}

    monkeypatch.setattr(bi, "_inspect", inspect)
    published = bi.release(spark, run, first)
    assert bi.release(spark, run, first) == bi.verify(spark, run, first) == published
    with pytest.raises(ValueError, match="ausente"):
        bi.verify(spark, run, second)
    assert spark.rows == [published]
    new = bi.release(spark, run, second)
    assert spark.rows == [published, new]
    with pytest.raises(ValueError, match="divergente"):
        bi.release(spark, "d" * 64, first)
    spark.rows.append(new)
    with pytest.raises(ValueError, match="duplicada"):
        bi.verify(spark, run, second)
    assert bi.verify(spark, run, first) == published
