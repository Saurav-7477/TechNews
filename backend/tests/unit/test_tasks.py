"""The worker's task registry and nightly schedule (no database, no worker)."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from hub.worker.app import app
from hub.worker.tasks import DAILY_CRON, DAILY_TIMEZONE


def test_tasks_are_registered():
    from hub.worker import tasks  # noqa: F401  (registers the tasks)

    assert {"hub.ping", "hub.ingest_daily", "hub.download_pdf"} <= set(app.tasks)
    assert app.tasks["hub.download_pdf"].queue == "pdfs"


def test_nightly_schedule_follows_new_york_time():
    (periodic,) = [p for p in app.periodic_registry.periodic_tasks.values()]
    assert periodic.task.name == "hub.ingest_daily"
    assert (periodic.cron, periodic.tzinfo) == (DAILY_CRON, ZoneInfo(DAILY_TIMEZONE))

    def next_run_utc(after: datetime) -> datetime:
        return datetime.fromtimestamp(
            periodic.croniter.get_next(ret_type=float, start_time=after.timestamp()), UTC
        )

    # 01:30 in New York is 06:30 UTC in winter (EST) and 05:30 UTC in summer (EDT).
    assert next_run_utc(datetime(2026, 12, 15, 12, tzinfo=UTC)) == datetime(
        2026, 12, 16, 6, 30, tzinfo=UTC
    )
    assert next_run_utc(datetime(2026, 7, 15, 12, tzinfo=UTC)) == datetime(
        2026, 7, 16, 5, 30, tzinfo=UTC
    )
