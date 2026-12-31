"""Scheduled flow runs: the cron engine, the scheduler tick, and the
schedule fields on the graph API.

Semantics under test: standard 5-field cron with the day-of-month /
day-of-week OR rule; a due slot fires exactly once (missed slots while the
studio was down catch up with a single fire, never a burst); a flow that
is already running skips its slot.
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test"))

from app import config, db, nodes  # noqa: E402

GOOD = [
    {"kind": "start", "params": {}},
    {"kind": "prompt", "params": {"text": "a fox in snow"}},
    {"kind": "generate", "params": {"length": 49}},
    {"kind": "output", "params": {}},
]

UTC = timezone.utc


def dt(y, mo, d, h=0, mi=0, sec=0):
    return datetime(y, mo, d, h, mi, sec, tzinfo=UTC)


# ---------------------------------------------------------------- cron engine

def test_next_run_daily_and_strictly_after():
    assert nodes.next_run("0 9 * * *", dt(2026, 1, 5, 8, 0)) == dt(2026, 1, 5, 9, 0)
    assert nodes.next_run("0 9 * * *", dt(2026, 1, 5, 9, 0)) == dt(2026, 1, 6, 9, 0)


def test_next_run_weekdays_skip_weekend():
    # Fri 2026-01-09 10:00 -> Mon 2026-01-12 09:00
    assert nodes.next_run("0 9 * * 1-5", dt(2026, 1, 9, 10, 0)) == dt(2026, 1, 12, 9, 0)


def test_next_run_steps_and_ranges():
    assert nodes.next_run("*/15 * * * *", dt(2026, 1, 5, 12, 7)) == dt(2026, 1, 5, 12, 15)
    assert nodes.next_run("0 9-17/2 * * *", dt(2026, 1, 5, 10, 0)) == dt(2026, 1, 5, 11, 0)
    assert nodes.next_run("0 0 1,15 * *", dt(2026, 1, 10)) == dt(2026, 1, 15)


def test_day_of_month_or_day_of_week_rule():
    # Both restricted -> EITHER matches: "the 1st OR any Monday".
    assert nodes.next_run("0 0 1 * 1", dt(2026, 1, 5, 0, 0)) == dt(2026, 1, 12, 0, 0)   # Monday
    assert nodes.next_run("0 0 1 * 1", dt(2026, 1, 31, 0, 0)) == dt(2026, 2, 1, 0, 0)   # the 1st (Sunday)
    # Only dom restricted -> the 1st only.
    assert nodes.next_run("0 0 1 * *", dt(2026, 1, 5)) == dt(2026, 2, 1)
    # dow 7 == Sunday.
    assert nodes.next_run("0 0 * * 7", dt(2026, 1, 3, 0, 0)) == dt(2026, 1, 4, 0, 0)


def test_next_run_leap_day_and_impossible():
    assert nodes.next_run("0 12 29 2 *", dt(2025, 3, 1)) == dt(2028, 2, 29, 12, 0)
    assert nodes.next_run("0 0 30 2 *", dt(2026, 1, 1)) is None  # Feb 30 never happens


@pytest.mark.parametrize("expr", [
    "", "0 9 * *", "0 9 * * * *", "61 * * * *", "* 24 * * *", "* * 0 * *",
    "* * * 13 *", "* * * * 8", "a b c d e", "*/0 * * * *", "5-1 * * * *", "1,,2 * * * *",
])
def test_parse_cron_rejects_invalid(expr):
    assert nodes.parse_cron(expr) is None
    assert nodes.next_run(expr, dt(2026, 1, 1)) is None


def test_cron_matches_agrees_with_next_run():
    parsed = nodes.parse_cron("30 8 * * 1")
    assert nodes.cron_matches(parsed, dt(2026, 1, 5, 8, 30))       # Monday
    assert not nodes.cron_matches(parsed, dt(2026, 1, 6, 8, 30))   # Tuesday
    assert not nodes.cron_matches(parsed, dt(2026, 1, 5, 8, 31))


# ---------------------------------------------------------------- scheduler tick

@pytest.fixture()
def tmpdb(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "nodes-sched.db")
    return tmp_path


def _save_sched(cron="* * * * *", enabled=True, last=None):
    g = db.save_graph("t1", "sched flow", GOOD, schedule_cron=cron,
                      schedule_enabled=enabled)
    if last:
        db.mark_schedule_fired(g["id"], last)
    return db.get_graph(g["id"], "t1")  # fresh row: includes schedule_last_run_at


def _fake_start(calls):
    def fake(instance_id, graph_id, blocks):
        calls.append((instance_id, graph_id))
        return db.create_run(instance_id, graph_id)
    return fake


def test_tick_fires_due_graph_exactly_once(tmpdb, monkeypatch):
    now = dt(2026, 1, 5, 12, 0, 30)
    g = _save_sched(last=(now - timedelta(minutes=5)).isoformat())
    calls = []
    run_ids = []

    def fake_start(instance_id, graph_id, blocks):
        calls.append((instance_id, graph_id))
        row = db.create_run(instance_id, graph_id)
        run_ids.append(row["id"])
        return row

    monkeypatch.setattr(nodes, "start_run", fake_start)
    assert nodes.tick_schedules(now) == [g["id"]]
    assert calls == [("t1", g["id"])]
    # Same instant again: the marker advanced to `now`, so the many missed
    # minute-slots do NOT burst-fire — exactly one catch-up run happened.
    assert nodes.tick_schedules(now) == []
    assert len(calls) == 1
    # While that run is still going, the next slot is skipped (no overlap)...
    assert nodes.tick_schedules(now + timedelta(minutes=1)) == []
    # ...and once it finishes, the following slot fires normally.
    db.update_run(run_ids[0], status="succeeded")
    assert nodes.tick_schedules(now + timedelta(minutes=2)) == [g["id"]]


def test_tick_skips_when_run_already_in_flight(tmpdb, monkeypatch):
    now = dt(2026, 1, 5, 12, 0, 30)
    g = _save_sched(last=(now - timedelta(minutes=5)).isoformat())
    db.create_run("t1", g["id"])  # a run is already going (status=running)
    calls = []
    monkeypatch.setattr(nodes, "start_run", _fake_start(calls))
    assert nodes.tick_schedules(now) == []
    assert calls == []
    saved = db.get_graph(g["id"], "t1")
    assert saved["schedule_last_run_at"] == now.isoformat()  # slot consumed, not queued


def test_tick_ignores_disabled_invalid_and_not_due(tmpdb, monkeypatch):
    now = dt(2026, 1, 5, 12, 0, 30)
    _save_sched(enabled=False, last=(now - timedelta(days=1)).isoformat())
    _save_sched(cron="bogus", last=(now - timedelta(days=1)).isoformat())  # defensive: invalid stored cron
    _save_sched(cron="0 9 * * *", last=now.isoformat())                    # next slot tomorrow
    calls = []
    monkeypatch.setattr(nodes, "start_run", _fake_start(calls))
    assert nodes.tick_schedules(now) == []
    assert calls == []


def test_next_run_for_graph_display():
    g = _save_sched(cron="0 9 * * *", enabled=True, last=dt(2026, 1, 5, 9, 0).isoformat())
    assert nodes.next_run_for_graph(g, now=dt(2026, 1, 5, 10, 0)) == dt(2026, 1, 6, 9, 0).isoformat()
    off = _save_sched(cron="0 9 * * *", enabled=False)
    assert nodes.next_run_for_graph(off, now=dt(2026, 1, 5, 10, 0)) is None


# ---------------------------------------------------------------- API

def test_graph_api_schedule_roundtrip_and_validation():
    from fastapi.testclient import TestClient
    from app import main

    client = TestClient(main.app)
    gid = None
    try:
        bad = client.post("/api/nodes/graphs", json={
            "name": "bad cron", "blocks": GOOD,
            "schedule_cron": "every friday-ish", "schedule_enabled": True})
        assert bad.status_code == 422, bad.text

        r = client.post("/api/nodes/graphs", json={
            "name": "sched api", "blocks": GOOD,
            "schedule_cron": "*/30 * * * *", "schedule_enabled": True})
        assert r.status_code == 201, r.text
        graph = r.json()["graph"]
        gid = graph["id"]
        assert graph["schedule_cron"] == "*/30 * * * *" and graph["schedule_enabled"] is True
        nxt = datetime.fromisoformat(graph["next_run_at"])
        assert nxt > datetime.now(timezone.utc) - timedelta(minutes=1)

        got = client.get(f"/api/nodes/graphs/{gid}").json()
        assert got["schedule_enabled"] is True and got["next_run_at"] == graph["next_run_at"]

        # disabling keeps the cron but clears next_run_at
        r2 = client.post("/api/nodes/graphs", json={
            "id": gid, "name": "sched api", "blocks": GOOD, "schedule_enabled": False})
        graph2 = r2.json()["graph"]
        assert graph2["schedule_cron"] == "*/30 * * * *"
        assert graph2["schedule_enabled"] is False and graph2["next_run_at"] is None
    finally:
        if gid:
            client.delete(f"/api/nodes/graphs/{gid}")
