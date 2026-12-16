"""Weather data retrieval, validation, and advisory generation service."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import requests

from config import GROQ_API_URL, IST_TIMEZONE, AppConfig

logger = logging.getLogger(__name__)


class WeatherAPIError(RuntimeError):
    """Raised when weather data cannot be fetched or fails validation."""


# Standard WMO Weather Interpretation Codes used by Open-Meteo
WMO_WEATHER_CODES: dict[int, tuple[str, str]] = {
    0: ("Clear sky", "clear"),
    1: ("Mainly clear", "clear"),
    2: ("Partly cloudy", "partly-cloudy"),
    3: ("Overcast", "cloudy"),
    45: ("Fog", "fog"),
    48: ("Depositing rime fog", "fog"),
    51: ("Light drizzle", "rain"),
    53: ("Moderate drizzle", "rain"),
    55: ("Dense drizzle", "rain"),
    56: ("Light freezing drizzle", "rain"),
    57: ("Dense freezing drizzle", "rain"),
    61: ("Slight rain", "rain"),
    63: ("Moderate rain", "rain"),
    65: ("Heavy rain", "rain-heavy"),
    66: ("Light freezing rain", "rain"),
    67: ("Heavy freezing rain", "rain-heavy"),
    71: ("Slight snow fall", "snow"),
    73: ("Moderate snow fall", "snow"),
    75: ("Heavy snow fall", "snow"),
    77: ("Snow grains", "snow"),
    80: ("Slight rain showers", "rain"),
    81: ("Moderate rain showers", "rain"),
    82: ("Violent rain showers", "rain-heavy"),
    85: ("Slight snow showers", "snow"),
    86: ("Heavy snow showers", "snow"),
    95: ("Thunderstorm", "storm"),
    96: ("Thunderstorm with slight hail", "storm"),
    99: ("Thunderstorm with heavy hail", "storm"),
}


@dataclass(frozen=True)
class CurrentWeather:
    """Validated current weather observation."""

    observed_at: datetime
    condition: str
    condition_category: str
    weather_code: int
    temperature_c: float
    feels_like_c: float
    humidity_pct: int
    rain_probability_pct: int
    rainfall_mm: float
    cloud_cover_pct: int
    wind_speed_kmh: float
    uv_index: float
    is_day: bool


@dataclass(frozen=True)
class HourlyForecastEntry:
    """Single hourly weather forecast point."""

    time_ist: datetime
    time_label: str
    condition: str
    weather_code: int
    temperature_c: float
    feels_like_c: float
    humidity_pct: int
    rain_probability_pct: int
    rainfall_mm: float
    cloud_cover_pct: int
    wind_speed_kmh: float
    uv_index: float


@dataclass(frozen=True)
class AirQualityData:
    """Optional air quality observation from Open-Meteo Air Quality API."""

    us_aqi: int
    category: str
    pm2_5: float
    pm10: float


@dataclass(frozen=True)
class WeatherAlert:
    """Actionable weather alert derived from forecast thresholds."""

    severity: str  # "high" or "moderate"
    title: str
    message: str


@dataclass(frozen=True)
class WeatherGuidance:
    """Structured practical guidance derived from real forecast metrics."""

    executive_summary: str
    summary_source: str  # "Groq AI" or "Rule-based Analysis"
    travel_guidance: str
    umbrella_status: str
    umbrella_reason: str
    car_suggestion: str
    bike_suggestion: str
    clothing_recommendation: str
    health_uv_precautions: str
    best_time_window: str
    best_time_reason: str
    alerts: list[WeatherAlert]


@dataclass(frozen=True)
class WeatherBriefing:
    """Complete verified weather briefing payload ready for email rendering."""

    city_name: str
    generated_at: datetime
    temp_min_c: float
    temp_max_c: float
    sunrise_time: str
    sunset_time: str
    current: CurrentWeather
    hourly_24h: list[HourlyForecastEntry]
    air_quality: AirQualityData | None
    guidance: WeatherGuidance


def decode_weather_code(code: int) -> tuple[str, str]:
    """Map an Open-Meteo WMO code to (description, category)."""
    return WMO_WEATHER_CODES.get(code, (f"Weather code {code}", "cloudy"))


def _classify_uv(uv: float) -> str:
    if uv >= 11:
        return "Extreme"
    if uv >= 8:
        return "Very High"
    if uv >= 6:
        return "High"
    if uv >= 3:
        return "Moderate"
    return "Low"


def _classify_us_aqi(aqi: int) -> str:
    if aqi <= 50:
        return "Good"
    if aqi <= 100:
        return "Moderate"
    if aqi <= 150:
        return "Unhealthy for Sensitive Groups"
    if aqi <= 200:
        return "Unhealthy"
    if aqi <= 300:
        return "Very Unhealthy"
    return "Hazardous"


def _request_json_with_retry(
    url: str,
    params: dict[str, Any],
    timeout_seconds: int,
    max_attempts: int = 3,
) -> dict[str, Any]:
    """Perform a GET request with bounded exponential backoff and JSON validation."""
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            response = requests.get(url, params=params, timeout=timeout_seconds)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise WeatherAPIError(f"Expected JSON object from {url}, got {type(payload).__name__}")
            if payload.get("error"):
                reason = payload.get("reason", "Unknown API error")
                raise WeatherAPIError(f"API returned error payload: {reason}")
            return payload
        except (requests.RequestException, ValueError, WeatherAPIError) as exc:
            last_exc = exc
            logger.warning(
                "Weather API request failed (attempt %d/%d) for %s: %s",
                attempt,
                max_attempts,
                url,
                exc,
            )
            if attempt < max_attempts:
                time.sleep(1.5 * attempt)

    raise WeatherAPIError(f"Failed to fetch valid data from {url}: {last_exc}") from last_exc


def _parse_iso_ist(value: str) -> datetime:
    """Parse an Open-Meteo ISO timestamp string into an IST-aware datetime."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST_TIMEZONE)
    return dt.astimezone(IST_TIMEZONE)


