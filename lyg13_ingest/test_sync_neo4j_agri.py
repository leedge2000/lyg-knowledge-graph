from __future__ import annotations

import pytest

from lyg13_ingest.sync_neo4j_agri import (
    neo4j_label, neo4j_rel_type, node_merge_query, relationship_merge_query,
    stale_node_query, STALE_RELATIONSHIP_QUERY,
)


def test_neo4j_labels_come_from_mapped_entity_type():
    assert neo4j_label("lyg-agri:CropSubject") == "CropSubject"
    assert neo4j_label("lyg:Document") == "Document"
    assert neo4j_label("bad type:with spaces") == "with_spaces"


def test_neo4j_relationship_type_is_mapped_and_injection_safe():
    assert neo4j_rel_type("lyg-agri:derivedFrom") == "DERIVED_FROM"
    assert neo4j_rel_type("lyg:located_in") == "LOCATED_IN"
    assert neo4j_rel_type("lyg-agri:monitoredBy") == "MONITORED_BY"
    with pytest.raises(ValueError, match="未登记"):
        neo4j_rel_type("lyg-agri:madeUp")
    with pytest.raises(ValueError):
        neo4j_rel_type("x`-[r:HACK]-`")


def test_neo4j_update_replaces_properties_and_removes_old_agri_labels():
    query = node_merge_query("lyg-agri:CropSubject")
    assert "SET n = row.properties" in query
    assert "SET n += row.properties" not in query
    assert "SET n.id = row.id" in query
    assert "REMOVE n:Household" in query
    assert "SET n:CropSubject" in query
    assert "Nano" not in query
    rel_query = relationship_merge_query("lyg-agri:derivedFrom")
    assert "SET r = row.properties" in rel_query
    assert "SET r.id = row.id" in rel_query
    assert "agri_sync_run = $run_id" in rel_query


def test_neo4j_stale_cleanup_is_agri_scoped_and_preserves_external_edges():
    assert "r.agri_source='lyg13'" in STALE_RELATIONSHIP_QUERY
    assert "DELETE r" in STALE_RELATIONSHIP_QUERY
    isolated = stale_node_query(False)
    connected = stale_node_query(True)
    assert "NOT (n)--()" in isolated and "DELETE n" in isolated
    assert "DETACH DELETE" not in connected
    assert "SET n.agri_source=NULL" in connected
    assert "REMOVE n:CropSubject" in connected
    assert "Entity" not in connected.split("REMOVE n:", 1)[1].splitlines()[0]


def test_neo4j_pg_scopes_exclude_quarantined_entities_observations_and_their_edges():
    from lyg13_ingest.sync_neo4j_agri import accepted_entity_scope, accepted_relationship_scope
    entity_scope = accepted_entity_scope()
    relationship_scope = accepted_relationship_scope()
    assert "trust_tier<>'quarantine'" in entity_scope
    assert "trust_tier='quarantine'" in relationship_scope
    assert "target_kind'='observation'" in relationship_scope
    assert "source_id" in relationship_scope and "target_id" in relationship_scope


