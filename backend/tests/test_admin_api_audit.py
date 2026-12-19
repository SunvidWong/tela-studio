"""Audit events query endpoint: filters, pagination, scrubbing and scopes."""

from __future__ import annotations

from test_agent_e2e_support import create_series_episode, rest_env

from app.core import events as core_events


def _code(response):
    return response.json().get("code")


def test_audit_events_query_filters_pagination_and_scrubbing(tmp_path):
    with rest_env(tmp_path) as env:
        create_series_episode(env)
        approval = env.post(
            "writer",
            "/approvals",
            json={
                "type": "gpu_export",
                "target": "job_1",
                "payload": {"note": "x"},
            },
        )
        assert approval.status_code == 201, approval.text
        approval_id = approval.json()["id"]
        approved = env.post(
            "admin", f"/approvals/{approval_id}/approve", json={"reason": "ok"}
        )
        assert approved.status_code == 200, approved.text

        key_resp = env.post(
            "admin",
            "/api-keys",
            json={"agent": "audit-agent", "scopes": ["read"], "series": ["s1"]},
        )
        assert key_resp.status_code == 201
        key_doc = key_resp.json()
        plaintext = key_doc["key"]
        assert env.post("admin", f"/api-keys/{key_doc['id']}/revoke").status_code == 200

        with env.app.state.db.write() as db:
            old_cursor = core_events.append(
                db, "legacy.event", "old-target", {"note": "old"}, "s1"
            )
            db.execute(
                "UPDATE event SET created_at='2026-01-01 00:00:00' WHERE cursor=?",
                (old_cursor,),
            )
            downgrade_cursor = core_events.append(
                db,
                "model.downgraded",
                "task-1",
                {
                    "actor": "router",
                    "task": "review.vlm",
                    "provider": "online",
                    "model": "x",
                },
                None,
            )
            voice_cursor = core_events.append(
                db,
                "voice.consent_revoked",
                "voice_1",
                {
                    "voice_id": "voice_1",
                    "revoked_by": "voice",
                    "reason": "test",
                    "api_key": "sk-audit-secret-123456",
                    "token": "tok-audit-secret-123456",
                    "nested": {"password": "pw-secret-123456"},
                },
                None,
            )
            job_cursor = core_events.append(
                db,
                "job.done",
                "job_1",
                {"agent": "writer", "result": {"ok": True}},
                "s1",
            )

        assert env.client.get("/api/v1/audit/events").status_code == 401
        assert env.get("producer_only", "/audit/events").status_code == 403
        assert env.get("voice", "/audit/events").status_code == 403

        full = env.get("reader", "/audit/events")
        assert full.status_code == 200, full.text
        body = full.json()
        assert set(body) >= {"events", "count", "limit", "cursor", "has_more"}
        assert body["count"] == len(body["events"])
        events = body["events"]
        cursors = [event["cursor"] for event in events]
        assert cursors == sorted(cursors) and cursors == list(dict.fromkeys(cursors))
        assert {
            "series.created",
            "episode.created",
            "approval.requested",
            "approval.decided",
            "api_key.created",
            "api_key.revoked",
            "model.downgraded",
            "voice.consent_revoked",
            "job.done",
            "legacy.event",
        } <= {event["type"] for event in events}
        assert env.get("admin", "/audit/events").status_code == 200

        by_cursor = {event["cursor"]: event for event in events}
        assert by_cursor[voice_cursor]["actor"] == "voice"
        assert by_cursor[voice_cursor]["payload"]["api_key"] == "[REDACTED]"
        assert by_cursor[voice_cursor]["payload"]["token"] == "[REDACTED]"
        assert by_cursor[voice_cursor]["payload"]["nested"]["password"] == "[REDACTED]"
        assert by_cursor[downgrade_cursor]["actor"] == "router"
        assert by_cursor[job_cursor]["actor"] == "writer"
        assert by_cursor[job_cursor]["series_id"] == "s1"
        approval_requested = next(
            event for event in events if event["type"] == "approval.requested"
        )
        assert approval_requested["actor"] == "writer"
        approval_decided = next(
            event for event in events if event["type"] == "approval.decided"
        )
        assert approval_decided["actor"] == "admin"
        key_created = next(
            event for event in events if event["type"] == "api_key.created"
        )
        assert key_created["actor"] == "admin"
        assert key_created["payload"]["key_prefix"] == plaintext[:8]
        assert "sk-audit-secret-123456" not in full.text
        assert "tok-audit-secret-123456" not in full.text
        assert "pw-secret-123456" not in full.text
        assert plaintext not in full.text
        assert "key_hash" not in full.text
        for token in env.tokens.values():
            assert token not in full.text

        # type filters: exact and family prefix
        approvals = env.get("reader", "/audit/events", params={"type": "approval"})
        assert approvals.status_code == 200
        approval_types = {event["type"] for event in approvals.json()["events"]}
        assert approval_types == {"approval.requested", "approval.decided"}
        exact = env.get("reader", "/audit/events", params={"type": "approval.requested"})
        assert [event["type"] for event in exact.json()["events"]] == [
            "approval.requested"
        ]
        api_key_events = env.get("reader", "/audit/events", params={"type": "api_key"})
        assert {
            event["type"] for event in api_key_events.json()["events"]
        } == {"api_key.created", "api_key.revoked"}
        none = env.get("reader", "/audit/events", params={"type": "does.not.exist"})
        assert none.status_code == 200 and none.json()["events"] == []

        # actor filters
        writer_events = env.get("reader", "/audit/events", params={"actor": "writer"})
        assert writer_events.status_code == 200
        writer_rows = writer_events.json()["events"]
        assert writer_rows
        assert all(event["actor"] == "writer" for event in writer_rows)
        assert {"approval.requested", "job.done"} <= {
            event["type"] for event in writer_rows
        }
        assert not any(event["type"].startswith("api_key.") for event in writer_rows)
        admin_events = env.get("reader", "/audit/events", params={"actor": "admin"})
        admin_types = {event["type"] for event in admin_events.json()["events"]}
        assert {"approval.decided", "api_key.created", "api_key.revoked"} <= admin_types
        assert env.get(
            "reader", "/audit/events", params={"actor": "nobody"}
        ).json()["events"] == []

        # from/to filters (date-only `to` is inclusive through end of day)
        old_only = env.get(
            "reader",
            "/audit/events",
            params={"from": "2026-01-01", "to": "2026-01-01"},
        )
        assert old_only.status_code == 200
        assert [event["cursor"] for event in old_only.json()["events"]] == [old_cursor]
        recent_only = env.get(
            "reader", "/audit/events", params={"from": "2026-12-19 00:00:00"}
        )
        assert recent_only.status_code == 200
        assert all(
            event["cursor"] != old_cursor for event in recent_only.json()["events"]
        )
        assert env.get(
            "reader", "/audit/events", params={"from": "2030-01-01"}
        ).json()["events"] == []
        assert env.get(
            "reader", "/audit/events", params={"to": "2025-12-31"}
        ).json()["events"] == []
        assert env.get(
            "reader", "/audit/events", params={"from": "not-a-date"}
        ).status_code == 422
        reversed_range = env.get(
            "reader",
            "/audit/events",
            params={"from": "2026-12-20", "to": "2026-01-01"},
        )
        assert reversed_range.status_code == 422
        assert _code(reversed_range) == "invalid_input"
        assert env.get(
            "reader", "/audit/events", params={"limit": 0}
        ).status_code == 422
        assert env.get(
            "reader", "/audit/events", params={"limit": 501}
        ).status_code == 422
        assert env.get(
            "reader", "/audit/events", params={"after": -1}
        ).status_code == 422

        # series filter
        s1_events = env.get("reader", "/audit/events", params={"series": "s1"})
        assert s1_events.status_code == 200
        assert s1_events.json()["events"]
        assert all(
            event["series_id"] == "s1" for event in s1_events.json()["events"]
        )
        assert any(
            event["cursor"] == job_cursor for event in s1_events.json()["events"]
        )

        # limit + after cursor pagination
        first = env.get("reader", "/audit/events", params={"limit": 2})
        assert first.status_code == 200
        first_body = first.json()
        assert len(first_body["events"]) == 2
        assert first_body["has_more"] is True
        collected: list[int] = [event["cursor"] for event in first_body["events"]]
        cursor = first_body["cursor"]
        assert cursor == collected[-1]
        for _ in range(50):
            page = env.get(
                "reader",
                "/audit/events",
                params={"limit": 2, "after": cursor},
            )
            assert page.status_code == 200
            page_body = page.json()
            if not page_body["events"]:
                assert page_body["has_more"] is False
                break
            page_cursors = [event["cursor"] for event in page_body["events"]]
            assert min(page_cursors) > cursor
            collected.extend(page_cursors)
            cursor = page_body["cursor"]
            if not page_body["has_more"]:
                break
        assert collected == sorted(collected)
        assert collected == cursors
