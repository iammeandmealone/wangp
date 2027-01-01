"""SaaS business logic: plans, subscriptions, and usage quotas.

Deliberately dependency-light (db + oris counts only) so main.py stays a
thin wiring layer: endpoints call these helpers, and quota checks raise
QuotaExceeded, which main maps to HTTP 429.

Payment is a STUB: subscribe() activates the plan immediately (30-day
period). Wiring a real payment provider replaces the internals of
subscribe()/cancel() while keeping the same subscription-row semantics:
``active`` until ``period_end``; ``canceled`` keeps the paid plan until
``period_end`` and then drops to free; an expired ``active`` row also
reads as free via effective().

Enforcement scope: checks only bite when a user identity is present
(auth.current_user_id). Anonymous / service-key / auth-off callers are
unlimited, so single-tenant installs keep their current behavior.
Instance admins are unlimited on their own instance.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import db, oris

PLANS: dict[str, dict] = {
    "free": {
        "label": "Free",
        "price_usd": 0,
        "jobs_per_day": 10,
        "concurrent_jobs": 1,
        "oris_messages_per_day": 50,
    },
    "pro": {
        "label": "Pro",
        "price_usd": 12,
        "jobs_per_day": 200,
        "concurrent_jobs": 5,
        "oris_messages_per_day": 1000,
    },
}

PERIOD_DAYS = 30


class QuotaExceeded(Exception):
    """Raised when a plan limit is hit; main.py maps it to HTTP 429."""

    def __init__(self, plan_label: str, kind: str, limit: int) -> None:
        self.plan_label = plan_label
        self.kind = kind
        self.limit = limit
        super().__init__(
            f"{kind} limit reached on the {plan_label} plan "
            f"({limit}). Upgrade to continue."
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def day_start_iso() -> str:
    """ISO midnight (UTC) today — stored timestamps are ISO-UTC strings,
    so lexicographic >= is a correct day-boundary filter."""
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def _is_admin(user_id: int) -> bool:
    user = db.user_by_id(user_id)
    return bool(user and user.get("is_admin"))


def effective(user_id: int):
    """Return (plan_key, limits_or_None, subscription_row_or_None).

    limits None means unlimited (instance admins). A canceled or expired
    paid row resolves to the free plan.
    """
    sub = db.get_subscription(user_id)
    if _is_admin(user_id):
        return "admin", None, sub
    plan = "free"
    if sub and sub.get("status") in ("active", "canceled"):
        if (sub.get("period_end") or "") > _now_iso() and sub.get("plan") in PLANS:
            plan = sub["plan"]
    return plan, PLANS[plan], sub


def usage(user_id: int) -> dict:
    start = day_start_iso()
    return {
        "jobs_today": db.count_jobs_since(user_id, start),
        "oris_messages_today": oris.count_user_messages_since(user_id, start),
        "active_jobs": db.count_active_jobs(user_id),
    }


def snapshot(user_id: int) -> dict:
    """The full billing view one user sees (and the API returns)."""
    plan_key, limits, sub = effective(user_id)
    base = PLANS.get(plan_key, PLANS["free"])
    return {
        "plan": plan_key,
        "label": "Admin (unlimited)" if plan_key == "admin" else base["label"],
        "price_usd": base["price_usd"],
        "status": (sub or {}).get("status") or "free",
        "period_end": (sub or {}).get("period_end"),
        "unlimited": limits is None,
        "limits": limits,
        "usage": usage(user_id),
    }


def check_job_quota(user_id: int) -> None:
    plan_key, limits, _sub = effective(user_id)
    if limits is None:
        return
    label = PLANS[plan_key]["label"]
    counts = usage(user_id)
    if counts["jobs_today"] >= limits["jobs_per_day"]:
        raise QuotaExceeded(label, "Daily video jobs", limits["jobs_per_day"])
    if counts["active_jobs"] >= limits["concurrent_jobs"]:
        raise QuotaExceeded(label, "Concurrent jobs", limits["concurrent_jobs"])


def check_oris_quota(user_id: int) -> None:
    plan_key, limits, _sub = effective(user_id)
    if limits is None:
        return
    counts = usage(user_id)
    if counts["oris_messages_today"] >= limits["oris_messages_per_day"]:
        raise QuotaExceeded(
            PLANS[plan_key]["label"],
            "Daily Oris messages",
            limits["oris_messages_per_day"],
        )


def subscribe(user_id: int, plan: str) -> dict:
    """Stub checkout: activate the plan for one period immediately."""
    if plan not in PLANS:
        raise ValueError(f"unknown plan: {plan!r}")
    period_end = (datetime.now(timezone.utc) + timedelta(days=PERIOD_DAYS)).isoformat()
    db.upsert_subscription(user_id, plan, "active", period_end)
    return snapshot(user_id)


def cancel(user_id: int) -> dict:
    """Cancel at period end: keep the paid plan until period_end."""
    sub = db.get_subscription(user_id)
    if sub and sub.get("status") == "active":
        db.upsert_subscription(user_id, sub["plan"], "canceled", sub.get("period_end"))
    return snapshot(user_id)


def usage_history(user_id: int, days: int = 7) -> list[dict]:
    """Per-day job/message counts for the last `days` days (UTC, zero-filled)."""
    days = max(1, min(int(days), 90))
    today = datetime.now(timezone.utc).date()
    since = (today - timedelta(days=days - 1)).isoformat() + "T00:00:00+00:00"
    jobs = db.count_jobs_by_day(user_id, since)
    msgs = oris.count_user_messages_by_day(user_id, since)
    out = []
    for offset in range(days - 1, -1, -1):
        day = (today - timedelta(days=offset)).isoformat()
        out.append(
            {
                "date": day,
                "jobs": jobs.get(day, 0),
                "oris_messages": msgs.get(day, 0),
            }
        )
    return out
