"""Valida os vínculos PBIR e as proteções versionadas, sem abrir uma sessão Fabric."""

import json
from pathlib import Path
import re

from tax_reform_impact_simulator.analytics_delta import CONTRACTS
from tax_reform_impact_simulator.bi_publication import PUBLICATIONS, SCHEMA
from tax_reform_impact_simulator.bi_refresh import TABLES


FABRIC = Path(__file__).parents[1] / "fabric"
MODEL = FABRIC / "impact_model.SemanticModel" / "definition"
REPORT = FABRIC / "impact_report.Report"


def _read(path):
    return path.read_text(encoding="utf-8-sig")


def test_direct_lake_contracts():
    assert "directLakeBehavior: directLakeOnly" in _read(MODEL / "model.tmdl")
    for logical, physical in TABLES.items():
        definition = _read(MODEL / "tables" / f"{logical}.tmdl")
        assert "mode: directLake" in definition
        assert f"entityName: {physical}" in definition
        assert "schemaName: gold" in definition
        schemas = CONTRACTS | {
            PUBLICATIONS: SCHEMA,
            "gold.bi_access": "user_object_id STRING, company_cnpj STRING, user_upn STRING",
        }
        schema = schemas["gold." + physical]
        for column, kind in re.findall(r"(\w+) (STRING|DECIMAL|BIGINT|INT|BOOLEAN)", schema):
            assert f"sourceColumn: {column}\n" in definition
            if kind == "DECIMAL":
                assert re.search(rf"column {column}\s+dataType: decimal\b", definition)


def test_report_bindings():
    ref = json.loads(_read(REPORT / "definition.pbir"))["datasetReference"]
    assert ref == {"byPath": {"path": "../impact_model.SemanticModel"}}
    pages = REPORT / "definition" / "pages"
    order = json.loads(_read(pages / "pages.json"))["pageOrder"]
    assert len(set(order)) == len(order) == 5
    for page in order:
        visuals = list((pages / page).glob("visuals/*/visual.json"))
        assert visuals
        for visual in visuals:
            config = json.loads(_read(visual))["visual"]
            for role in config.get("query", {}).get("queryState", {}).values():
                for projection in role["projections"]:
                    kind, field = next(iter(projection["field"].items()))
                    table = field["Expression"]["SourceRef"]["Entity"]
                    name = field["Property"]
                    definition = _read(MODEL / "tables" / f"{table}.tmdl")
                    assert re.search(rf"\b{kind.lower()} '?{re.escape(name)}'?(?=\s|=)", definition)
                    if name == "analytical_version_id":
                        assert table == "Publications"


def test_single_restrictive_role():
    role, = (MODEL / "roles").glob("*.tmdl")
    definition = _read(role)
    assert TABLES["Access"] == "bi_access"
    for table in ("Access", "Publications", "Scenarios"):
        rule = definition.split(f"tablePermission {table} =")[1].split("tablePermission")[0]
        assert "VAR Principal = LOWER(USERPRINCIPALNAME())" in rule
        assert "VAR Actor = LOWER(USEROBJECTID())" in rule
        assert 'CONTAINSSTRING(Principal, "@")' in rule
        assert "'Access'[user_upn] == Principal" in rule
        assert "LEN('Access'[user_object_id]) = 36" in rule
        assert "(Actor == Principal || Actor == 'Access'[user_object_id])" in rule
        if table == "Access":
            continue
        assert "COUNTROWS(FILTER('Access'," in rule
        assert f"'Access'[company_cnpj] == '{table}'[company_cnpj])) = 1" in rule
        assert "LEN(TRIM('Publications'[analytical_version_id])) = 64" in rule
    scenarios = definition.split("tablePermission Scenarios =")[1].split("tablePermission")[0]
    assert "'Publications'[simulation_run_id], 'Scenarios'[simulation_run_id]" in scenarios
    assert "'Publications'[company_cnpj], 'Scenarios'[company_cnpj]" in scenarios


def test_report_selection_and_evidence():
    pages = REPORT / "definition" / "pages"
    version_pages = set()
    detail = False
    for path in pages.glob("*/visuals/*/visual.json"):
        spec = json.loads(_read(path))
        visual = spec["visual"]
        fields = {
            field["queryRef"]
            for role in visual.get("query", {}).get("queryState", {}).values()
            for field in role["projections"]
        }
        if visual["visualType"] == "tableEx" and "Scenarios.scenario_year" in fields:
            assert {"Scenarios.scenario_date", "Scenarios.tax_phase"} <= fields
        if visual["visualType"] == "card":
            labels = visual["objects"]["labels"][0]["properties"]
            assert labels["labelDisplayUnits"]["expr"]["Literal"]["Value"] == "1D"
        if visual["visualType"] == "slicer" and "Publications.analytical_version_id" in fields:
            guard, = spec["filterConfig"]["filters"]
            assert guard["field"]["Measure"]["Property"] == "Versão compatível"
            version_pages.add(path.parents[2].name)
        if "Scenarios.Publicação" in fields:
            assert {"Scenarios.Motivos da ponte", "Scenarios.Motivos do caixa", "Scenarios.Situação gerencial"} <= fields
        if {"Scenarios.Resultado base", "Publications.analytical_version_id"} <= fields:
            assert "Scenarios.Situação gerencial" in fields
        if "Components.nfse_key" in fields:
            assert {"Scenarios.Situação do documento", "Scenarios.Valor do documento"} <= fields
            detail = True
        if "Scenarios.Necessidade" in fields and "Management.cash_source" in fields:
            assert "Scenarios.Limitação de caixa" in fields
        if "Management.bridge_source" in fields:
            assert "Scenarios.Limitação da ponte" in fields
        if "Scenarios.Carga sobre base RTC" in fields:
            assert "Scenarios.Estado fiscal" in fields
        if {"Scenarios.coverage_status", "Scenarios.Estado fiscal"} & fields:
            assert {"Scenarios.coverage_reasons_json", "Scenarios.potential_coverage_reasons"} <= fields
    assert detail
    assert version_pages == set(json.loads(_read(pages / "pages.json"))["pageOrder"])
