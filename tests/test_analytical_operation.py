from contextlib import contextmanager, nullcontext
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re

import pytest

from tax_reform_impact_simulator import analytical_operation as operation
from tax_reform_impact_simulator.analytics import project
from tax_reform_impact_simulator.analytics_delta import COMPONENTS, CONTRACTS, MANAGEMENT, SCENARIOS
from tax_reform_impact_simulator.operation_guard import PublicationBusy


SAMPLE = Path(__file__).resolve().parents[1] / "examples/data/management"


@pytest.fixture
def pipeline(tmp_path, fiscal_simulation, monkeypatch):
    for name in ("bridge.csv", "cash.csv"):
        (tmp_path / name).write_bytes((SAMPLE / name).read_bytes())
    published = {}
    sim = fiscal_simulation

    def read(spark, run_id, management):
        assert run_id == sim.run_id
        return project(sim.run | {"status": "COMPLETED", "result_sha256": "a" * 64},
                       sim.summary, sim.detail, sim.trace, management)

    def publish(spark, projection):
        previous = published.setdefault(projection.version_id, projection)
        assert projection == previous
        return previous is not projection

    def invoke(review="", **params):
        return operation.run_analysis(
            tmp_path, None, params.get("lock", lambda **kw: nullcontext()),
            mode="EXECUTE_ANALYSIS" if review else "PREVIEW_ANALYSIS", actor="Operador",
            review_id=review, reason="Teste de premissas", run_id=sim.run_id,
            bridge_path="bridge.csv", cash_path="cash.csv", bi_context=params.get("bi_context"),
        )

    monkeypatch.setattr(operation, "read_projection", read)
    monkeypatch.setattr(operation, "publish_projection", publish)
    return invoke, published


def test_refresh_under_writer_and_independent_retry(pipeline, tmp_path, monkeypatch):
    invoke, published = pipeline
    events = []

    @contextmanager
    def writer(**kwargs):
        events.append("start")
        yield
        events.append("stop")

    def refresh(spark, context, token, run_id, version, *, release):
        assert version in published
        events.append("release" if release else "verify")
        return {"bi_status": "FAILED" if release else "AVAILABLE"}

    monkeypatch.setattr(operation, "refresh_bi", refresh)
    args = {"bi_context": ({}, None), "lock": writer}
    review = invoke(**args)["review_id"]
    assert not events
    first = invoke(review, **args)
    assert first["status"] == "COMPLETED" and first["bi_status"] == "FAILED"
    assert events == ["start", "release", "stop"]
    (tmp_path / "cash.csv").write_bytes(b"invalid")
    assert invoke(review, **args)["status"] == "REJECTED"
    monkeypatch.setattr(operation, "read_projection", lambda *a: pytest.fail("Recalculou"))
    retry = operation.run_analysis(
        tmp_path, None, writer, mode="REFRESH_BI", actor="Operador", reason="Retomar",
        run_id=first["simulation_run_id"], version_id=first["analytical_version_id"],
        bi_context=args["bi_context"],
    )
    assert retry["status"] == "COMPLETED" and retry["bi_status"] == "AVAILABLE"
    assert events == ["start", "release", "stop", "start", "verify", "stop"]


def test_review_and_independent_history(pipeline, tmp_path):
    invoke, published = pipeline
    preview = invoke()
    assert preview["status"] == "READY" and not published
    review = preview["review_id"]
    archive = tmp_path / "fiscal_operation/analytics/reviews" / review
    data = json.loads((archive / "review.json").read_text(encoding="utf-8"))
    source = tmp_path / "cash.csv"
    assert data["inputs"]["hashes"]["cash"] == sha256(source.read_bytes()).hexdigest()
    assert data["actor"] == "Operador"
    first = invoke(review)
    assert not first["analytical_reused"] and invoke(review)["analytical_reused"]
    assert first["status"] == "COMPLETED"
    source.write_bytes(source.read_bytes().replace(b",500,", b",500.00,"))
    assert invoke(review)["status"] == "REVIEW_REQUIRED"
    other = invoke()
    assert invoke(other["review_id"])["analytical_reused"]
    source.write_bytes(source.read_bytes().replace(b",500.00,", b",501,"))
    changed = invoke(invoke()["review_id"])
    assert changed["simulation_run_id"] == first["simulation_run_id"]
    assert changed["analytical_version_id"] != first["analytical_version_id"]
    old, new = published.values()
    assert old.scenarios == new.scenarios and old.documents == new.documents
    assert {r["version_scenario_key"] for r in old.management}.isdisjoint(
        {r["version_scenario_key"] for r in new.management})
    assert [r["total_payment_need"] for r in new.management if r.get("total_payment_need")] == [21994]
    assert (archive / "cash.csv").read_bytes() == (SAMPLE / "cash.csv").read_bytes()


def test_review_gate_and_failure(pipeline, tmp_path, monkeypatch):
    invoke, published = pipeline
    review = invoke()["review_id"]

    def busy(**kwargs):
        raise PublicationBusy("Teste")

    assert invoke(review, lock=busy)["status"] == "BUSY"
    with monkeypatch.context() as patch:
        def fail(*args):
            raise RuntimeError("Interrupção")
        patch.setattr(operation, "publish_projection", fail)
        with pytest.raises(RuntimeError, match="Interrupção"):
            invoke(review)
    assert not published
    assert invoke(review)["status"] == "COMPLETED"
    (tmp_path / "bridge.csv").write_bytes(b"invalido")
    assert invoke()["status"] == "REJECTED"
    assert len(published) == 1


def test_projection_matches_delta_contract(pipeline):
    invoke, published = pipeline
    invoke(invoke()["review_id"])
    projection, = published.values()
    for name, rows in ((SCENARIOS, projection.scenarios), (COMPONENTS, projection.documents),
                       (MANAGEMENT, projection.management)):
        schema = re.findall(r"(\w+) (?:INT|BIGINT|STRING|BOOLEAN|DECIMAL)", CONTRACTS[name])
        assert len(set(schema)) == len(schema)
        assert set(schema) == set().union(*(row.keys() for row in rows))
    assert len(projection.management) == 9 * 13
    assert len(projection.documents) == 9 * 5 * 6
    assert len({r["scenario_key"] for r in projection.scenarios}) == 9
    changed = replace(projection, documents=list(reversed(projection.documents)))
    assert operation._signature({}, projection) == operation._signature({}, changed)
