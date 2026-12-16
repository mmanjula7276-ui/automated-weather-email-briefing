# Automated Weather Email Briefing System (Coimbatore, India)

A production-ready Python application that fetches real-time weather and 24-hour forecast data for **Coimbatore, Tamil Nadu, India** (`11.0168° N, 76.9558° E`, `Asia/Kolkata`) from the **Open-Meteo API**, builds practical commuter and health advisories (with optional **Groq AI** executive summaries and **Open-Meteo Air Quality** metrics), renders a responsive HTML email, and delivers it to your Gmail inbox via **Gmail SMTP**.

## Project Structure

```text
weather_email_project/
├── main.py                # CLI runner, logging, lock & duplicate-email prevention
├── weather_service.py     # Open-Meteo weather/AQI fetch, validation & advisory engine
├── email_service.py       # Jinja2 HTML/plain-text rendering & Gmail SMTP delivery
├── email_template.html    # Responsive HTML email template
├── config.py              # Environment config loader & credential validation
├── .env.example           # Template for environment variables
├── requirements.txt       # Python dependencies
├── README.md              # Setup, testing, and Windows Task Scheduler guide
└── tests/
    └── test_weather_email.py
```

## Features

- **Real-time Weather & 24-Hour Forecast (Open-Meteo)**: Current condition, temperature, feels-like temperature, relative humidity, rain probability, rainfall, cloud cover, wind speed, UV index, and next 24 hours aligned to IST.
- **Optional Air Quality (Open-Meteo Air Quality API)**: US AQI, PM2.5, and PM10 when `ENABLE_AIR_QUALITY=true`.
- **Optional AI Executive Summary (Groq API)**: Enhances the header summary when `GROQ_API_KEY` is configured; automatically falls back to deterministic rule-based summaries if unset or unavailable.
- **10-Section Responsive Email**: Header, Alerts, Current Conditions, Umbrella Recommendation, Travel Guidance, Car & Bike Suggestions, Clothing Recommendations, Health & UV Precautions, Best Time to Go Outside, and 24-Hour Forecast Table.
- **Duplicate Prevention**: Scheduled runs record the IST date in `state/run_state.json` after SMTP confirms delivery and use an exclusive lock file (`state/briefing.lock`) to prevent duplicate emails on the same day.

---

## 1. Setup & Installation

Open PowerShell inside `weather_email_project/`:

```powershell
# Create a virtual environment (Python 3.11+ recommended)
python -m venv .venv

# Activate the virtual environment
.\.venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt
```

## 2. Configure Gmail App Password & `.env`

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Generate a **Gmail App Password** (never use your normal Gmail password):
   - Go to your Google Account -> **Security** -> enable **2-Step Verification** (if not enabled).
   - Open **App passwords** -> create a new app password (e.g., name it `Coimbatore Weather Bot`).
   - Copy the 16-character password.
3. Edit `.env` with your real values:
   ```env
   SENDER_EMAIL=your_email@gmail.com
   SENDER_PASSWORD=abcd efgh ijkl mnop
   RECEIVER_EMAIL=recipient_email@gmail.com
   ```
   *(Optional)* Add `GROQ_API_KEY=...` for AI-enhanced summaries.

---

## 3. Running & Testing

### Preview Without Sending an Email (Dry Run)
Fetches live Open-Meteo weather data and saves the rendered HTML email to `logs/latest_preview.html`:
```powershell
.\.venv\Scripts\python.exe main.py --dry-run
```

### Verify Gmail SMTP Connection (Without Sending)
```powershell
.\.venv\Scripts\python.exe main.py --check-smtp
```

### Manual Email Delivery
Bypasses the daily scheduled duplicate guard and sends immediately:
```powershell
.\.venv\Scripts\python.exe main.py --manual
```

### Scheduled Run Mode (Once Per Day)
```powershell
.\.venv\Scripts\python.exe main.py
```

### Run Automated Test Suite
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## 4. Configure Daily 7:00 AM IST Automation (Windows Task Scheduler)

### Option A: Using PowerShell (`schtasks` / `Register-ScheduledTask`)

Run PowerShell **as Administrator** (or for your current user if running while logged in) and adjust the paths if your folder is elsewhere:

```powershell
$ProjectDir = "C:\Users\mmanj\OneDrive\Documents\GEN AI\DAY7\weather_email_project"
$PythonExe  = "$ProjectDir\.venv\Scripts\python.exe"
$ScriptPath = "$ProjectDir\main.py"

$Action    = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$ScriptPath`"" -WorkingDirectory $ProjectDir
$Trigger   = New-ScheduledTaskTrigger -Daily -At 7:00AM
$Settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

Register-ScheduledTask -TaskName "CoimbatoreDailyWeatherBriefing" -Action $Action -Trigger $Trigger -Settings $Settings -Description "Sends daily Coimbatore weather briefing email at 7:00 AM IST"
```

> **Note:** Make sure your Windows system timezone is set to **(UTC+05:30) Chennai, Kolkata, Mumbai, New Delhi** so `7:00 AM` matches `7:00 AM IST`. `-StartWhenAvailable` ensures that if your PC was asleep at 7:00 AM, it runs as soon as it wakes up, while `main.py` prevents duplicate emails if it already ran today.

### Option B: Task Scheduler GUI (`taskschd.msc`)

1. Press `Win + R`, type `taskschd.msc`, and press Enter.
2. Click **Create Task...** (in the right Actions pane).
3. **General** tab:
   - Name: `CoimbatoreDailyWeatherBriefing`
   - Choose **Run whether user is logged on or not** (or **Run only when user is logged on**).
4. **Triggers** tab -> **New...**:
   - Begin the task: **On a schedule** -> **Daily**
   - Start time: **7:00:00 AM** -> Recur every **1** days -> **OK**.
5. **Actions** tab -> **New...**:
   - Action: **Start a program**
   - Program/script: `C:\Users\mmanj\OneDrive\Documents\GEN AI\DAY7\weather_email_project\.venv\Scripts\python.exe`
   - Add arguments: `main.py`
   - Start in: `C:\Users\mmanj\OneDrive\Documents\GEN AI\DAY7\weather_email_project`
6. **Settings** tab:
   - Check **Run task as soon as possible after a scheduled start is missed**.
   - Check **If the task fails, restart every 5 minutes** (up to 3 attempts).
7. Click **OK** to save, then right-click the task -> **Run** to verify!
