"""Mesmo lote econômico em duas revisões documentais e duas vigências."""

from decimal import Decimal
import json
from runpy import run_path

import pytest

from conftest import DATA, Tables
from tax_reform_impact_simulator.analytics import project
from tax_reform_impact_simulator.fabric_delta import publish_ingestion
from tax_reform_impact_simulator.fiscal_operation import _include_suppliers, run_operation
from tax_reform_impact_simulator.managerial import CASH_HEADER, parse_management
from tax_reform_impact_simulator.nfse_nacional import parse_nfse
from tax_reform_impact_simulator.normalization import ingest_fiscal_batch
from tax_reform_impact_simulator.simulation import simulate
from tax_reform_impact_simulator.simulation_input import load_batch


DECEMBER = run_path(str(DATA.parents[1] / "scripts/nfse_december.py"))


def _lot(layout, folder, indicator=b"<indFinal>0</indFinal>"):
    efd, xml, keys = DECEMBER["generate"](layout)
    name = "SYNTH-NFSE-IN-0001.xml"
    xml[name] = xml[name].replace(b"<indFinal>0</indFinal>", indicator)
    parsed = ingest_fiscal_batch(efd, xml, company_cnpj="99999999000191", competence="2026-12")
    tables = Tables()
    folder.mkdir()
    publish_ingestion(parsed, tables, folder)
    return load_batch(tables, parsed.batch_id), keys


@pytest.mark.parametrize("layout", ["1.01", "1.02"])
@pytest.mark.parametrize("flag,content", [
    (None, None), ("0", "0"), ("1", "1"), ("1", "1<!-- nota -->"),
    ("1", "<?obs teste?>1"), ("0", "<!-- nota -->0<?obs teste?>"),
])
def test_purchase_eligibility(layout, flag, content, tmp_path):
    tag = f"<indFinal>{content}</indFinal>".encode() if flag else b""
    batch, keys = _lot(layout, tmp_path / layout, tag)
    purchase, = [o for o in batch.operations if o.direction == "PURCHASE" and o.service_value == 40000]
    assert purchase.ind_final == flag
    for month in ("feb", "mar"):
        facts = _example(batch, keys, month)
        projected = project(*facts, parse_management(None, None))
        row, = [s for s in projected.scenarios if not s["share_ppm"]]
        trace, = [t for t in facts[3] if t["nfse_key"] == purchase.nfse_key and not t["simple_share"]]
        assert json.loads(trace["assumptions_json"])["indFinal"] == flag
        assert trace["source_sha256"] == purchase.source_sha256
        if month == "feb":
            assert row["rtc_net_potential"] == row["rtc_credit_potential_known"] == 0
        elif flag == "1":
            assert row["rtc_credit_potential_known"] == 2100
            assert row["rtc_net_potential"] is None and row["potential_coverage_status"] == "PARTIAL"
            assert "PERSONAL_USE_REVIEW_REQUIRED" in row["potential_coverage_reasons"]
            parts = [r for r in facts[2] if r["nfse_key"] == purchase.nfse_key and r["component"] == "cbs"]
            assert len(parts) == 3
            assert all(r["base"] == 34300 and r["service_value"] == 40000 and r["credit_potential"] is None
                       and r["regular_credit_potential"] is None and r["credit_appropriable"] is None for r in parts)
            parts[0]["credit_potential"] = Decimal("1.00")
            with pytest.raises(ValueError, match="indFinal=1"):
                project(*facts, parse_management(None, None))
        else:
            assert row["rtc_net_potential"] == Decimal("8134.86")


@pytest.mark.parametrize("layout", ["1.01", "1.02"])
def test_personal_use_rejects_appropriation_in_preview(layout, tmp_path):
    efd, xml, keys = DECEMBER["generate"](layout)
    lot = tmp_path / "lot"
    lot.mkdir()
    (lot / "efd.txt").write_bytes(efd)
    for name, data in xml.items():
        if name == "SYNTH-NFSE-IN-0001.xml":
            data = data.replace(b"<indFinal>0", b"<indFinal><!-- nota -->1<?obs teste?>")
        (lot / name).write_bytes(data)
    cfg = json.loads((DATA / "scenarios_v1.json").read_text("utf8"))
    key = keys["35503082233333333000191000000000200126011234567899"]
    cfg["scenarios"] = cfg["scenarios"][:1]
    cfg["scenarios"][0].update(date="2026-12-12", operations={key: {
        "appropriation": {"cbs": "100", "ibs_state": "10", "ibs_municipal": "0"},
        "appropriation_source": "Comprovação sintética",
    }})
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf8")
    result = run_operation(tmp_path, None, None, mode="PREVIEW", folder="lot", company="99999999000191",
                           competence="2026-12", assumptions_path="cfg.json", actor="Teste")
    assert result["status"] == "REJECTED"
    assert "indFinal=1" in (tmp_path / result["diagnostics_path"]).read_text("utf8")