def _require_keys(mapping: dict[str, Any], required: tuple[str, ...], section: str) -> None:
    """Ensure all required keys exist and are non-None in a response section."""
    missing = [key for key in required if key not in mapping or mapping[key] is None]
    if missing:
        raise WeatherAPIError(
            f"Open-Meteo response missing required fields in '{section}': {', '.join(missing)}"
        )


def fetch_open_meteo_weather(config: AppConfig) -> dict[str, Any]:
    """Fetch raw forecast JSON from Open-Meteo for Coimbatore."""
    params = {
        "latitude": config.latitude,
        "longitude": config.longitude,
        "timezone": config.timezone_name,
        "forecast_days": 2,
        "current": ",".join(
            [
                "temperature_2m",
                "relative_humidity_2m",
                "apparent_temperature",
                "is_day",
                "precipitation",
                "rain",
                "weather_code",
                "cloud_cover",
                "wind_speed_10m",
            ]
        ),
        "hourly": ",".join(
            [
                "temperature_2m",
                "relative_humidity_2m",
                "apparent_temperature",
                "precipitation_probability",
                "precipitation",
                "rain",
                "weather_code",
                "cloud_cover",
                "wind_speed_10m",
                "uv_index",
            ]
        ),
        "daily": ",".join(
            [
                "temperature_2m_max",
                "temperature_2m_min",
                "sunrise",
                "sunset",
            ]
        ),
    }
    return _request_json_with_retry(
        config.forecast_api_url,
        params=params,
        timeout_seconds=config.request_timeout_seconds,
    )


