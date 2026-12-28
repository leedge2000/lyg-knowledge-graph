import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from lyg_api import api
from lyg_api.search import SearchRequest, run_search


def request():
    return SimpleNamespace(state=SimpleNamespace(started=time.perf_counter(), request_id="test"))


class RecordingDatabase:
    def __init__(self):
        self.queries = []

    def fetch_all(self, sql, params=None):
        self.queries.append(sql)
        return []

    def fetch_one(self, sql, params=None):
        self.queries.append(sql)
        return {"n": 0}


def test_accepted_sql_uses_null_safe_correlated_predicates():
    from lyg_api.db import accepted_provenance_condition, accepted_relationship_condition
    relationship = accepted_relationship_condition("r")
    assert "NOT IN" not in relationship
    assert relationship.count("NOT EXISTS") == 3
    assert "rq.payload->>'target_id'=r.source_id" in relationship
    assert "rq.payload->>'target_id'=r.target_id" in relationship
    assert "p.activity_id IS DISTINCT FROM 'agri-lyg13-import'" in accepted_provenance_condition("p")


def test_entity_list_and_quarantine_detail_apply_accepted_filter(monkeypatch):
    db = RecordingDatabase()
    monkeypatch.setattr(api, "database", db)
    result = api.list_entities(request())
    assert result["data"]["total"] == 0
    assert all("trust_tier<>'quarantine'" in sql for sql in db.queries)

    class QuarantineDatabase:
        def fetch_one(self, sql, params=None):
            if "trust_tier<>'quarantine'" in sql:
                return None
            return {"id": "quarantine", "entity_type": "lyg:Commodity"}

        def fetch_all(self, sql, params=None):
            return [{"activity_id": "agri-lyg13-import"}]

    monkeypatch.setattr(api, "database", QuarantineDatabase())
    with pytest.raises(HTTPException) as exc:
        api.get_entity("quarantine", request())
    assert exc.value.status_code == 404


def test_indicator_counts_and_series_exclude_pending_quarantine_observations(monkeypatch):
    db = RecordingDatabase()
    monkeypatch.setattr(api, "database", db)
    api.list_indicators(request())
    with pytest.raises(HTTPException) as exc:
        api.indicator_series("seed_use", request())
    assert exc.value.status_code == 404
    assert len(db.queries) == 2
    for sql in db.queries:
        assert "lyg13-quarantine:" in sql
        assert "target_kind" in sql and "target_id" in sql


def test_meta_stats_uses_accepted_total_and_reports_real_quarantine_counts(monkeypatch):
    class StatsDatabase:
        def table_counts(self, tables):
            return {"entities": 10, "observations": 20, "relationships": 5, "prov_records": 100}

        def quarantine_counts(self):
            return {"entities": 2, "observations": 3, "provenance": 5, "relationships": 1}

    class Graph:
        def stats(self):
            return {"nodes": 10, "relationships": 5, "labels": ["Entity"]}

    monkeypatch.setattr(api, "database", StatsDatabase())
    monkeypatch.setattr(api, "graph", Graph())
    data = api.stats(request())["data"]
    assert data["total_rows"] == 135
    assert data["quarantine"] == {"entities": 2, "observations": 3,
                                  "provenance": 5, "relationships": 1}


def test_search_related_entities_cannot_include_quarantine():
    class SearchDatabase:
        def __init__(self):
            self.queries = []

        def fetch_all(self, sql, params=None):
            self.queries.append(sql)
            if "FROM clauses" in sql:
                return [{"id": "clause-1", "clause_no": "1", "clause_text": "水稻",
                         "clause_type": "policy", "document_id": "doc-1",
                         "document_title": "政策"}]
            if "trust_tier<>'quarantine'" in sql:
                return []
            return [{"source_id": "clause-1", "pref_label": "隔离实体"}]

    result = run_search(SearchDatabase(), SearchRequest(query="水稻"))
    assert result["items"][0]["entity"]["related_entities"] == []