@pytest.mark.integration
def test_neo4j_live_quarantine_cleanup_and_retarget_behavior_isolated():
    import os
    import uuid
    if os.environ.get("LYG13_RUN_INTEGRATION") != "1":
        pytest.skip("set LYG13_RUN_INTEGRATION=1 for isolated live Neo4j behavior")
    from neo4j import GraphDatabase
    from lyg_api.config import settings
    prefix = "lyg-data:agri/test/" + uuid.uuid4().hex
    driver = GraphDatabase.driver(settings.neo4j_uri,
                                  auth=(settings.neo4j_user, settings.neo4j_password))
    try:
        with driver.session() as session:
            runs = [row["run"] for row in session.run("""MATCH (n:Entity)
                WHERE n.agri_source='lyg13' AND n.agri_sync_run IS NOT NULL
                RETURN DISTINCT n.agri_sync_run AS run""")]
            assert len(runs) == 1
            run_id = runs[0]
            assert session.run("""MATCH (n:Entity) WHERE n.agri_source='lyg13'
                AND (n.agri_sync_run IS NULL OR n.agri_sync_run <> $run_id)
                RETURN count(n) AS n""", run_id=run_id).single()["n"] == 0
            assert session.run("""MATCH ()-[r]->() WHERE r.agri_source='lyg13'
                AND (r.agri_sync_run IS NULL OR r.agri_sync_run <> $run_id)
                RETURN count(r) AS n""", run_id=run_id).single()["n"] == 0

            def put_node(name: str, entity_type: str, run: str, properties: dict):
                session.run(node_merge_query(entity_type), rows=[{
                    "id": f"{prefix}/{name}", "entity_type": entity_type, "pref_label": name,
                    "recorded_at": None, "properties": {**properties, "agri_source": "lyg13"}}],
                    run_id=run).consume()

            put_node("a", "lyg:Region", "test-old", {"obsolete": 1})
            session.run("MATCH (n:Entity {id:$id}) SET n:NanoProject", id=prefix + "/a").consume()
            put_node("a", "lyg:Commodity", run_id, {"version": 2})
            for name in ("b", "c"):
                put_node(name, "lyg:Commodity", run_id, {"version": 2})
            put_node("quarantine-isolated", "lyg:Region", "test-old", {"obsolete": 1})
            put_node("quarantine-connected", "lyg:Region", "test-old", {"obsolete": 1})
            session.run(relationship_merge_query("lyg-agri:derivedFrom"), rows=[{
                "id": prefix + "/quarantine-relationship", "source_id": prefix + "/quarantine-isolated",
                "target_id": prefix + "/a", "rel_type": "lyg-agri:derivedFrom",
                "properties": {"obsolete": 1}}], run_id="test-old").consume()
            session.run("""MATCH (n:Entity {id:$id})
                MERGE (x:Entity {id:$nano}) SET x.agri_source='nano',x.source='nano'
                MERGE (x)-[:NANO_EDGE {id:$edge}]->(n)""",
                id=prefix + "/quarantine-connected", nano=prefix + "/nano", edge=prefix + "/nano-edge").consume()
            old_rel = {"id": prefix + "/relationship", "source_id": prefix + "/a",
                       "target_id": prefix + "/b", "rel_type": "lyg-agri:derivedFrom",
                       "properties": {"obsolete": 1}}
            session.run(relationship_merge_query("lyg-agri:derivedFrom"), rows=[old_rel],
                        run_id="test-old").consume()
            session.run(relationship_merge_query("lyg-agri:derivedFrom"), rows=[{
                **old_rel, "target_id": prefix + "/c", "properties": {"version": 2}}],
                run_id=run_id).consume()
            session.run(STALE_RELATIONSHIP_QUERY, run_id=run_id).consume()
            session.run(stale_node_query(False), run_id=run_id).consume()
            session.run(stale_node_query(True), run_id=run_id).consume()

            row = session.run("""MATCH (a:Entity {id:$a})-[r:DERIVED_FROM {id:$id}]->(b)
                RETURN b.id AS target,r.version AS version,r.obsolete AS obsolete""",
                a=prefix + "/a", id=prefix + "/relationship").single()
            assert dict(row) == {"target": prefix + "/c", "version": 2, "obsolete": None}
            row = session.run("MATCH (n:Entity {id:$id}) RETURN labels(n) AS labels,n.obsolete AS old",
                              id=prefix + "/a").single()
            assert "Commodity" in row["labels"] and "Region" not in row["labels"] and row["old"] is None
            assert "NanoProject" in row["labels"]
            assert session.run("MATCH (n {id:$id}) RETURN count(n) AS n",
                               id=prefix + "/quarantine-isolated").single()["n"] == 0
            assert session.run("MATCH ()-[r {id:$id}]->() RETURN count(r) AS n",
                               id=prefix + "/quarantine-relationship").single()["n"] == 0
            row = session.run("""MATCH (x:Entity {id:$nano})-[r:NANO_EDGE]->(n {id:$id})
                RETURN n.agri_source AS agri,n.source AS source,n.status AS status,labels(n) AS labels,x.agri_source AS nano""",
                nano=prefix + "/nano", id=prefix + "/quarantine-connected").single()
            assert row["agri"] is None and row["source"] is None and row["status"] == "deprecated"
            assert "Region" not in row["labels"]
            assert row["nano"] == "nano"
    finally:
        with driver.session() as session:
            session.run("MATCH (n) WHERE n.id STARTS WITH $prefix DETACH DELETE n", prefix=prefix).consume()
        driver.close()


