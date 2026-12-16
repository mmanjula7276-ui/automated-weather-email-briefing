"""Main entry point for the Automated Weather Email Briefing System."""

from __future__ import annotations

import argparse
import json
import logging
import os
import smtplib
import ssl
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterator

from config import IST_TIMEZONE, LOGS_DIR, STATE_DIR, AppConfig, load_config
from email_service import (
    EmailDeliveryError,
    build_email_subject,
    render_html_email,
    render_plain_text_email,
    send_weather_email,
)
from weather_service import WeatherAPIError, get_coimbatore_weather_briefing

logger = logging.getLogger("weather_briefing")


def configure_logging(logs_dir: Path = LOGS_DIR) -> None:
    """Configure console and rotating file logging."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "weather_briefing.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=1_048_576,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)


@contextmanager
def acquire_run_lock(lock_path: Path, stale_seconds: int = 600) -> Iterator[None]:
    """Acquire an exclusive lock file to prevent overlapping scheduled executions."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    # Clear stale lock if a previous process crashed unexpectedly
    if lock_path.exists():
        age = time.time() - lock_path.stat().st_mtime
        if age > stale_seconds:
            logger.warning("Removing stale lock file older than %ds: %s", stale_seconds, lock_path)
            lock_path.unlink(missing_ok=True)

    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError(
            f"Another weather briefing process is currently running (lock: {lock_path})."
        ) from exc

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"pid={os.getpid()} started={datetime.now(IST_TIMEZONE).isoformat()}\n")
        yield
    finally:
        lock_path.unlink(missing_ok=True)


def load_run_state(state_file: Path) -> dict[str, str]:
    """Read persisted scheduled run state safely."""
    if not state_file.exists():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not parse state file %s (%s); treating as empty.", state_file, exc)
        return {}


def save_run_state(state_file: Path, state: dict[str, str]) -> None:
    """Atomically write scheduled run state to disk."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_file.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp_path, state_file)


def verify_smtp_connection(config: AppConfig) -> None:
    """Test Gmail SMTP connection and authentication without sending an email."""
    config.validate_email_config()
    ssl_context = ssl.create_default_context()
    try:
        if config.smtp_port == 465:
            with smtplib.SMTP_SSL(config.smtp_server, config.smtp_port, context=ssl_context, timeout=20) as server:
                server.ehlo()
                server.login(config.sender_email, config.sender_password)
                server.noop()
        else:
            with smtplib.SMTP(config.smtp_server, config.smtp_port, timeout=20) as server:
                server.ehlo()
                server.starttls(context=ssl_context)
                server.ehlo()
                server.login(config.sender_email, config.sender_password)
                server.noop()
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailDeliveryError(
            "Gmail SMTP authentication failed. Verify SENDER_EMAIL and that SENDER_PASSWORD "
            "is a valid 16-character Gmail App Password (not your normal Gmail password)."
        ) from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise EmailDeliveryError(f"Gmail SMTP connection failed: {exc}") from exc


def run_briefing(
    config: AppConfig,
    manual: bool = False,
    dry_run: bool = False,
    state_dir: Path = STATE_DIR,
    logs_dir: Path = LOGS_DIR,
) -> int:
    """Execute the weather briefing pipeline. Returns process exit code."""
    today_ist = datetime.now(IST_TIMEZONE).strftime("%Y-%m-%d")
    state_file = state_dir / "run_state.json"
    lock_file = state_dir / "briefing.lock"

    with acquire_run_lock(lock_file):
        if not manual and not dry_run:
            state = load_run_state(state_file)
            if state.get("last_scheduled_date") == today_ist:
                logger.info(
                    "Duplicate email prevented: scheduled briefing already sent for %s (at %s).",
                    today_ist,
                    state.get("last_sent_at_ist", "unknown time"),
                )
                return 0

        if not dry_run:
            # Fail fast before making external calls if Gmail credentials are missing
            config.validate_email_config()

        logger.info("Fetching live Open-Meteo weather data for %s...", config.city_name)
        briefing = get_coimbatore_weather_briefing(config)
        html_body = render_html_email(briefing)
        plain_body = render_plain_text_email(briefing)
        subject = build_email_subject(briefing)

        if dry_run:
            logs_dir.mkdir(parents=True, exist_ok=True)
            preview_path = logs_dir / "latest_preview.html"
            preview_path.write_text(html_body, encoding="utf-8")
            logger.info("Dry run complete. Subject: %s", subject)
            logger.info("Saved HTML preview to: %s", preview_path)
            return 0

        logger.info("Sending weather briefing email via Gmail SMTP (%s:%s)...", config.smtp_server, config.smtp_port)
        send_weather_email(config, briefing, html_body, plain_body)

        if not manual:
            save_run_state(
                state_file,
                {
                    "last_scheduled_date": today_ist,
                    "last_sent_at_ist": datetime.now(IST_TIMEZONE).isoformat(),
                    "recipient": config.receiver_email,
                    "subject": subject,
                },
            )

        logger.info("Weather briefing email delivered successfully. Subject: %s", subject)
        return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line options."""
    parser = argparse.ArgumentParser(
        description="Automated Coimbatore Daily Weather Email Briefing System"
    )
    parser.add_argument(
        "--manual",
        action="store_true",
        help="Run manually now, bypassing the once-per-day scheduled duplicate check.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch real weather data and render HTML preview to logs/latest_preview.html without sending email.",
    )
    parser.add_argument(
        "--check-smtp",
        action="store_true",
        help="Verify Gmail SMTP connection and App Password login without sending an email.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional path to a custom .env file.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    configure_logging()
    args = parse_args(argv)

    try:
        config = load_config(env_file=args.env_file)

        if args.check_smtp:
            logger.info("Testing Gmail SMTP connection (%s:%s)...", config.smtp_server, config.smtp_port)
            verify_smtp_connection(config)
            logger.info("Gmail SMTP connection and authentication succeeded.")
            return 0

        return run_briefing(config=config, manual=args.manual, dry_run=args.dry_run)

    except (WeatherAPIError, EmailDeliveryError, ValueError, RuntimeError) as exc:
        logger.error("Briefing failed: %s", exc)
        return 1
    except Exception as exc:
        logger.exception("Unexpected error during weather briefing execution: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
