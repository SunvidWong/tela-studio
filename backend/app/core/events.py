import json
import time

from .errors import Error

RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 1


def append(db, kind, target, payload, series_id=None):
    return db.execute(
        "INSERT INTO event(type,target,payload_json,series_id) VALUES(?,?,?,?)",
        (kind, target, json.dumps(payload), series_id),
    ).lastrowid


def cleanup(db, retention_days=None):
    days = RETENTION_DAYS if retention_days is None else retention_days
    if isinstance(days, bool) or not isinstance(days, int) or days < MIN_RETENTION_DAYS:
        raise ValueError("retention_days must be an integer >= 1")
    return db.execute(
        "DELETE FROM event WHERE created_at<datetime('now',?)",
        (f"-{days} days",),
    ).rowcount


def wait_for_event(database, since, timeout=25, series=None):
    deadline = time.monotonic() + min(timeout, 25)
    while True:
        with database.connect() as db:
            floor = db.execute(
                "SELECT COALESCE(min(cursor)-1,(SELECT seq FROM sqlite_sequence WHERE name='event'),0) FROM event"
            ).fetchone()[0]
            if since < floor:
                raise Error("cursor_expired", 410)
            rows = db.execute(
                "SELECT * FROM event WHERE cursor>? AND (? IS NULL OR series_id IN (SELECT value FROM json_each(?))) ORDER BY cursor LIMIT 100",
                (since, series, series),
            ).fetchall()
        remaining = deadline - time.monotonic()
        if rows or remaining <= 0:
            items = [dict(row) for row in rows]
            for item in items:
                item["payload"] = json.loads(item.pop("payload_json"))
            return {
                "since": since,
                "cursor": rows[-1]["cursor"] if rows else since,
                "events": items,
            }
        time.sleep(min(0.1, remaining))
