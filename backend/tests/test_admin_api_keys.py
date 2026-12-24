"""Admin API key lifecycle and agent connection endpoints."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from test_agent_e2e_support import ROLE_SPECS, rest_env

from app.admin_api.keys import connection_views, iso_utc_from_epoch, serialize_key
from app.admin_api.migrations import apply as apply_admin_migrations
from app.core.auth import key_hash
from app.core.db import Database


def _code(response):
    return response.json().get("code")


def _assert_iso_utc(value):
    assert isinstance(value, str)
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo == UTC
    assert value.endswith("+00:00")


def test_last_used_at_serialization_is_iso_utc():
    assert iso_utc_from_epoch(None) is None
    assert iso_utc_from_epoch(1700000000.0) == "2023-11-14T22:13:20+00:00"
    assert iso_utc_from_epoch("1700000000") == "2023-11-14T22:13:20+00:00"
    assert iso_utc_from_epoch("2026-12-19T09:55:00+00:00") == "2026-12-19T09:55:00+00:00"
    assert iso_utc_from_epoch("not-a-time") == "not-a-time"
    view = serialize_key(
        {
            "id": "key_1",
            "key_hash": "secret-hash",
            "agent_name": "agent",
            "scopes": "[\"read\"]",
            "series_scope": None,
            "rate_limit": 60,
            "daily_write_limit": 1000,
            "last_used_at": 1700000000.0,
            "status": "active",
            "key_prefix": "abcd1234",
            "name": None,
            "created_at": "2026-12-19T09:55:00+00:00",
            "created_by": "admin",
            "revoked_at": None,
            "revoked_by": None,
        }
    )
    assert view["last_used_at"] == "2023-11-14T22:13:20+00:00"
    assert "secret-hash" not in json.dumps(view)


def test_api_key_create_list_scopes_revoke_and_no_secret_leak(tmp_path):
    with rest_env(tmp_path) as env:
        # auth: admin only; missing token 401; non-admin 403.
        assert env.client.get("/api/v1/api-keys").status_code == 401
        for role in ("writer", "reader", "models", "reviewer", "producer_only"):
            response = env.get(role, "/api-keys")
            assert response.status_code == 403, role
            assert _code(response) == "forbidden"
            assert env.post(
                role,
                "/api-keys",
                json={"agent": "x", "scopes": ["read"]},
            ).status_code == 403

        # seed series for scope checks
        assert env.post(
            "writer",
            "/series",
            json={"id": "s1", "name": "One", "characters": ["ollie"], "segment_count": 1},
        ).status_code == 201
        assert env.post(
            "other",
            "/series",
            json={"id": "s2", "name": "Two", "characters": ["ollie"], "segment_count": 1},
        ).status_code == 201

        listed = env.get("admin", "/api-keys")
        assert listed.status_code == 200
        initial = listed.json()
        assert isinstance(initial, list) and len(initial) == len(ROLE_SPECS)
        for item in initial:
            assert "key_hash" not in item and "key" not in item
            assert set(item) >= {
                "id",
                "name",
                "agent",
                "scopes",
                "series_scope",
                "rate_limit",
                "daily_write_limit",
                "last_used_at",
                "status",
                "key_prefix",
                "key_hint",
            }
        for token in env.tokens.values():
            assert token not in listed.text

        created = env.post(
            "admin",
            "/api-keys",
            json={
                "name": "Agent A Key",
                "agent": "agent-a",
                "scopes": ["read", "produce", "read"],
                "series": ["s1"],
                "rate_limit": 120,
                "daily_write_limit": 50,
            },
        )
        assert created.status_code == 201, created.text
        doc = created.json()
        plaintext = doc["key"]
        assert doc["token"] == plaintext
        assert len(plaintext) >= 32
        assert doc["id"]
        assert doc["name"] == "Agent A Key"
        assert doc["agent"] == "agent-a"
        assert doc["scopes"] == ["read", "produce"]
        assert doc["series_scope"] == ["s1"]
        assert doc["rate_limit"] == 120
        assert doc["daily_write_limit"] == 50
        assert doc["status"] == "active"
        assert doc["key_prefix"] == plaintext[:8]
        assert doc["key_hint"].startswith(plaintext[:8])
        assert "key_hash" not in doc
        assert key_hash(plaintext) not in created.text

        # storage: only sha256 hash + prefix; never plaintext.
        with env.app.state.db.connect() as db:
            row = db.execute(
                "SELECT * FROM api_key WHERE id=?", (doc["id"],)
            ).fetchone()
        assert row is not None
        data = dict(row)
        assert data["key_hash"] == key_hash(plaintext)
        assert data["key_hash"] != plaintext
        assert data["key_prefix"] == plaintext[:8]
        assert plaintext not in json.dumps(data, default=str)

        # the new token works and respects its scopes + series restriction.
        headers = {"Authorization": "Bearer " + plaintext}
        series = env.client.get("/api/v1/series", headers=headers)
        assert series.status_code == 200
        assert [item["id"] for item in series.json()] == ["s1"]
        assert env.client.get("/api/v1/series/s1", headers=headers).status_code == 200
        assert env.client.get("/api/v1/series/s2", headers=headers).status_code == 403
        # no models scope
        assert env.client.post("/api/v1/providers/fake/test", headers=headers).status_code == 403

        # list masks the token and shows usage metadata.
        listed_after = env.get("admin", "/api-keys")
        assert listed_after.status_code == 200
        view = next(item for item in listed_after.json() if item["id"] == doc["id"])
        assert view["status"] == "active"
        assert view["last_used_at"] is not None
        _assert_iso_utc(view["last_used_at"])
        assert datetime.fromisoformat(view["last_used_at"]) <= datetime.now(UTC)
        assert view["key_prefix"] == plaintext[:8]
        assert plaintext not in listed_after.text
        assert key_hash(plaintext) not in listed_after.text
        assert "key_hash" not in listed_after.text
        for token in env.tokens.values():
            assert token not in listed_after.text

        # validation / admin guards on create
        assert env.post(
            "admin", "/api-keys", json={"agent": "x", "scopes": ["bogus"]}
        ).status_code == 422
        assert env.post(
            "admin", "/api-keys", json={"agent": "x", "scopes": []}
        ).status_code == 422
        assert env.post(
            "admin", "/api-keys", json={"agent": "x", "scopes": ["read"], "series": "s1"}
        ).status_code == 422
        assert env.post(
            "admin",
            "/api-keys",
            json={"agent": "x", "scopes": ["read"], "bogus": True},
        ).status_code == 422
        assert env.client.post("/api/v1/api-keys", json={"agent": "x", "scopes": ["read"]}).status_code == 401

        # revoke: token stops working, status recorded, no secrets returned.
        revoked = env.post("admin", f"/api-keys/{doc['id']}/revoke")
        assert revoked.status_code == 200, revoked.text
        revoke_doc = revoked.json()
        assert revoke_doc["status"] == "revoked"
        assert revoke_doc["revoked_by"] == "admin"
        assert revoke_doc["revoked_at"]
        assert plaintext not in revoked.text
        assert key_hash(plaintext) not in revoked.text
        assert env.client.get("/api/v1/series", headers=headers).status_code == 401
        again = env.post("admin", f"/api-keys/{doc['id']}/revoke")
        assert again.status_code == 200
        assert again.json()["status"] == "revoked"
        assert again.json()["revoked_at"] == revoke_doc["revoked_at"]
        missing = env.post("admin", "/api-keys/key_missing/revoke")
        assert missing.status_code == 404 and _code(missing) == "not_found"

        # DELETE also revokes without deleting audit history.
        second = env.post(
            "admin",
            "/api-keys",
            json={"agent": "agent-c", "scopes": ["read"], "series_scope": ["s1"]},
        )
        assert second.status_code == 201
        second_doc = second.json()
        deleted = env.client.delete(
            "/api/v1/api-keys/" + second_doc["id"], headers=env.h("admin")
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["status"] == "revoked"
        assert second_doc["key"] not in deleted.text
        assert env.client.get(
            "/api/v1/series",
            headers={"Authorization": "Bearer " + second_doc["key"]},
        ).status_code == 401
        assert env.client.delete(
            "/api/v1/api-keys/key_missing", headers=env.h("admin")
        ).status_code == 404

        # status/agent filters
        revoked_only = env.get("admin", "/api-keys", params={"status": "revoked"})
        assert revoked_only.status_code == 200
        assert {item["id"] for item in revoked_only.json()} == {
            doc["id"],
            second_doc["id"],
        }
        by_agent = env.get("admin", "/api-keys", params={"agent": "agent-a"})
        assert [item["id"] for item in by_agent.json()] == [doc["id"]]

        # audit events recorded without token/key_hash material.
        audit = env.get("reader", "/audit/events", params={"type": "api_key"})
        assert audit.status_code == 200, audit.text
        types = [event["type"] for event in audit.json()["events"]]
        assert "api_key.created" in types and "api_key.revoked" in types
        assert all(event["actor"] == "admin" for event in audit.json()["events"])
        assert plaintext not in audit.text
        assert second_doc["key"] not in audit.text
        assert key_hash(plaintext) not in audit.text

        # migration helper is idempotent
        with env.app.state.db.write() as db:
            apply_admin_migrations(db)
            apply_admin_migrations(db)


def test_admin_local_only_and_agents_connections(tmp_path):
    with rest_env(tmp_path) as env:
        reader_conn = env.get("reader", "/agents/connections")
        assert reader_conn.status_code == 200, reader_conn.text
        connections = reader_conn.json()
        assert isinstance(connections, list)
        assert len(connections) == len(ROLE_SPECS)
        fields = {
            "id",
            "agent",
            "name",
            "scopes",
            "series_scope",
            "status",
            "last_used_at",
            "key_prefix",
            "key_hint",
        }
        for item in connections:
            assert fields <= set(item)
            assert "key" not in item and "key_hash" not in item
        writer_view = next(item for item in connections if item["agent"] == "writer")
        assert writer_view["scopes"] == ["produce", "read"]
        assert writer_view["series_scope"] == ["s1"]
        assert writer_view["status"] == "active"
        assert writer_view["last_used_at"] is None
        assert env.get("writer", "/agents/connections").status_code == 200
        writer_used = next(
            item
            for item in env.get("reader", "/agents/connections").json()
            if item["agent"] == "writer"
        )
        assert writer_used["last_used_at"] is not None
        _assert_iso_utc(writer_used["last_used_at"])
        for token in env.tokens.values():
            assert token not in reader_conn.text
        assert "key_hash" not in reader_conn.text

        assert env.get("admin", "/agents/connections").status_code == 200
        assert env.get("writer", "/agents/connections").status_code == 200
        producer = env.get("producer_only", "/agents/connections")
        assert producer.status_code == 403 and _code(producer) == "forbidden"
        assert env.get("voice", "/agents/connections").status_code == 403
        assert env.client.get("/api/v1/agents/connections").status_code == 401

        created = env.post(
            "admin",
            "/api-keys",
            json={
                "name": "New Agent",
                "agent": "new-agent",
                "scopes": ["read", "produce", "models"],
                "series": ["s1"],
                "rate_limit": 30,
                "daily_write_limit": 10,
            },
        )
        assert created.status_code == 201
        new_doc = created.json()
        after = env.get("reader", "/agents/connections").json()
        new_view = next(item for item in after if item["id"] == new_doc["id"])
        assert new_view["agent"] == "new-agent"
        assert new_view["name"] == "New Agent"
        assert new_view["scopes"] == ["read", "produce", "models"]
        assert new_view["series_scope"] == ["s1"]
        assert new_view["status"] == "active"
        assert new_view["last_used_at"] is None
        assert new_view["key_prefix"] == new_doc["key"][:8]
        assert new_doc["key"] not in json.dumps(after)
        assert key_hash(new_doc["key"]) not in json.dumps(after)

        # admin token from a non-loopback address is rejected on admin routes,
        # while ordinary read tokens still work.
        with rest_env(tmp_path / "lan", client_host=("192.168.1.55", 50123)) as lan:
            lan_keys = lan.get("admin", "/api-keys")
            assert lan_keys.status_code == 403 and _code(lan_keys) == "forbidden"
            assert lan.post(
                "admin", "/api-keys", json={"agent": "x", "scopes": ["read"]}
            ).status_code == 403
            assert lan.get("reader", "/agents/connections").status_code == 200
            assert lan.get("reader", "/audit/events").status_code == 200
            # admin token is rejected even on read-or-admin routes from LAN.
            assert lan.get("admin", "/agents/connections").status_code == 403
            assert lan.get("admin", "/audit/events").status_code == 403

    # empty api_key table -> empty connections list
    empty = Database(tmp_path / "empty-connections.db")
    empty.init()
    with empty.write() as db:
        apply_admin_migrations(db)
        assert connection_views(db) == []
