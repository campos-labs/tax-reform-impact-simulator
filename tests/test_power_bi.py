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
        schema = (CONTRACTS | {PUBLICATIONS: SCHEMA})["gold." + physical]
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
    assert "tablePermission Publications = FALSE()" in definition
    assert "tablePermission Scenarios" in definition
    assert "CONTAINS('Publications'" in definition
    assert "company_cnpj" in definition and "simulation_run_id" in definition

