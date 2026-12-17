"""Pure helper for the watchdog: is an 'active' scanner run actually alive?

The scanner publishes status.json to the bot-state branch every ~5 minutes while its main loop is healthy. A run that
GitHub still lists as in_progress but has published nothing for STALE_MINUTES is treated as hung and may be restarted.
(A restart is safe: batch state is persistent, orders nobody can track become counted unverified losses.)
"""
from datetime import datetime, timezone

STALE_MINUTES = 20
MIN_RUN_AGE_MINUTES = 25      # never judge a run that has only just started


def _parse(ts):
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))


def is_stale(status_updated, run_created, now=None, stale_minutes=STALE_MINUTES, min_run_age=MIN_RUN_AGE_MINUTES):
    """True only when BOTH the last heartbeat and the run itself are old. Unreadable input = not stale (never restart on a guess)."""
    try:
        now = now or datetime.now(timezone.utc)
        beat, created = _parse(status_updated), _parse(run_created)
        if beat.tzinfo is None:
            beat = beat.replace(tzinfo=timezone.utc)
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return (now - beat).total_seconds() > stale_minutes * 60 and (now - created).total_seconds() > min_run_age * 60
    except (TypeError, ValueError):
        return False
