from contextlib import contextmanager
import json
from pathlib import Path
from urllib.error import HTTPError
from uuid import uuid4

import pytest

from tax_reform_impact_simulator import fiscal_operation, operation_guard


@pytest.fixture
def parameters(tmp_path, fiscal_inputs):
    efd, documents = fiscal_inputs
    lot = tmp_path / "entrada"
    lot.mkdir()
    (lot / "efd.txt").write_bytes(efd)
    for name, content in documents.items():
        (lot / name).write_bytes(content)
    sample = Path(__file__).resolve().parents[1] / "examples/data/scenarios_v1.json"
    (tmp_path / "premissas.json").write_bytes(sample.read_bytes())
    return dict(folder="entrada", company="99999999000191", competence="2026-01",
                assumptions_path="premissas.json", actor="Analista de teste")


def test_confirm_uses_reviewed_bytes_and_retains_attempts(tmp_path, parameters, monkeypatch):
    seen = []

    @contextmanager
    def lock(**kwargs):
        seen.append(kwargs["attempt_id"])
        yield

    def publish(prepared, spark, root, response):
        assert prepared.lot.sources[0].content == (root / "entrada/efd.txt").read_bytes()
        response.update(status="COMPLETED", simulation_run_id="test-run")

    monkeypatch.setattr(fiscal_operation, "_publish", publish)
    preview = fiscal_operation.run_operation(tmp_path, None, lock, mode="PREVIEW", **parameters)
    assert preview["status"] == "READY" and not seen
    diagnostics = json.loads((tmp_path / preview["diagnostics_path"]).read_text(encoding="utf-8"))
    assert diagnostics["effective_assumptions"]["simple_shares"] == ["0", "0.5", "1"]
    assert diagnostics["coverage"]["document_count"] == 5
    approval = dict(mode="EXECUTE", review_id=preview["review_id"], reason="Teste sintético")
    accepted = fiscal_operation.run_operation(tmp_path, None, lock, **approval, **parameters)
    assert accepted["status"] == "COMPLETED" and seen == [accepted["attempt_id"]]

    path = tmp_path / parameters["assumptions_path"]
    source = path.read_bytes()
    path.write_bytes(source.replace(b'"9"', b'"8"', 1))
    changed = fiscal_operation.run_operation(tmp_path, None, lock, **approval, **parameters)
    assert changed["status"] == "REVIEW_REQUIRED" and len(seen) == 1
    assert (tmp_path / accepted["diagnostics_path"]).is_file()

    path.write_bytes(source)
    xml = next((tmp_path / "entrada").glob("*.xml"))
    xml.write_bytes(xml.read_bytes() + b"\n")
    assert fiscal_operation.run_operation(tmp_path, None, lock, **approval, **parameters)["status"] == "REVIEW_REQUIRED"


def test_rejected_batch_and_busy_writer(tmp_path, parameters):
    @contextmanager
    def busy(**kwargs):
        raise operation_guard.PublicationBusy
        yield

    preview = fiscal_operation.run_operation(tmp_path, None, busy, mode="PREVIEW", **parameters)
    blocked = fiscal_operation.run_operation(tmp_path, None, busy, mode="EXECUTE",
                                             review_id=preview["review_id"], reason="Teste", **parameters)
    assert blocked["status"] == "BUSY"
    (tmp_path / "entrada/efd.txt").write_bytes(b"invalid")
    rejected = fiscal_operation.run_operation(tmp_path, None, busy, mode="PREVIEW", **parameters)
    assert rejected["status"] == "REJECTED" and rejected["review_id"] is None


@pytest.mark.parametrize(("scenario_index", "note", "supplement", "expected"), [
    (0, "35503082233333333000191000000000200126011234567899",
     {"appropriation": {"cbs": "308.71"}, "appropriation_source": "Comprovação sintética"},
     "Apropriação superior ao valor documental"),
    (1, "35503082299999999000191000000000100126011234567890",
     {"cindop": "100301", "source": "Complemento sintético"},
     "O complemento diverge"),
    (1, "35503082244444444000191000000000200226011234567892",
     {"simple_credit": {"cbs": "1"}, "simple_credit_source": "Complemento sintético"},
     "Crédito do Simples informado para componente fora desse recolhimento"),
])
def test_preview_rejects_assumptions_incompatible_with_documents(
    tmp_path, parameters, scenario_index, note, supplement, expected,
):
    path = tmp_path / parameters["assumptions_path"]
    config = json.loads(path.read_text(encoding="utf-8"))
    scenario = config["scenarios"][scenario_index]
    scenario.setdefault("operations", {}).setdefault(note, {}).update(supplement)
    if "simple_credit" in supplement:
        scenario["suppliers"]["44444444000191"]["components"]["cbs"] = "REGULAR"
    path.write_text(json.dumps(config), encoding="utf-8")

    preview = fiscal_operation.run_operation(tmp_path, None, None, mode="PREVIEW", **parameters)

    assert preview["status"] == "REJECTED" and preview["review_id"] is None
    diagnostics = json.loads((tmp_path / preview["diagnostics_path"]).read_text(encoding="utf-8"))
    assert expected in diagnostics["simulation_error"]
    assert note in diagnostics["simulation_error"]
    assert diagnostics["effective_assumptions"] == config
    assert not (tmp_path / fiscal_operation.CONTROL / "reviews").exists()
    assert not (tmp_path / "fiscal_ingestion").exists()


def test_supplier_csv_conflicts_are_explicit(tmp_path, parameters):
    filename = tmp_path / "fornecedores.csv"
    filename.write_text("ano,cnpj,elegivel,cbs,ibs_estadual,ibs_municipal,origem\n"
                        "2029,44444444000191,true,SIMPLES,SIMPLES,SIMPLES,Teste\n", encoding="utf-8")
    inputs = {key: value for key, value in parameters.items() if key != "actor"}
    with pytest.raises(ValueError, match="repetido"):
        fiscal_operation.prepare(tmp_path, **inputs, suppliers_path=filename.name)
    path = tmp_path / parameters["assumptions_path"]
    raw = json.loads(path.read_text(encoding="utf-8"))
    expected = raw["scenarios"][1].pop("suppliers")
    path.write_text(json.dumps(raw), encoding="utf-8")
    prepared = fiscal_operation.prepare(tmp_path, **inputs, suppliers_path=filename.name)
    assert prepared.assumptions["scenarios"][1]["suppliers"]["44444444000191"]["components"] == (
        expected["44444444000191"]["components"]
    )


def test_writer_releases_only_its_own_entity_tag(monkeypatch):
    class Response:
        headers = {"ETag": '"owner"'}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    calls = []

    def request(message, *, timeout):
        calls.append((message.get_method(), dict(message.header_items())))
        if len(calls) == 2:
            raise HTTPError(message.full_url, 409, "lock", {"x-ms-error-code": "PathAlreadyExists"}, None)
        return Response()

    monkeypatch.setattr(operation_guard, "urlopen", request)
    context = {"currentWorkspaceId": str(uuid4()), "defaultLakehouseId": str(uuid4())}
    with operation_guard.one_lake_writer(context, lambda scope: scope):
        with pytest.raises(operation_guard.PublicationBusy), operation_guard.one_lake_writer(context, lambda scope: scope):
            pytest.fail("Segundo escritor entrou.")
    assert calls[0][1]["If-none-match"] == "*" and calls[-1][1]["If-match"] == '"owner"'