@pytest.mark.parametrize("layout", ["1.01", "1.02"])
@pytest.mark.parametrize("markup", [b"<!-- nota -->", b"<?obs teste?>"])
def test_xml_text_fragments(layout, markup):
    _, xml, _ = DECEMBER["generate"](layout)
    name = "SYNTH-NFSE-IN-0001.xml"
    original = xml[name]
    for field, value in [(b"vServ", b"40000.00"), (b"CNPJ", b"33333333000191"),
                         (b"cClassTrib", b"000001"), (b"dhProc", b"2026-12-15T11:01:00-03:00")]:
        token = b"<" + field + b">" + value
        assert token in original
        for pos in (0, 2, len(value)):
            split = b"<" + field + b">" + value[:pos] + markup + value[pos:]
            xml[name] = original.replace(token, split)
            assert parse_nfse(xml[name]) == parse_nfse(original)


@pytest.mark.parametrize("layout", ["1.01", "1.02"])
@pytest.mark.parametrize("file,old,new,code", [
    ("CANCEL-0001", "26T09:01:00-03:00", "09T09:01:00-03:00", "EVENT_CHRONOLOGY"),
    ("CANCEL-0001", "26T09:01:00-03:00", "26T09:59:59-02:00", "EVENT_CHRONOLOGY"),
    ("CANCEL-0001", "26T09:00:00-03:00", "25T14:00:59-03:00", "EVENT_CHRONOLOGY"),
    ("OUT-0001", "10T10:31:00-03:00", "10T10:29:59-03:00", "NFSE_CHRONOLOGY"),
    ("CANCEL-0001", "26T09:01:00-03:00", "26T08:00:00-04:00", None),
    ("CANCEL-0001", "26T09:00:00-03:00", "25T14:01:00-03:00", None),
    ("CANCEL-0001", "26T09:00:00-03:00", "25T23:59:59-03:00", None),
    ("OUT-0001", "10T10:31:00-03:00", "10T10:30:00-03:00", None),
])
def test_document_chronology(layout, file, old, new, code, tmp_path):
    efd, xml, keys = DECEMBER["generate"](layout)
    name = f"SYNTH-NFSE-{file}.xml"
    assert old.encode() in xml[name]
    xml[name] = xml[name].replace(old.encode(), new.encode())
    lot = ingest_fiscal_batch(efd, xml, company_cnpj="99999999000191", competence="2026-12")
    assert len(lot.documents) == 5 and len(lot.events) == 1
    if not code:
        assert lot.publishable and sum(o.status == "CANCELLED" for o in lot.operations) == 1
        return
    assert not lot.publishable and any(i.code == code and i.blocking for i in lot.issues)
    assert sum(o.status == "UNRESOLVED" for o in lot.operations) == 1
    tables = Tables()
    assert publish_ingestion(lot, tables, tmp_path).status == "REJECTED"
    assert not any(rows for table, rows in tables.items() if table.startswith("silver."))
    folder = tmp_path / "lot"
    folder.mkdir()
    (folder / "efd.txt").write_bytes(efd)
    for filename, data in xml.items():
        (folder / filename).write_bytes(data)
    (tmp_path / "cfg.json").write_text(json.dumps(DECEMBER["projection"](keys, "mar")), encoding="utf8")
    result = run_operation(tmp_path, None, None, mode="PREVIEW", folder="lot", company="99999999000191",
                           competence="2026-12", assumptions_path="cfg.json", actor="Teste")
    assert result["status"] == "REJECTED" and not result.get("review_id")
    assert code in (tmp_path / result["diagnostics_path"]).read_text("utf8")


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