def fetch_air_quality(config: AppConfig) -> AirQualityData | None:
    """Fetch optional current air quality data if configured and enabled."""
    if not config.enable_air_quality or not config.air_quality_api_url:
        return None

    params = {
        "latitude": config.latitude,
        "longitude": config.longitude,
        "timezone": config.timezone_name,
        "current": "us_aqi,pm10,pm2_5",
    }
    try:
        payload = _request_json_with_retry(
            config.air_quality_api_url,
            params=params,
            timeout_seconds=config.request_timeout_seconds,
            max_attempts=2,
        )
        current = payload.get("current")
        if not isinstance(current, dict):
            logger.warning("Air quality response missing 'current' section; skipping AQI.")
            return None

        us_aqi_raw = current.get("us_aqi")
        pm2_5_raw = current.get("pm2_5")
        pm10_raw = current.get("pm10")
        if us_aqi_raw is None or pm2_5_raw is None or pm10_raw is None:
            logger.warning("Air quality fields incomplete; skipping AQI.")
            return None

        us_aqi = int(round(float(us_aqi_raw)))
        return AirQualityData(
            us_aqi=us_aqi,
            category=_classify_us_aqi(us_aqi),
            pm2_5=round(float(pm2_5_raw), 1),
            pm10=round(float(pm10_raw), 1),
        )
    except Exception as exc:
        logger.warning("Optional air quality fetch failed (continuing without AQI): %s", exc)
        return None


def parse_weather_response(
    payload: dict[str, Any],
    now_ist: datetime | None = None,
) -> tuple[CurrentWeather, list[HourlyForecastEntry], float, float, str, str]:
    """Validate and transform Open-Meteo JSON into typed weather structures."""
    now = now_ist.astimezone(IST_TIMEZONE) if now_ist else datetime.now(IST_TIMEZONE)

    current_raw = payload.get("current")
    hourly_raw = payload.get("hourly")
    daily_raw = payload.get("daily")
    if not isinstance(current_raw, dict) or not isinstance(hourly_raw, dict) or not isinstance(daily_raw, dict):
        raise WeatherAPIError("Open-Meteo response must contain 'current', 'hourly', and 'daily' objects.")

    _require_keys(
        current_raw,
        (
            "time",
            "temperature_2m",
            "relative_humidity_2m",
            "apparent_temperature",
            "precipitation",
            "rain",
            "weather_code",
            "cloud_cover",
            "wind_speed_10m",
            "is_day",
        ),
        "current",
    )

    required_hourly = (
        "time",
        "temperature_2m",
        "relative_humidity_2m",
        "apparent_temperature",
        "precipitation_probability",
        "precipitation",
        "rain",
        "weather_code",
        "cloud_cover",
        "wind_speed_10m",
        "uv_index",
    )
    _require_keys(hourly_raw, required_hourly, "hourly")

    times = hourly_raw["time"]
    if not isinstance(times, list) or len(times) < 24:
        raise WeatherAPIError("Open-Meteo 'hourly.time' must contain at least 24 hourly entries.")

    expected_len = len(times)
    for field in required_hourly:
        series = hourly_raw[field]
        if not isinstance(series, list) or len(series) != expected_len:
            raise WeatherAPIError(f"Open-Meteo 'hourly.{field}' length mismatch.")

    _require_keys(daily_raw, ("temperature_2m_max", "temperature_2m_min", "sunrise", "sunset"), "daily")
    if not daily_raw["temperature_2m_max"] or not daily_raw["temperature_2m_min"]:
        raise WeatherAPIError("Open-Meteo 'daily' arrays are empty.")

    # Locate the current IST hour inside the hourly series to align next-24h forecast
    current_hour_floor = now.replace(minute=0, second=0, microsecond=0)
    parsed_times = [_parse_iso_ist(ts) for ts in times]

    start_idx = 0
    for idx, dt in enumerate(parsed_times):
        if dt >= current_hour_floor:
            start_idx = idx
            break

    if start_idx + 24 > expected_len:
        start_idx = max(0, expected_len - 24)

    hourly_entries: list[HourlyForecastEntry] = []
    for idx in range(start_idx, min(start_idx + 24, expected_len)):
        dt = parsed_times[idx]
        w_code = int(hourly_raw["weather_code"][idx])
        condition, _ = decode_weather_code(w_code)
        rain_val = float(hourly_raw["rain"][idx] or 0.0)
        precip_val = float(hourly_raw["precipitation"][idx] or 0.0)
        rainfall = max(rain_val, precip_val)

        hourly_entries.append(
            HourlyForecastEntry(
                time_ist=dt,
                time_label=dt.strftime("%I:%M %p").lstrip("0"),
                condition=condition,
                weather_code=w_code,
                temperature_c=round(float(hourly_raw["temperature_2m"][idx]), 1),
                feels_like_c=round(float(hourly_raw["apparent_temperature"][idx]), 1),
                humidity_pct=int(round(float(hourly_raw["relative_humidity_2m"][idx]))),
                rain_probability_pct=int(round(float(hourly_raw["precipitation_probability"][idx] or 0))),
                rainfall_mm=round(rainfall, 2),
                cloud_cover_pct=int(round(float(hourly_raw["cloud_cover"][idx] or 0))),
                wind_speed_kmh=round(float(hourly_raw["wind_speed_10m"][idx] or 0.0), 1),
                uv_index=round(float(hourly_raw["uv_index"][idx] or 0.0), 1),
            )
        )

    if not hourly_entries:
        raise WeatherAPIError("Failed to extract 24-hour forecast entries.")

    current_hour_entry = hourly_entries[0]
    curr_code = int(current_raw["weather_code"])
    curr_condition, curr_category = decode_weather_code(curr_code)
    curr_rainfall = max(float(current_raw["rain"] or 0.0), float(current_raw["precipitation"] or 0.0))

    current = CurrentWeather(
        observed_at=_parse_iso_ist(str(current_raw["time"])),
        condition=curr_condition,
        condition_category=curr_category,
        weather_code=curr_code,
        temperature_c=round(float(current_raw["temperature_2m"]), 1),
        feels_like_c=round(float(current_raw["apparent_temperature"]), 1),
        humidity_pct=int(round(float(current_raw["relative_humidity_2m"]))),
        rain_probability_pct=current_hour_entry.rain_probability_pct,
        rainfall_mm=round(curr_rainfall, 2),
        cloud_cover_pct=int(round(float(current_raw["cloud_cover"]))),
        wind_speed_kmh=round(float(current_raw["wind_speed_10m"]), 1),
        uv_index=current_hour_entry.uv_index,
        is_day=bool(int(current_raw["is_day"])),
    )

    temp_max = round(float(daily_raw["temperature_2m_max"][0]), 1)
    temp_min = round(float(daily_raw["temperature_2m_min"][0]), 1)
    sunrise = _parse_iso_ist(str(daily_raw["sunrise"][0])).strftime("%I:%M %p").lstrip("0")
    sunset = _parse_iso_ist(str(daily_raw["sunset"][0])).strftime("%I:%M %p").lstrip("0")

    return current, hourly_entries, temp_min, temp_max, sunrise, sunset


