"""
Unified PostPilot Daemon.
Runs the APScheduler worker, Telegram Bot polling loop, and an HTTP server with auto-approval redirect.
Compatible with Render (Free Web Service / Background Worker), Fly.io, Railway, and Docker.
"""

import json
import os
import time
import threading
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from rich.console import Console

from postpilot import __version__
from postpilot.database.db import init_db, get_db
from postpilot.database.models import Draft, PostStatus, PublishedPost
from postpilot.database.repositories import DraftRepository
from postpilot.scheduler.worker import scheduler, configure_hourly_delivery_job
from postpilot.telegram.bot import run_telegram_bot
from postpilot.utils.config import settings

console = Console()


class HealthCheckHandler(BaseHTTPRequestHandler):
    """
    HTTP handler:
    - Answers Render Web Service health checks on / and /health.
    - Handles /post/{draft_id}: Automatically marks draft as APPROVED and PUBLISHED in DB,
      then sends a 302 redirect to the official Twitter Compose intent!
    """

    def _health_payload(self) -> bytes:
        return json.dumps({
            "status": "healthy",
            "service": "PostPilot",
            "version": __version__,
        }).encode("utf-8")

    def _send_health_headers(self, body_len: int):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(body_len))
        self.end_headers()

    def do_HEAD(self):
        """Answer HEAD health checks (used by UptimeRobot / cron monitors)."""
        if self.path in ("/", "/health"):
            payload = self._health_payload()
            self._send_health_headers(len(payload))
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        if self.path in ("/", "/health"):
            payload = self._health_payload()
            self._send_health_headers(len(payload))
            self.wfile.write(payload)

        elif self.path.startswith("/post/"):
            try:
                raw_id = self.path.split("/post/")[1].split("?")[0]
                draft_id = int(raw_id)
                db = get_db()
                try:
                    repo = DraftRepository(db)
                    draft = repo.get_by_id(draft_id)
                    if draft:
                        # Auto-approve and mark as published/handed off!
                        repo.update_status(draft_id, PostStatus.APPROVED.value)

                        pub = PublishedPost(
                            draft_id=draft.id,
                            platform="X",
                            platform_post_id="manual_handoff",
                            publication_method="manual",
                            status="SUCCESS",
                        )
                        db.add(pub)
                        db.commit()

                        encoded = urllib.parse.quote(draft.content)
                        redirect_target = f"https://twitter.com/intent/tweet?text={encoded}"

                        console.print(f"[bold green]✔ Auto-approved and redirected Draft #{draft_id} to X Composer![/]")
                        self.send_response(302)
                        self.send_header("Location", redirect_target)
                        self.end_headers()
                        return
                finally:
                    db.close()
            except Exception as e:
                console.print(f"[red]Error in /post/ auto-approve redirect: {e}[/]")

            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Draft not found")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        # Silence routine health check log noise
        pass


def run_http_server(port: int):
    """Run threaded HTTP server on the assigned port."""
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthCheckHandler)
    console.print(f"[bold green]✔ HTTP server listening on 0.0.0.0:{port} (Health check + Auto-Approve redirect)[/]")
    server.serve_forever()


def start_daemon():
    """Launch all services in a single unified process."""
    console.print("[bold cyan]🚀 Starting PostPilot Unified Daemon...[/]\n")

    # 1. Initialize DB tables
    init_db()

    # 2. Check if running inside Render/Cloud with an assigned HTTP PORT
    port_env = os.environ.get("PORT")
    if port_env:
        try:
            port = int(port_env)
            http_thread = threading.Thread(target=run_http_server, args=(port,), daemon=True)
            http_thread.start()
        except Exception as e:
            console.print(f"[yellow]Warning: Could not bind HTTP port {port_env}: {e}[/]")

    # 3. Start APScheduler in background thread with hourly content drop
    configure_hourly_delivery_job()
    if not scheduler.running:
        scheduler.start()
        console.print("[bold green]✔ APScheduler active & persistent jobstore online.[/]")

    # 4. Start Telegram Bot in main loop with automatic crash recovery (if configured)
    if settings.TELEGRAM_BOT_TOKEN:
        console.print(f"[bold green]✔ Starting Telegram Bot (Owner ID: {settings.TELEGRAM_OWNER_ID or 'Not Set'})...[/]")
        while True:
            try:
                run_telegram_bot()
                # Clean exit via SIGTERM/SIGINT inside run_polling()
                break
            except (KeyboardInterrupt, SystemExit):
                break
            except Exception as e:
                console.print(f"[bold red]Telegram bot error: {e}. Retrying in 10s...[/]")
                time.sleep(10)
        if scheduler.running:
            scheduler.shutdown(wait=False)
            console.print("[yellow]Scheduler safely shut down.[/]")
    else:
        console.print("[yellow]Notice: TELEGRAM_BOT_TOKEN not configured. Running scheduler in stand-alone daemon mode.[/]")
        try:
            while True:
                time.sleep(1)
        except (KeyboardInterrupt, SystemExit):
            if scheduler.running:
                scheduler.shutdown(wait=False)
            console.print("[yellow]Scheduler safely shut down.[/]")


if __name__ == "__main__":
    start_daemon()
