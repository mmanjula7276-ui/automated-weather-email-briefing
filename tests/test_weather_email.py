"""Unit and integration tests for the Automated Weather Email Briefing System."""

from __future__ import annotations

import json
import smtplib
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import IST_TIMEZONE, AppConfig, load_config, resolve_env_path  # noqa: E402
from email_service import (  # noqa: E402
    EmailDeliveryError,
    build_email_subject,
    render_html_email,
    render_plain_text_email,
    send_weather_email,
)
from main import load_run_state, run_briefing, verify_smtp_connection  # noqa: E402
from weather_service import (  # noqa: E402
    AirQualityData,
    WeatherAPIError,
    build_weather_guidance,
    fetch_open_meteo_weather,
    parse_weather_response,
    WeatherBriefing,
)


def make_test_config(**overrides: object) -> AppConfig:
    """Create a valid AppConfig instance for unit tests (never real credentials)."""
    defaults: dict[str, object] = {
        "city_name": "Coimbatore, Tamil Nadu, India",
        "latitude": 11.0168,
        "longitude": 76.9558,
        "timezone_name": "Asia/Kolkata",
        "forecast_api_url": "https://api.open-meteo.com/v1/forecast",
        "enable_air_quality": False,
        "air_quality_api_url": "",
        "sender_email": "sender@example.com",
        "sender_password": "abcd efgh ijkl mnop",
        "receiver_email": "receiver@example.com",
        "smtp_server": "smtp.gmail.com",
        "smtp_port": 465,
        "groq_api_key": "",
        "groq_model": "llama-3.3-70b-versatile",
    }
    defaults.update(overrides)
    return AppConfig(**defaults)  # type: ignore[arg-type]


def make_sample_open_meteo_payload(base_dt: datetime) -> dict:
    """Build a realistic 48-hour Open-Meteo JSON payload anchored at base_dt (IST)."""
    start_day = base_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    hours = [start_day + timedelta(hours=i) for i in range(48)]
    return {
        "latitude": 11.0168,
        "longitude": 76.9558,
        "timezone": "Asia/Kolkata",
        "current": {
            "time": base_dt.strftime("%Y-%m-%dT%H:00"),
            "temperature_2m": 29.4,
            "relative_humidity_2m": 62,
            "apparent_temperature": 31.2,
            "is_day": 1,
            "precipitation": 0.0,
            "rain": 0.0,
            "weather_code": 2,
            "cloud_cover": 45,
            "wind_speed_10m": 12.5,
        },
        "hourly": {
            "time": [h.strftime("%Y-%m-%dT%H:00") for h in hours],
            "temperature_2m": [24.0 + (i % 12) for i in range(48)],
            "relative_humidity_2m": [75 - (i % 20) for i in range(48)],
            "apparent_temperature": [25.0 + (i % 13) for i in range(48)],
            "precipitation_probability": [65 if (i % 24) == 16 else 15 for i in range(48)],
            "precipitation": [3.5 if (i % 24) == 16 else 0.0 for i in range(48)],
            "rain": [3.5 if (i % 24) == 16 else 0.0 for i in range(48)],
            "weather_code": [63 if (i % 24) == 16 else 2 for i in range(48)],
            "cloud_cover": [80 if (i % 24) == 16 else 35 for i in range(48)],
            "wind_speed_10m": [14.0 + (i % 8) for i in range(48)],
            "uv_index": [8.5 if 11 <= (i % 24) <= 14 else 2.0 for i in range(48)],
        },
        "daily": {
            "temperature_2m_max": [34.2, 33.8],
            "temperature_2m_min": [22.5, 22.1],
            "sunrise": [
                start_day.replace(hour=6, minute=15).strftime("%Y-%m-%dT%H:%M"),
                (start_day + timedelta(days=1)).replace(hour=6, minute=15).strftime("%Y-%m-%dT%H:%M"),
            ],
            "sunset": [
                start_day.replace(hour=18, minute=20).strftime("%Y-%m-%dT%H:%M"),
                (start_day + timedelta(days=1)).replace(hour=18, minute=20).strftime("%Y-%m-%dT%H:%M"),
            ],
        },
    }


def test_config_validation_rejects_placeholders() -> None:
    cfg = make_test_config(sender_email="your_email@gmail.com", sender_password="")
    assert not cfg.has_email_credentials
    with pytest.raises(ValueError, match="SENDER_EMAIL"):
        cfg.validate_email_config()