@pytest.mark.integration
def test_lyg13_advisory_lock_makes_second_process_wait():
    import os
    import threading
    import time
    if os.environ.get("LYG13_RUN_INTEGRATION") != "1":
        pytest.skip("set LYG13_RUN_INTEGRATION=1 for real PostgreSQL advisory lock behavior")
    import psycopg
    from lyg_api.config import settings
    from lyg_api.db import acquire_lyg13_advisory_lock, release_lyg13_advisory_lock

    first = psycopg.connect(settings.database_url, autocommit=True)
    observer = psycopg.connect(settings.database_url, autocommit=True)
    started = threading.Event()
    acquired = threading.Event()
    locked = False
    errors = []

    def waiter():
        try:
            with psycopg.connect(settings.database_url, autocommit=True) as second:
                started.set()
                acquire_lyg13_advisory_lock(second)
                acquired.set()
                release_lyg13_advisory_lock(second)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=waiter, daemon=True)
    try:
        acquire_lyg13_advisory_lock(first)
        locked = True
        thread.start()
        assert started.wait(2)
        deadline = time.monotonic() + 5
        waiting = 0
        while time.monotonic() < deadline and not acquired.is_set():
            with observer.cursor() as cur:
                waiting = cur.execute("""SELECT count(*) FROM pg_stat_activity
                    WHERE pid<>pg_backend_pid() AND wait_event='advisory'
                      AND query LIKE '%pg_advisory_lock%'""").fetchone()[0]
            if waiting:
                break
            time.sleep(0.02)
        assert waiting == 1 and not acquired.is_set()
    finally:
        if locked:
            release_lyg13_advisory_lock(first)
        thread.join(5)
        first.close()
        observer.close()
    assert not thread.is_alive() and acquired.is_set() and not errors


@pytest.mark.integration
def test_lyg13_repeatable_read_snapshot_covers_named_cursor_batches():
    import os
    import uuid
    if os.environ.get("LYG13_RUN_INTEGRATION") != "1":
        pytest.skip("set LYG13_RUN_INTEGRATION=1 for real PostgreSQL snapshot behavior")
    import psycopg
    from lyg_api.config import settings
    from lyg13_ingest.sync_neo4j_agri import pg_batches

    entity_id = "lyg-data:agri/test-snapshot/" + uuid.uuid4().hex
    first = psycopg.connect(settings.database_url, autocommit=True)
    writer = psycopg.connect(settings.database_url, autocommit=True)
    try:
        with writer.cursor() as cur:
            cur.execute("""INSERT INTO entities(id,entity_type,pref_label,properties)
                VALUES (%s,'lyg-agri:CropSubject','before','{"agri_source":"lyg13"}')""", (entity_id,))
        with first.transaction():
            with first.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                assert cur.execute("SELECT pref_label FROM entities WHERE id=%s",
                                   (entity_id,)).fetchone()[0] == "before"
            with writer.cursor() as cur:
                cur.execute("UPDATE entities SET pref_label='after' WHERE id=%s", (entity_id,))
            with first.cursor() as cur:
                assert cur.execute("SELECT pref_label FROM entities WHERE id=%s",
                                   (entity_id,)).fetchone()[0] == "before"
            batches = list(pg_batches(first, "SELECT id,pref_label FROM entities WHERE id=%s",
                                      (entity_id,), 10, "lyg13_snapshot_test"))
            assert batches[0][0]["pref_label"] == "before"
        with first.cursor() as cur:
            assert cur.execute("SELECT pref_label FROM entities WHERE id=%s",
                               (entity_id,)).fetchone()[0] == "after"
    finally:
        with writer.cursor() as cur:
            cur.execute("DELETE FROM entities WHERE id=%s", (entity_id,))
        first.close()
        writer.close()