def _score_outdoor_hour(entry: HourlyForecastEntry) -> float:
    """Score an hour for outdoor comfort (higher is better). Only waking hours 6 AM-9 PM favored."""
    hour = entry.time_ist.hour
    if hour < 6 or hour > 21:
        return -1000.0

    score = 100.0
    # Ideal Coimbatore comfort temperature around 25 C
    score -= abs(entry.feels_like_c - 25.0) * 2.5
    score -= entry.rain_probability_pct * 0.9
    score -= entry.rainfall_mm * 15.0
    if entry.uv_index >= 8:
        score -= (entry.uv_index - 6) * 5.5
    elif entry.uv_index >= 6:
        score -= (entry.uv_index - 5) * 2.5
    if entry.wind_speed_kmh > 25:
        score -= (entry.wind_speed_kmh - 25) * 1.2
    if entry.humidity_pct > 80:
        score -= (entry.humidity_pct - 80) * 0.5
    return score


def _build_alerts(
    current: CurrentWeather,
    hourly: list[HourlyForecastEntry],
    air_quality: AirQualityData | None,
) -> list[WeatherAlert]:
    """Evaluate verified thresholds across current and 24-hour forecast data."""
    alerts: list[WeatherAlert] = []

    storm_hours = [h for h in hourly if h.weather_code in (95, 96, 99)]
    if storm_hours:
        first_storm = storm_hours[0].time_label
        alerts.append(
            WeatherAlert(
                severity="high",
                title="Thunderstorm Activity Expected",
                message=f"Thunderstorm conditions forecast starting around {first_storm}. Avoid open areas and plan indoor shelter.",
            )
        )

    max_rain_mm = max(h.rainfall_mm for h in hourly)
    total_rain_mm = round(sum(h.rainfall_mm for h in hourly), 1)
    max_rain_prob = max(h.rain_probability_pct for h in hourly)
    if max_rain_mm >= 7.5 or total_rain_mm >= 30.0:
        peak_rain_hour = max(hourly, key=lambda h: h.rainfall_mm)
        alerts.append(
            WeatherAlert(
                severity="high",
                title="Heavy Rainfall Advisory",
                message=(
                    f"Peak rainfall up to {max_rain_mm:.1f} mm/h expected around {peak_rain_hour.time_label} "
                    f"(24h total: {total_rain_mm:.1f} mm). Watch for waterlogging on low-lying Coimbatore roads."
                ),
            )
        )
    elif max_rain_prob >= 70:
        wet_hour = max(hourly, key=lambda h: h.rain_probability_pct)
        alerts.append(
            WeatherAlert(
                severity="moderate",
                title="High Rain Probability",
                message=f"Up to {max_rain_prob}% chance of rain around {wet_hour.time_label}. Keep rain gear handy.",
            )
        )

    peak_feels = max(h.feels_like_c for h in hourly)
    if peak_feels >= 38.0:
        hot_hour = max(hourly, key=lambda h: h.feels_like_c)
        alerts.append(
            WeatherAlert(
                severity="high",
                title="High Heat Stress Alert",
                message=f"Feels-like temperature projected to reach {peak_feels:.1f}°C around {hot_hour.time_label}. Stay hydrated and limit midday exertion.",
            )
        )

    peak_uv = max([current.uv_index] + [h.uv_index for h in hourly])
    if peak_uv >= 8.0:
        uv_hour = max(hourly, key=lambda h: h.uv_index)
        alerts.append(
            WeatherAlert(
                severity="high",
                title=f"{_classify_uv(peak_uv)} UV Index ({peak_uv:.1f})",
                message=f"Peak UV of {peak_uv:.1f} expected around {uv_hour.time_label}. Use SPF 30+ sunscreen, sunglasses, and shade.",
            )
        )

    peak_wind = max([current.wind_speed_kmh] + [h.wind_speed_kmh for h in hourly])
    if peak_wind >= 35.0:
        wind_hour = max(hourly, key=lambda h: h.wind_speed_kmh)
        alerts.append(
            WeatherAlert(
                severity="moderate",
                title="Strong Wind Advisory",
                message=f"Wind speeds up to {peak_wind:.1f} km/h around {wind_hour.time_label}. Exercise caution when riding two-wheelers.",
            )
        )

    if air_quality and air_quality.us_aqi >= 151:
        alerts.append(
            WeatherAlert(
                severity="high" if air_quality.us_aqi >= 201 else "moderate",
                title=f"Air Quality Alert: {air_quality.category} (AQI {air_quality.us_aqi})",
                message=f"PM2.5 is {air_quality.pm2_5:.1f} µg/m³. Consider wearing a mask outdoors and limiting prolonged strenuous activity.",
            )
        )

    return alerts