def test_parse_weather_response_slices_24h_and_validates() -> None:
    now_ist = datetime(2026, 12, 16, 7, 15, tzinfo=IST_TIMEZONE)
    payload = make_sample_open_meteo_payload(now_ist)

    current, hourly_24h, t_min, t_max, sunrise, sunset = parse_weather_response(payload, now_ist=now_ist)

    assert len(hourly_24h) == 24
    assert hourly_24h[0].time_ist.hour == 7
    assert current.condition == "Partly cloudy"
    assert current.temperature_c == 29.4
    assert t_min == 22.5
    assert t_max == 34.2
    assert sunrise == "6:15 AM"
    assert sunset == "6:20 PM"


def test_parse_weather_response_raises_on_invalid_payload() -> None:
    with pytest.raises(WeatherAPIError, match="must contain 'current', 'hourly', and 'daily'"):
        parse_weather_response({"current": {}})


def test_weather_api_network_failure_raises_weather_api_error() -> None:
    cfg = make_test_config()
    with patch("weather_service.requests.get", side_effect=requests.Timeout("timed out")):
        with patch("weather_service.time.sleep"):
            with pytest.raises(WeatherAPIError, match="Failed to fetch valid data"):
                fetch_open_meteo_weather(cfg)


def test_html_and_plain_email_rendering_includes_all_sections() -> None:
    now_ist = datetime(2026, 12, 16, 7, 0, tzinfo=IST_TIMEZONE)
    payload = make_sample_open_meteo_payload(now_ist)
    current, hourly_24h, t_min, t_max, sunrise, sunset = parse_weather_response(payload, now_ist=now_ist)
    cfg = make_test_config()
    aq = AirQualityData(us_aqi=42, category="Good", pm2_5=9.5, pm10=18.2)
    guidance = build_weather_guidance(cfg, current, hourly_24h, t_min, t_max, aq)

    briefing = WeatherBriefing(
        city_name=cfg.city_name,
        generated_at=now_ist,
        temp_min_c=t_min,
        temp_max_c=t_max,
        sunrise_time=sunrise,
        sunset_time=sunset,
        current=current,
        hourly_24h=hourly_24h,
        air_quality=aq,
        guidance=guidance,
    )

    html = render_html_email(briefing)
    plain = render_plain_text_email(briefing)
    subject = build_email_subject(briefing)

    assert "Coimbatore Weather Briefing" in subject
    assert "Coimbatore, Tamil Nadu, India" in html
    for section in [
        "Current Weather Conditions",
        "Important Weather Alerts",
        "Umbrella Recommendation",
        "Travel Guidance",
        "Car Commute",
        "Bike / Two-Wheeler",
        "Clothing Recommendations",
        "Health &amp; UV Precautions",
        "Best Time to Go Outside Today",
        "24-Hour Hourly Forecast (IST)",
        "US AQI 42 (Good)",
    ]:
        assert section in html

    assert "NEXT 24 HOURS:" in plain
    assert "US AQI 42 (Good)" in plain


def test_send_weather_email_smtp_ssl_success_and_auth_error() -> None:
    now_ist = datetime(2026, 12, 16, 7, 0, tzinfo=IST_TIMEZONE)
    payload = make_sample_open_meteo_payload(now_ist)
    current, hourly_24h, t_min, t_max, sunrise, sunset = parse_weather_response(payload, now_ist=now_ist)
    cfg = make_test_config(smtp_port=465)
    guidance = build_weather_guidance(cfg, current, hourly_24h, t_min, t_max, None)
    briefing = WeatherBriefing(
        city_name=cfg.city_name,
        generated_at=now_ist,
        temp_min_c=t_min,
        temp_max_c=t_max,
        sunrise_time=sunrise,
        sunset_time=sunset,
        current=current,
        hourly_24h=hourly_24h,
        air_quality=None,
        guidance=guidance,
    )

    mock_server = MagicMock()
    mock_server.send_message.return_value = {}
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_server

    with patch("email_service.smtplib.SMTP_SSL", return_value=mock_cm) as smtp_cls:
        send_weather_email(cfg, briefing, "<html>ok</html>", "ok")
        smtp_cls.assert_called_once()
        mock_server.login.assert_called_once_with(cfg.sender_email, cfg.sender_password)
        mock_server.send_message.assert_called_once()

    # Auth failure should raise EmailDeliveryError with App Password hint
    mock_server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Bad credentials")
    with patch("email_service.smtplib.SMTP_SSL", return_value=mock_cm):
        with pytest.raises(EmailDeliveryError, match="App Password"):
            send_weather_email(cfg, briefing, "<html>ok</html>", "ok")


