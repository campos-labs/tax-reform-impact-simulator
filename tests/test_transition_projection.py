"""Mesmo lote econômico em duas revisões documentais e duas vigências."""

from decimal import Decimal
import json
from runpy import run_path

import pytest

from conftest import DATA, Tables
from tax_reform_impact_simulator.analytics import project
from tax_reform_impact_simulator.fabric_delta import publish_ingestion
from tax_reform_impact_simulator.fiscal_operation import _include_suppliers
from tax_reform_impact_simulator.managerial import CASH_HEADER, parse_management
from tax_reform_impact_simulator.normalization import ingest_fiscal_batch
from tax_reform_impact_simulator.simulation import simulate
from tax_reform_impact_simulator.simulation_input import load_batch


DECEMBER = run_path(str(DATA.parents[1] / "scripts/nfse_december.py"))


def _lot(layout, folder):
    efd, xml, keys = DECEMBER["generate"](layout)
    parsed = ingest_fiscal_batch(efd, xml, company_cnpj="99999999000191", competence="2026-12")
    tables = Tables()
    folder.mkdir()
    publish_ingestion(parsed, tables, folder)
    return load_batch(tables, parsed.batch_id), keys


def _example(batch, keys, month):
    config = DECEMBER["projection"](keys, month)
    sim = simulate(batch, config)
    assert simulate(batch, config).run_id == sim.run_id
    return (sim.run | {"status": "COMPLETED", "result_sha256": "a" * 64}, sim.summary, sim.detail, sim.trace)


def test_two_layouts_two_phases(tmp_path):
    values = {}
    runs = set()
    for layout in ("1.01", "1.02"):
        batch, keys = _lot(layout, tmp_path / layout)
        for month, day, phase in (("feb", "2027-02-28", "TEST_2027"), ("mar", "2027-03-01", "REGULAR_2027")):
            facts = _example(batch, keys, month)
            result = project(*facts, parse_management(None, None))
            runs.add(result.run_id)
            assert len(result.scenarios) == 3
            assert all((r["competence"], r["scenario_date"], r["tax_phase"]) == ("2026-12", day, phase)
                       for r in result.scenarios)
            row, = [r for r in result.scenarios if r["share_ppm"] == 0]
            assert row["active_revenue"] == 150000
            assert row["rtc_net_potential"] == (0 if month == "feb" else Decimal("8134.86"))
            assert row["legacy_pis_projected"] + row["legacy_cofins_projected"] == (10175 if month == "feb" else 0)
            values[layout, month] = [
                (r["share_ppm"], r["rtc_debit"], r["rtc_credit_potential_known"], r["rtc_net_potential"],
                 r["legacy_iss_projected"], r["potential_coverage_reasons"]) for r in result.scenarios
            ]
            csv = (CASH_HEADER + ",scenario_date\n2027,0,iss,,,,4100,Estimativa,2027-02-28\n").encode()
            inputs = parse_management(None, csv)
            if month == "mar":
                with pytest.raises(ValueError):
                    project(*facts, inputs)
            else:
                rows = project(*facts, inputs).management
                total, = [r for r in rows if r.get("cash_component") == "TOTAL" and not r["share_ppm"]]
                assert total["total_payment_need"] == 14275
    assert len(runs) == 4
    for month in ("feb", "mar"):
        assert values["1.01", month] == values["1.02", month]


def test_supplier_date_required():
    cfg = json.loads((DATA / "scenarios_2027_mar.json").read_text("utf8"))
    csv = (b"ano,cnpj,elegivel,cbs,ibs_estadual,ibs_municipal,origem,scenario_date\n"
           b"2027,44444444000191,true,SIMPLES,SIMPLES,SIMPLES,Exemplo,2027-02-28\n")
    with pytest.raises(ValueError, match="scenario_date"):
        _include_suppliers(cfg, csv)