def _generate_deterministic_summary(
    city_name: str,
    current: CurrentWeather,
    hourly: list[HourlyForecastEntry],
    temp_min: float,
    temp_max: float,
) -> str:
    """Create a factual executive summary strictly from verified weather metrics."""
    max_rain_prob = max(h.rain_probability_pct for h in hourly)
    total_rain = round(sum(h.rainfall_mm for h in hourly), 1)
    peak_uv = max(h.uv_index for h in hourly)

    rain_note = (
        f"Rain chances peak at {max_rain_prob}% with about {total_rain:.1f} mm expected over the next 24 hours."
        if max_rain_prob >= 30 or total_rain > 0.2
        else f"Conditions remain largely dry over the next 24 hours (max rain chance {max_rain_prob}%)."
    )
    return (
        f"{city_name} is currently experiencing {current.condition.lower()} conditions at {current.temperature_c:.1f}°C "
        f"(feels like {current.feels_like_c:.1f}°C) with {current.humidity_pct}% humidity. "
        f"Today's temperatures range from {temp_min:.1f}°C to {temp_max:.1f}°C, with UV peaking at {peak_uv:.1f}. "
        f"{rain_note}"
    )


def generate_ai_summary(
    config: AppConfig,
    current: CurrentWeather,
    hourly: list[HourlyForecastEntry],
    temp_min: float,
    temp_max: float,
    air_quality: AirQualityData | None,
) -> tuple[str, str]:
    """Generate an optional Groq AI summary; fall back cleanly to deterministic summary."""
    fallback = _generate_deterministic_summary(config.city_name, current, hourly, temp_min, temp_max)
    if not config.has_groq_key:
        return fallback, "Rule-based Analysis"

    max_rain_prob = max(h.rain_probability_pct for h in hourly)
    total_rain = round(sum(h.rainfall_mm for h in hourly), 1)
    peak_uv = max(h.uv_index for h in hourly)
    max_wind = max(h.wind_speed_kmh for h in hourly)
    aqi_line = (
        f"US AQI: {air_quality.us_aqi} ({air_quality.category}), PM2.5: {air_quality.pm2_5} ug/m3"
        if air_quality
        else "Air quality: Not configured"
    )

    prompt = (
        "Write a concise, professional 2-3 sentence morning weather executive summary for "
        f"{config.city_name} using ONLY these verified metrics (do not invent any numbers):\n"
        f"- Current: {current.condition}, {current.temperature_c:.1f}C (feels like {current.feels_like_c:.1f}C), "
        f"humidity {current.humidity_pct}%, wind {current.wind_speed_kmh:.1f} km/h, cloud cover {current.cloud_cover_pct}%\n"
        f"- Today's Min/Max: {temp_min:.1f}C / {temp_max:.1f}C\n"
        f"- Next 24h peak rain probability: {max_rain_prob}%, total rainfall: {total_rain:.1f} mm\n"
        f"- Next 24h peak UV index: {peak_uv:.1f}, peak wind: {max_wind:.1f} km/h\n"
        f"- {aqi_line}\n"
        "Focus on practical comfort and commuter readiness."
    )

    try:
        response = requests.post(
            GROQ_API_URL,
            headers={
                "Authorization": f"Bearer {config.groq_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": config.groq_model,
                "messages": [
                    {
                        "role": "system",
                        "content": "You are a precise meteorology briefing writer. Never fabricate metrics.",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.3,
                "max_tokens": 180,
            },
            timeout=config.request_timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        content = (
            data.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
            .strip()
        )
        if content:
            return content, f"Groq AI ({config.groq_model})"
    except Exception as exc:
        logger.warning("Groq AI summary failed (falling back to deterministic summary): %s", exc)

    return fallback, "Rule-based Analysis"


def build_weather_guidance(
    config: AppConfig,
    current: CurrentWeather,
    hourly: list[HourlyForecastEntry],
    temp_min: float,
    temp_max: float,
    air_quality: AirQualityData | None,
) -> WeatherGuidance:
    """Derive all practical advisories and alerts from verified weather data."""
    max_rain_prob = max(h.rain_probability_pct for h in hourly)
    total_rain = round(sum(h.rainfall_mm for h in hourly), 1)
    peak_uv = max([current.uv_index] + [h.uv_index for h in hourly])
    peak_wind = max([current.wind_speed_kmh] + [h.wind_speed_kmh for h in hourly])
    peak_feels = max(h.feels_like_c for h in hourly)

    # 1. Umbrella recommendation
    if total_rain >= 2.0 or max_rain_prob >= 60 or current.rainfall_mm > 0:
        umbrella_status = "Yes — Carry an Umbrella"
        umbrella_reason = (
            f"Rain probability reaches {max_rain_prob}% with {total_rain:.1f} mm projected over the next 24 hours."
        )
    elif max_rain_prob >= 30 or total_rain > 0.2:
        umbrella_status = "Recommended (Compact Umbrella)"
        umbrella_reason = (
            f"Moderate rain chance ({max_rain_prob}% peak) suggests passing showers are possible."
        )
    else:
        umbrella_status = "Not Needed for Rain"
        if peak_uv >= 7:
            umbrella_reason = (
                f"Rain risk is low ({max_rain_prob}% max), though an umbrella can double as shade during peak UV ({peak_uv:.1f})."
            )
        else:
            umbrella_reason = f"Dry conditions expected across the next 24 hours (max rain chance {max_rain_prob}%)."

    # 2. Travel guidance
    if total_rain >= 10.0 or any(h.weather_code in (95, 96, 99) for h in hourly):
        travel_guidance = (
            "Expect wet roads, slower traffic, and reduced visibility during rain or storm spells. "
            "Allow extra buffer time for commutes across Coimbatore."
        )
    elif max_rain_prob >= 45:
        travel_guidance = (
            "Generally manageable travel conditions with intermittent shower possibilities. "
            "Plan errands earlier in dry windows and watch for slick patches."
        )
    elif peak_feels >= 36.0:
        travel_guidance = (
            "Dry roads and clear visibility, but afternoon heat will feel intense. "
            "Prefer morning or late-afternoon travel windows."
        )
    else:
        travel_guidance = (
            "Smooth travel conditions expected with dry roads, comfortable visibility, and mild winds."
        )

    # 3. Car & Bike suggestions
    if total_rain >= 2.0 or max_rain_prob >= 55:
        car_suggestion = (
            "Check wiper blades and defogger before heading out; keep safe braking distance on wet asphalt "
            "and avoid waterlogged underpasses."
        )
        bike_suggestion = (
            "Carry a waterproof raincoat (avoid loose ponchos in wind), wear a full-face helmet with clear visor, "
            "and slow down over painted road markings and puddles."
        )
    elif peak_wind >= 28.0:
        car_suggestion = (
            "Favorable driving conditions; stay alert for crosswinds on open stretches like Avinashi Road and bypasses."
        )
        bike_suggestion = (
            f"Wind speeds up to {peak_wind:.1f} km/h may create crosswind gusts—grip handlebars firmly and secure loose bags."
        )
    else:
        car_suggestion = (
            "Good driving visibility throughout the day. Use sunshades if parking outdoors during peak midday sun."
        )
        bike_suggestion = (
            "Comfortable two-wheeler riding conditions. Wear UV-protective eyewear and breathable riding gloves during midday hours."
        )

    # 4. Clothing recommendations
    clothing_parts: list[str] = []
    if temp_max >= 31.0 or peak_feels >= 33.0:
        clothing_parts.append("Wear lightweight, breathable cotton or linen clothing in light colors")
    elif temp_max >= 25.0:
        clothing_parts.append("Comfortable breathable cotton or smart-casual layers work well today")
    else:
        clothing_parts.append("Wear comfortable full-sleeve cotton or light layered clothing")

    if temp_min <= 21.0:
        clothing_parts.append(f"carry a light jacket or shawl for early morning/late night ({temp_min:.1f}°C low)")
    if max_rain_prob >= 45 or total_rain >= 1.0:
        clothing_parts.append("opt for quick-dry footwear or water-resistant sandals")
    if peak_uv >= 6.0:
        clothing_parts.append("add sunglasses and a wide-brimmed cap or scarf outdoors")
    clothing_recommendation = "; ".join(clothing_parts) + "."

    # 5. Health & UV precautions
    uv_hours = [h for h in hourly if h.uv_index >= 6.0]
    if uv_hours:
        uv_window = f"{uv_hours[0].time_label}–{uv_hours[-1].time_label}"
        uv_text = (
            f"Peak UV reaches {peak_uv:.1f} ({_classify_uv(peak_uv)}). "
            f"Apply broad-spectrum SPF 30+ sunscreen and limit direct sun exposure between {uv_window}."
        )
    else:
        uv_text = f"UV levels remain moderate to low (peak {peak_uv:.1f}); standard sun care is sufficient."

    if peak_feels >= 34.0 or current.humidity_pct >= 75:
        hydration_text = (
            f" High humidity ({current.humidity_pct}%) and feels-like temperatures up to {peak_feels:.1f}°C "
            "increase fluid loss—drink water regularly."
        )
    else:
        hydration_text = " Maintain regular hydration throughout the day."

    aqi_text = ""
    if air_quality:
        if air_quality.us_aqi > 100:
            aqi_text = (
                f" Air quality is {air_quality.category} (US AQI {air_quality.us_aqi}); "
                "sensitive groups should reduce heavy outdoor exertion."
            )
        else:
            aqi_text = f" Air quality is {air_quality.category} (US AQI {air_quality.us_aqi})."

    health_uv_precautions = f"{uv_text}{hydration_text}{aqi_text}"

    # 6. Best time to go outside (score waking hours)
    waking_hours = [h for h in hourly if 6 <= h.time_ist.hour <= 21]
    if waking_hours:
        best_hour = max(waking_hours, key=_score_outdoor_hour)
        best_idx = hourly.index(best_hour)
        end_hour = hourly[min(best_idx + 2, len(hourly) - 1)]
        best_time_window = f"{best_hour.time_label} – {end_hour.time_label}"
        best_time_reason = (
            f"Offers the best balance of comfort (~{best_hour.temperature_c:.1f}°C, "
            f"rain chance {best_hour.rain_probability_pct}%, UV {best_hour.uv_index:.1f}, "
            f"wind {best_hour.wind_speed_kmh:.1f} km/h)."
        )
    else:
        best_time_window = "6:30 AM – 8:30 AM"
        best_time_reason = "Early morning typically offers cooler temperatures and lighter traffic."

    # 7. Alerts & Executive Summary
    alerts = _build_alerts(current, hourly, air_quality)
    executive_summary, summary_source = generate_ai_summary(
        config, current, hourly, temp_min, temp_max, air_quality
    )

    return WeatherGuidance(
        executive_summary=executive_summary,
        summary_source=summary_source,
        travel_guidance=travel_guidance,
        umbrella_status=umbrella_status,
        umbrella_reason=umbrella_reason,
        car_suggestion=car_suggestion,
        bike_suggestion=bike_suggestion,
        clothing_recommendation=clothing_recommendation,
        health_uv_precautions=health_uv_precautions,
        best_time_window=best_time_window,
        best_time_reason=best_time_reason,
        alerts=alerts,
    )


def get_coimbatore_weather_briefing(config: AppConfig) -> WeatherBriefing:
    """Fetch, validate, and assemble the complete Coimbatore weather briefing."""
    now_ist = datetime.now(IST_TIMEZONE)
    raw_weather = fetch_open_meteo_weather(config)
    current, hourly_24h, temp_min, temp_max, sunrise, sunset = parse_weather_response(
        raw_weather,
        now_ist=now_ist,
    )
    air_quality = fetch_air_quality(config)
    guidance = build_weather_guidance(
        config=config,
        current=current,
        hourly=hourly_24h,
        temp_min=temp_min,
        temp_max=temp_max,
        air_quality=air_quality,
    )

    return WeatherBriefing(
        city_name=config.city_name,
        generated_at=now_ist,
        temp_min_c=temp_min,
        temp_max_c=temp_max,
        sunrise_time=sunrise,
        sunset_time=sunset,
        current=current,
        hourly_24h=hourly_24h,
        air_quality=air_quality,
        guidance=guidance,
    )