def test_verify_smtp_connection_starttls() -> None:
    cfg = make_test_config(smtp_port=587)
    mock_server = MagicMock()
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = mock_server

    with patch("main.smtplib.SMTP", return_value=mock_cm):
        verify_smtp_connection(cfg)
        mock_server.starttls.assert_called_once()
        mock_server.login.assert_called_once_with(cfg.sender_email, cfg.sender_password)
        mock_server.noop.assert_called_once()


def test_duplicate_prevention_and_manual_override(tmp_path: Path) -> None:
    now_ist = datetime.now(IST_TIMEZONE)
    payload = make_sample_open_meteo_payload(now_ist)
    current, hourly_24h, t_min, t_max, sunrise, sunset = parse_weather_response(payload, now_ist=now_ist)
    cfg = make_test_config()
    guidance = build_weather_guidance(cfg, current, hourly_24h, t_min, t_max, None)
    briefing = WeatherBriefing(
        city_name=cfg.city_name,
        generated_at=now_ist,
        temp_min_c=t_min,
        temp_max_c=t_max,
        sunrise_time=sunrise,
        sunset_time=sunset,
        current=current,
        hourly_24h=hourly_24h,
        air_quality=None,
        guidance=guidance,
    )

    state_dir = tmp_path / "state"
    logs_dir = tmp_path / "logs"

    with patch("main.get_coimbatore_weather_briefing", return_value=briefing):
        with patch("main.send_weather_email") as mock_send:
            # 1st scheduled run sends email and records today's date
            assert run_briefing(cfg, manual=False, dry_run=False, state_dir=state_dir, logs_dir=logs_dir) == 0
            assert mock_send.call_count == 1
            saved = load_run_state(state_dir / "run_state.json")
            assert saved["last_scheduled_date"] == now_ist.strftime("%Y-%m-%d")

            # 2nd scheduled run on same IST date is skipped
            assert run_briefing(cfg, manual=False, dry_run=False, state_dir=state_dir, logs_dir=logs_dir) == 0
            assert mock_send.call_count == 1

            # Manual run bypasses duplicate check
            assert run_briefing(cfg, manual=True, dry_run=False, state_dir=state_dir, logs_dir=logs_dir) == 0
            assert mock_send.call_count == 2


def test_failed_smtp_does_not_record_sent_state(tmp_path: Path) -> None:
    now_ist = datetime.now(IST_TIMEZONE)
    payload = make_sample_open_meteo_payload(now_ist)
    current, hourly_24h, t_min, t_max, sunrise, sunset = parse_weather_response(payload, now_ist=now_ist)
    cfg = make_test_config()
    guidance = build_weather_guidance(cfg, current, hourly_24h, t_min, t_max, None)
    briefing = WeatherBriefing(
        city_name=cfg.city_name,
        generated_at=now_ist,
        temp_min_c=t_min,
        temp_max_c=t_max,
        sunrise_time=sunrise,
        sunset_time=sunset,
        current=current,
        hourly_24h=hourly_24h,
        air_quality=None,
        guidance=guidance,
    )

    state_dir = tmp_path / "state"
    logs_dir = tmp_path / "logs"

    with patch("main.get_coimbatore_weather_briefing", return_value=briefing):
        with patch("main.send_weather_email", side_effect=EmailDeliveryError("SMTP down")):
            with pytest.raises(EmailDeliveryError):
                run_briefing(cfg, manual=False, dry_run=False, state_dir=state_dir, logs_dir=logs_dir)

    assert not (state_dir / "run_state.json").exists()


def test_load_config_normalizes_spaced_gmail_app_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "SENDER_EMAIL=test.sender@gmail.com",
                "SENDER_PASSWORD=abcd efgh ijkl mnop",
                "RECEIVER_EMAIL=test.receiver@gmail.com",
            ]
        ),
        encoding="utf-8",
    )
    for var in ("SENDER_EMAIL", "SENDER_PASSWORD", "RECEIVER_EMAIL", "SMTP_SERVER", "SMTP_PORT"):
        monkeypatch.delenv(var, raising=False)

    cfg = load_config(env_file=env_file)
    cfg.validate_email_config()
    assert cfg.sender_email == "test.sender@gmail.com"
    assert cfg.sender_password == "abcdefghijklmnop"
    assert cfg.receiver_email == "test.receiver@gmail.com"


def test_resolve_env_path_checks_parent_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import config as config_module

    fake_project_dir = tmp_path / "weather_email_project"
    fake_project_dir.mkdir()
    parent_env = tmp_path / ".env"
    parent_env.write_text("SENDER_EMAIL=a@b.com\n", encoding="utf-8")

    empty_cwd = tmp_path / "other"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)
    monkeypatch.setattr(config_module, "PROJECT_DIR", fake_project_dir)

    assert resolve_env_path() == parent_env
