"""Configuration loader and validation for the Automated Weather Email Briefing System."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# Base directories
PROJECT_DIR = Path(__file__).resolve().parent
STATE_DIR = PROJECT_DIR / "state"
LOGS_DIR = PROJECT_DIR / "logs"
TEMPLATE_PATH = PROJECT_DIR / "email_template.html"
ENV_PATH = PROJECT_DIR / ".env"


def resolve_env_path(env_file: Path | None = None) -> Path | None:
    """Find the active .env file, checking explicit path, project dir, cwd, and parent dir."""
    if env_file is not None:
        return env_file

    candidates = [
        PROJECT_DIR / ".env",
        Path.cwd() / ".env",
        PROJECT_DIR.parent / ".env",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


# Load .env if present (does not fail if missing, so --dry-run works without credentials)
_initial_env = resolve_env_path()
if _initial_env is not None:
    load_dotenv(dotenv_path=_initial_env)

# Fixed target location: Coimbatore, Tamil Nadu, India
CITY_NAME = "Coimbatore, Tamil Nadu, India"
LATITUDE = 11.0168
LONGITUDE = 76.9558
TIMEZONE_NAME = "Asia/Kolkata"
IST_TIMEZONE = ZoneInfo(TIMEZONE_NAME)

# Open-Meteo Forecast API
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"

PLACEHOLDER_VALUES = {
    "",
    "your_email@gmail.com",
    "your_16_char_gmail_app_password",
    "recipient_email@gmail.com",
}


@dataclass(frozen=True)
class AppConfig:
    """Validated runtime configuration for weather fetching and email delivery."""

    city_name: str
    latitude: float
    longitude: float
    timezone_name: str
    forecast_api_url: str
    enable_air_quality: bool
    air_quality_api_url: str
    sender_email: str
    sender_password: str
    receiver_email: str
    smtp_server: str
    smtp_port: int
    groq_api_key: str
    groq_model: str
    request_timeout_seconds: int = 15

    @property
    def has_email_credentials(self) -> bool:
        """Return True when sender, app password, and receiver are configured."""
        return (
            self.sender_email not in PLACEHOLDER_VALUES
            and self.sender_password not in PLACEHOLDER_VALUES
            and self.receiver_email not in PLACEHOLDER_VALUES
            and "@" in self.sender_email
            and "@" in self.receiver_email
        )

    @property
    def has_groq_key(self) -> bool:
        """Return True when a Groq API key is configured."""
        return bool(self.groq_api_key and self.groq_api_key.strip())

    def validate_email_config(self) -> None:
        """Raise ValueError with actionable instructions if Gmail SMTP config is incomplete."""
        missing: list[str] = []
        if self.sender_email in PLACEHOLDER_VALUES or "@" not in self.sender_email:
            missing.append("SENDER_EMAIL")
        if self.sender_password in PLACEHOLDER_VALUES:
            missing.append("SENDER_PASSWORD (16-character Gmail App Password)")
        if self.receiver_email in PLACEHOLDER_VALUES or "@" not in self.receiver_email:
            missing.append("RECEIVER_EMAIL")

        if missing:
            raise ValueError(
                "Missing or placeholder Gmail configuration in .env: "
                + ", ".join(missing)
                + ". Please copy .env.example to .env and configure valid credentials."
            )


def _parse_bool(value: str | None, default: bool = False) -> bool:
    """Parse an environment boolean string safely."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    """Parse an environment integer string safely."""
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"Expected an integer configuration value, got: {value!r}") from exc


def _normalize_gmail_password(raw_password: str, smtp_server: str) -> str:
    """Strip surrounding whitespace and remove spaces inside 16-char Gmail App Passwords."""
    cleaned = raw_password.strip()
    if "gmail" in smtp_server.lower():
        compact = "".join(cleaned.split())
        if len(compact) == 16 and compact.isalnum():
            return compact
    return cleaned


def load_config(env_file: Path | None = None) -> AppConfig:
    """Load application configuration from environment variables and .env file."""
    resolved_env = resolve_env_path(env_file)
    if resolved_env is not None:
        if env_file is not None and not resolved_env.is_file():
            raise FileNotFoundError(f"Specified .env file not found: {resolved_env}")
        load_dotenv(dotenv_path=resolved_env, override=True)

    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com").strip() or "smtp.gmail.com"

    return AppConfig(
        city_name=CITY_NAME,
        latitude=LATITUDE,
        longitude=LONGITUDE,
        timezone_name=TIMEZONE_NAME,
        forecast_api_url=OPEN_METEO_FORECAST_URL,
        enable_air_quality=_parse_bool(os.getenv("ENABLE_AIR_QUALITY"), default=True),
        air_quality_api_url=os.getenv(
            "AIR_QUALITY_API_URL",
            "https://air-quality-api.open-meteo.com/v1/air-quality",
        ).strip(),
        sender_email=os.getenv("SENDER_EMAIL", "").strip(),
        sender_password=_normalize_gmail_password(
            os.getenv("SENDER_PASSWORD", ""),
            smtp_server,
        ),
        receiver_email=os.getenv("RECEIVER_EMAIL", "").strip(),
        smtp_server=smtp_server,
        smtp_port=_parse_int(os.getenv("SMTP_PORT"), default=465),
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
        or "llama-3.3-70b-versatile",
    )
