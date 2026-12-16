"""HTML/plain-text email rendering and Gmail SMTP delivery service."""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from config import TEMPLATE_PATH, AppConfig
from weather_service import WeatherBriefing

logger = logging.getLogger(__name__)


class EmailDeliveryError(RuntimeError):
    """Raised when email rendering or Gmail SMTP delivery fails."""


def build_email_subject(briefing: WeatherBriefing) -> str:
    """Create an informative subject line reflecting real weather metrics."""
    date_short = briefing.generated_at.strftime("%a, %d %b %Y")
    alert_prefix = "[ALERT] " if any(a.severity == "high" for a in briefing.guidance.alerts) else ""
    return (
        f"{alert_prefix}Coimbatore Weather Briefing ({date_short}) — "
        f"{briefing.current.temperature_c:.0f}°C, {briefing.current.condition}"
    )


def render_html_email(
    briefing: WeatherBriefing,
    template_path: Path = TEMPLATE_PATH,
) -> str:
    """Render the responsive HTML weather briefing email using Jinja2 with autoescape."""
    if not template_path.exists():
        raise EmailDeliveryError(f"Email template not found: {template_path}")

    env = Environment(
        loader=FileSystemLoader(str(template_path.parent)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template(template_path.name)

    date_label = briefing.generated_at.strftime("%A, %d %B %Y")
    time_label = briefing.generated_at.strftime("%I:%M %p").lstrip("0")

    return template.render(
        briefing=briefing,
        date_label=date_label,
        time_label=time_label,
    )


def render_plain_text_email(briefing: WeatherBriefing) -> str:
    """Generate a clean plain-text fallback version of the weather briefing."""
    date_label = briefing.generated_at.strftime("%A, %d %B %Y")
    time_label = briefing.generated_at.strftime("%I:%M %p").lstrip("0")
    c = briefing.current
    g = briefing.guidance

    lines = [
        f"COIMBATORE DAILY WEATHER BRIEFING — {date_label} ({time_label} IST)",
        "=" * 68,
        f"Summary ({g.summary_source}): {g.executive_summary}",
        "",
        "CURRENT CONDITIONS:",
        f"  Condition       : {c.condition}",
        f"  Temperature     : {c.temperature_c:.1f}°C (Feels like {c.feels_like_c:.1f}°C)",
        f"  High / Low      : {briefing.temp_max_c:.1f}°C / {briefing.temp_min_c:.1f}°C",
        f"  Humidity        : {c.humidity_pct}%",
        f"  Rain Prob / Amt : {c.rain_probability_pct}% / {c.rainfall_mm:.2f} mm",
        f"  Cloud Cover     : {c.cloud_cover_pct}%",
        f"  Wind Speed      : {c.wind_speed_kmh:.1f} km/h",
        f"  UV Index        : {c.uv_index:.1f}",
    ]
    if briefing.air_quality:
        aq = briefing.air_quality
        lines.append(
            f"  Air Quality     : US AQI {aq.us_aqi} ({aq.category}), PM2.5 {aq.pm2_5} ug/m3"
        )

    lines.extend(
        [
            "",
            f"UMBRELLA        : {g.umbrella_status} — {g.umbrella_reason}",
            f"TRAVEL GUIDANCE : {g.travel_guidance}",
            f"CAR COMMUTE     : {g.car_suggestion}",
            f"BIKE COMMUTE    : {g.bike_suggestion}",
            f"CLOTHING        : {g.clothing_recommendation}",
            f"HEALTH & UV     : {g.health_uv_precautions}",
            f"BEST OUTDOORS   : {g.best_time_window} — {g.best_time_reason}",
            "",
            "ALERTS:",
        ]
    )

    if g.alerts:
        for alert in g.alerts:
            lines.append(f"  - [{alert.severity.upper()}] {alert.title}: {alert.message}")
    else:
        lines.append("  - No severe weather alerts active.")

    lines.extend(["", "NEXT 24 HOURS:"])
    for h in briefing.hourly_24h:
        lines.append(
            f"  {h.time_label:>8} | {h.condition:<20} | {h.temperature_c:5.1f}°C | "
            f"Rain {h.rain_probability_pct:3d}% ({h.rainfall_mm:4.1f} mm) | "
            f"Wind {h.wind_speed_kmh:4.1f} km/h | UV {h.uv_index:3.1f}"
        )

    return "\n".join(lines)


def send_weather_email(
    config: AppConfig,
    briefing: WeatherBriefing,
    html_body: str,
    plain_body: str | None = None,
) -> None:
    """Authenticate with Gmail SMTP and send the weather briefing email.

    Raises EmailDeliveryError unless SMTP confirms acceptance of the message.
    """
    try:
        config.validate_email_config()
    except ValueError as exc:
        raise EmailDeliveryError(str(exc)) from exc

    msg = EmailMessage()
    msg["Subject"] = build_email_subject(briefing)
    msg["From"] = config.sender_email
    msg["To"] = config.receiver_email
    msg.set_content(plain_body or render_plain_text_email(briefing))
    msg.add_alternative(html_body, subtype="html")

    ssl_context = ssl.create_default_context()

    try:
        if config.smtp_port == 465:
            with smtplib.SMTP_SSL(
                config.smtp_server,
                config.smtp_port,
                context=ssl_context,
                timeout=30,
            ) as server:
                server.ehlo()
                server.login(config.sender_email, config.sender_password)
                refused = server.send_message(msg)
        else:
            with smtplib.SMTP(
                config.smtp_server,
                config.smtp_port,
                timeout=30,
            ) as server:
                server.ehlo()
                server.starttls(context=ssl_context)
                server.ehlo()
                server.login(config.sender_email, config.sender_password)
                refused = server.send_message(msg)

        if refused:
            raise EmailDeliveryError(f"SMTP server refused recipients: {refused}")

        logger.info(
            "Gmail SMTP confirmed delivery from %s to %s.",
            config.sender_email,
            config.receiver_email,
        )
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailDeliveryError(
            "Gmail SMTP authentication failed. Verify SENDER_EMAIL and that SENDER_PASSWORD "
            "is a valid 16-character Gmail App Password (not your normal Gmail password)."
        ) from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise EmailDeliveryError(f"Gmail SMTP delivery failed: {exc}") from exc
