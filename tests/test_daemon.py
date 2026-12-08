"""
Unit tests for Unified Daemon HTTP health checks and resilient Telegram bot recovery.
"""

import threading
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch
import httpx

from postpilot import __version__
from postpilot.daemon import HealthCheckHandler, start_daemon
from postpilot.telegram.bot import run_telegram_bot
from postpilot.utils.config import settings


def test_health_check_get_and_head():
    """Verify /health and / support both GET and HEAD without 501 errors."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthCheckHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base_url = f"http://127.0.0.1:{port}"
        with httpx.Client(timeout=5.0) as client:
            get_res = client.get(f"{base_url}/health")
            assert get_res.status_code == 200
            data = get_res.json()
            assert data["status"] == "healthy"
            assert data["service"] == "PostPilot"
            assert data["version"] == __version__

            head_res = client.head(f"{base_url}/health")
            assert head_res.status_code == 200
            assert head_res.headers.get("content-type") == "application/json"

            root_head = client.head(f"{base_url}/")
            assert root_head.status_code == 200

            missing_head = client.head(f"{base_url}/does-not-exist")
            assert missing_head.status_code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_run_telegram_bot_uses_bootstrap_retries(monkeypatch):
    """Verify run_telegram_bot configures infinite startup retries and drops stale updates."""
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "test_token")
    mock_app = MagicMock()

    with patch("postpilot.telegram.bot.ApplicationBuilder") as mock_builder:
        mock_builder.return_value.token.return_value.post_init.return_value.build.return_value = mock_app
        run_telegram_bot()

    mock_app.run_polling.assert_called_once_with(
        bootstrap_retries=-1,
        drop_pending_updates=True,
    )


def test_daemon_retries_telegram_bot_on_transient_crash(monkeypatch):
    """Verify start_daemon recovers when run_telegram_bot raises an unexpected exception."""
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "test_token")
    monkeypatch.delenv("PORT", raising=False)

    mock_scheduler = MagicMock()
    mock_scheduler.running = False

    call_count = {"n": 0}

    def flaky_bot():
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("Transient Telegram network error")
        return None

    with (
        patch("postpilot.daemon.init_db"),
        patch("postpilot.daemon.configure_hourly_delivery_job"),
        patch("postpilot.daemon.scheduler", mock_scheduler),
        patch("postpilot.daemon.run_telegram_bot", side_effect=flaky_bot),
        patch("postpilot.daemon.time.sleep") as mock_sleep,
    ):
        start_daemon()

    assert call_count["n"] == 2
    mock_sleep.assert_called_once_with(10)