def test_entity_resolution_candidates_exclude_quarantine(monkeypatch):
    from lyg_api import entity_resolution
    accepted = {"id": "accepted", "entity_type": "lyg:Commodity", "pref_label": "水稻",
                "status": "active", "recorded_at": None}
    quarantine = {"id": "quarantine", "entity_type": "lyg:Commodity", "pref_label": "水稻",
                  "status": "active", "recorded_at": None}

    class Cursor:
        def execute(self, sql, params=None):
            self.sql = sql

        def fetchall(self):
            return [accepted] if "trust_tier<>'quarantine'" in self.sql else [accepted, quarantine]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    class Connection:
        def cursor(self):
            return Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    monkeypatch.setattr(entity_resolution.psycopg, "connect", lambda *args, **kwargs: Connection())
    assert entity_resolution.find_candidates("postgresql://test") == []


@pytest.mark.integration
def test_real_pg_null_review_target_and_null_activity_remain_accepted(monkeypatch):
    import json
    import os
    import uuid
    import psycopg
    from fastapi.testclient import TestClient
    from lyg_api.config import settings
    from lyg_api.db import Database, accepted_relationship_condition

    if os.environ.get("LYG13_RUN_INTEGRATION") != "1":
        pytest.skip("set LYG13_RUN_INTEGRATION=1 for real PostgreSQL NULL behavior")
    suffix = uuid.uuid4().hex
    entity_a = f"lyg-data:agri/test-null/{suffix}/a"
    entity_b = f"lyg-data:agri/test-null/{suffix}/b"
    relationship_id = f"lyg-data:agri/test-null/{suffix}/relationship"
    review_id = f"lyg13-quarantine:null-{suffix}"
    conn = psycopg.connect(settings.database_url)
    real_db = None
    previous_override = api.app.dependency_overrides.get(api.require_api_key)
    try:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO entities(id,entity_type,pref_label,properties)
                VALUES (%s,'lyg-agri:CropSubject','null-a','{"agri_source":"lyg13"}'),
                       (%s,'lyg-agri:CropSubject','null-b','{"agri_source":"lyg13"}')""",
                        (entity_a, entity_b))
            cur.execute("""INSERT INTO relationships(id,source_id,target_id,rel_type,properties)
                VALUES (%s,%s,%s,'lyg-agri:derivedFrom','{"agri_source":"lyg13"}')""",
                        (relationship_id, entity_a, entity_b))
            cur.execute("""INSERT INTO review_queue(id,entity_type,payload,reason,status)
                VALUES (%s,'observation',%s::jsonb,'null-target','pending')""",
                        (review_id, json.dumps({"target_kind": "observation", "target_id": None})))
            cur.execute("""INSERT INTO prov_records(entity_id,activity_id,rule_version,output_raw)
                VALUES (%s,NULL,'null-test','{}')""", (entity_a,))
        conn.commit()
        real_db = Database(settings.database_url)
        real_db.open()
        row = real_db.fetch_one(f"""SELECT count(*) AS n FROM relationships r
            WHERE r.id=%s AND {accepted_relationship_condition('r')}""", (relationship_id,))
        assert row["n"] == 1
        monkeypatch.setattr(api, "database", real_db)
        api.app.dependency_overrides[api.require_api_key] = lambda: None
        response = TestClient(api.app).get(f"/api/v1/entities/{entity_a}")
        assert response.status_code == 200
        assert response.json()["data"]["provenance"][0]["activity_id"] is None
    finally:
        if real_db is not None:
            real_db.close()
        if previous_override is None:
            api.app.dependency_overrides.pop(api.require_api_key, None)
        else:
            api.app.dependency_overrides[api.require_api_key] = previous_override
        with conn.cursor() as cur:
            cur.execute("DELETE FROM review_queue WHERE id=%s", (review_id,))
            cur.execute("DELETE FROM prov_records WHERE entity_id=%s AND rule_version='null-test'", (entity_a,))
            cur.execute("DELETE FROM relationships WHERE id=%s", (relationship_id,))
            cur.execute("DELETE FROM entities WHERE id=ANY(%s)", ([entity_a, entity_b],))
        conn.commit()
        conn.close()
