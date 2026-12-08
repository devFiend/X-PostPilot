"""
Unit tests for Scheduler and Database Job Recovery.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
import pytest
from postpilot.database.repositories import DraftRepository, ScheduleRepository
from postpilot.database.models import PostStatus
from postpilot.services.autopilot import AutopilotService
from postpilot.scheduler.hourly_delivery import deliver_drip_post
from postpilot.scheduler.worker import execute_scheduled_post


def test_schedule_persists_in_db(in_memory_db):
    draft_repo = DraftRepository(in_memory_db)
    draft = draft_repo.create(content="Scheduled post", topic="Dev", category="tips", provider="groq")
    draft_repo.update_status(draft.id, PostStatus.APPROVED.value)

    schedule_repo = ScheduleRepository(in_memory_db)
    future_time = datetime.now(timezone.utc) + timedelta(days=1)
    sp = schedule_repo.schedule(draft_id=draft.id, scheduled_at=future_time, timezone="Africa/Lagos")

    assert sp.id is not None
    pending = schedule_repo.list_pending()
    assert len(pending) == 1
    assert pending[0].draft_id == draft.id


@pytest.mark.asyncio
async def test_deliver_drip_post_respects_pause_and_resume(in_memory_db):
    """Verify drip delivery skips when paused and executes when resumed."""
    AutopilotService(in_memory_db).pause()

    with (
        patch("postpilot.scheduler.hourly_delivery.is_active_hour", return_value=True),
        patch("postpilot.scheduler.hourly_delivery.get_db", return_value=in_memory_db),
        patch("postpilot.scheduler.hourly_delivery.DNAService.generate_posts_from_pool", new_callable=AsyncMock) as mock_gen,
    ):
        await deliver_drip_post(count=1)
        mock_gen.assert_not_called()

        # Resume and verify drip generation runs
        AutopilotService(in_memory_db).resume()
        mock_gen.return_value = [{"content": "Fresh drip tweet", "topic": "Testing", "creator": "general"}]
        await deliver_drip_post(count=1)
        mock_gen.assert_called_once_with(count=1)


def test_execute_scheduled_post_skips_when_paused(in_memory_db):
    """Verify APScheduler scheduled post execution respects pause flag."""
    AutopilotService(in_memory_db).pause()

    with (
        patch("postpilot.scheduler.worker.get_db", return_value=in_memory_db),
        patch("postpilot.scheduler.worker.PublishingService.publish_draft", new_callable=AsyncMock) as mock_pub,
    ):
        execute_scheduled_post(draft_id=99)
        mock_pub.assert_not_called()
