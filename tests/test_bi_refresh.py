from uuid import uuid4

import pytest

from tax_reform_impact_simulator import bi_refresh as bi


@pytest.mark.parametrize(("failure", "stage"), [
    ("source", "BINDING"), ("foreign_access", "BINDING"), ("fallback_access", "BINDING"), ("refresh", "REFRESH"), ("counts", "DAX"),
    ("dax", "DAX"), ("invalid", "DAX"), ("zero", "DAX"), ("duplicate", "DAX"), ("missing", "DAX"), ("", "VALIDATED"),
])
def test_refresh_transaction_and_validation(monkeypatch, failure, stage):
    workspace, lake, request_id, model = (str(uuid4()) for _ in range(4))
    context = {"currentWorkspaceId": workspace, "defaultLakehouseId": lake}
    expected = {"scenario_count": 9, "component_count": 270, "management_count": 117}
    monkeypatch.setattr(bi.bi_publication, "verify", lambda *args: expected)
    monkeypatch.setattr(bi, "sleep", lambda seconds: None)
    monkeypatch.setattr(bi, "_expected", lambda *args: {"case": (10, None, None, 50, 0)})
    posted = []

    def request(token, url, body=None):
        if url.endswith("/datasets"):
            return {}, {"value": [{"id": model, "name": "impact_model"}]}
        assert model in url
        if url.endswith("/refreshes"):
            assert body["commitMode"] == "transactional"
            posted.append(body)
            return {"Location": url + "/" + request_id}, {}
        if "/refreshes?" in url:
            status = "Failed" if failure == "refresh" else "Completed"
            return {}, {"value": [{"requestId": "other", "status": "Completed"},
                                  {"requestId": request_id, "status": status}]}
        assert url.endswith("/executeQueries")
        if "TABLETRAITS()" in body["queries"][0]["query"]:
            source = "other" if failure == "source" else lake
            rows = [{"[TableName]": name, "[StorageMode]": "DirectLake", "[DirectLakeFallbackInfo]": None,
                     "[DirectLakeUri]": f"/{workspace}/{source}/Tables/gold/{table}/"}
                    for name, table in bi.TABLES.items()]
            access = next(row for row in rows if row["[TableName]"] == "Access")
            if failure == "foreign_access":
                access["[DirectLakeUri]"] = access["[DirectLakeUri]"].replace(lake, "other")
            if failure == "fallback_access":
                access["[DirectLakeFallbackInfo]"] = "unsupported"
        elif failure == "dax":
            return {}, {"results": [{"error": "sensitive"}]}
        elif "SUMMARIZECOLUMNS" in body["queries"][0]["query"]:
            rows = [{"Scenarios[scenario_key]": "case", "[integrity]": failure != "invalid",
                     "[credit]": 10, "[balance]": 0 if failure == "zero" else None,
                     "[net]": None, "[result]": 50, "[cash]": 0}]
            if failure == "duplicate":
                rows *= 2
            if failure == "missing":
                rows.clear()
        else:
            rows = [{f"[{k}]": v for k, v in expected.items()} | {"[publication_count]": int(failure != "counts")}]
        return {}, {"results": [{"tables": [{"rows": rows}]}]}

    monkeypatch.setattr(bi, "_request", request)
    result = bi.refresh_bi(None, context, None, "a" * 64, "b" * 64, release=False)
    assert result["bi_status"] == ("FAILED" if failure else "AVAILABLE")
    assert result["bi_stage"] == stage
    if stage == "DAX":
        assert result["bi_reason"] == "MODEL_NOT_RECONCILED"
        assert result["bi_refresh_id"] == request_id
    assert "sensitive" not in str(result)
    assert len(posted) == int(stage != "BINDING")
