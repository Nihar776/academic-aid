# DBATU Watcher (v2.0)

A university examination and document tracking system for **Dr. Babasaheb Ambedkar Technological University (DBATU)**.

Monitors university notice boards, examination sections, time tables, academic calendars, and syllabi. Automatically delivers **Discord Rich Embeds** (and/or Telegram alerts) for newly published notices, exam circulars, and revised/replaced timetable PDFs.

---

## ✨ Features

- **Resilient Web Scraping**:
  - Robust content extraction that never breaks on WordPress / Elementor layout changes.
  - Correctly parses `<details>` & `<summary>` accordions (e.g. branch-wise timetable panels) to extract exact department and semester names.
  - Analyzes **Students' Notice Board** and **Examination Section** cards with published dates and status tags.
  - Recursively follows subpages matching `follow_pages_regex` to discover nested timetable files.
- **Presentable Discord Rich Embeds**:
  - Color-coded borders based on alert type:
    - 🟢 Emerald Green for new notices/documents.
    - 🟣 Indigo / Purple for priority items matching your branch/semester filter.
    - 🟠 Amber / Orange for revised or silently replaced PDFs.
    - 🔴 Red for scraper health alerts.
    - 🔵 Blue for baseline setup & diagnostics.
  - Grouped fields by department, branch, or category.
  - Clean hyperlinks, published dates, and relevance badges (`⭐`).
  - Supports role/user pings (`DISCORD_MENTION`) placed outside the embed for seamless notifications.
  - Direct PDF file attachments for priority alerts (under 8MB).
- **Comprehensive Tracing & Diagnostics**:
  - Every run generates a unique **Trace ID** (e.g., `trc_20261129_162713_60ac`).
  - Measures per-page request latency (ms), HTTP response codes, and payload bytes.
  - Persistent run history saved to `state/trace_history.json` (last 50 runs).
  - CLI commands to view run history and live tracing logs.
- **Flexible Scheduling**:
  - **GitHub Actions**: 4 times daily during active university hours (`09:30, 13:30, 17:30, 21:30 IST`).
  - **Built-in Daemon**: `python watcher.py --daemon --interval 60` for local servers or VPS.
  - **System Cron**: Ready-to-use schedule in `crontab.sample`.
  - **Windows Task Scheduler**: Scripts provided (`run_watcher.bat` and `run_watcher.ps1`).

---

## 🚀 Quick Setup

### 1. Requirements

Install Python 3.10+ dependencies:

```bash
pip install -r requirements.txt
```

### 2. Discord Webhook Setup

1. Open your Discord server and navigate to your alerts channel (e.g., `#dbatu-alerts`).
2. Go to **Channel Settings** ⚙️ ➔ **Integrations** ➔ **Webhooks** ➔ **New Webhook**.
3. Name it "DBATU Watcher" and copy the **Webhook URL**.
4. Set the environment variable:
   - **Linux / macOS**:
     ```bash
     export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
     export DISCORD_MENTION="@everyone"  # Optional: role or user ping
     ```
   - **Windows (PowerShell)**:
     ```powershell
     $env:DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
     $env:DISCORD_MENTION="@everyone"
     ```

### 3. Verify Discord Presentation & Embeds

Preview the rich embed styling right in your terminal:
```bash
python watcher.py --preview-discord
```

Send a live test card directly to your Discord channel:
```bash
python watcher.py --test-discord
```

---

## 🛠️ CLI Reference

| Command | Description |
|---|---|
| `python watcher.py` | Normal run: scrapes pages, compares state, and delivers alerts. |
| `python watcher.py --dry-run` | Safe test run: fetches and parses without saving state or alerting. |
| `python watcher.py --trace` (or `-v`) | Verbose mode: prints step-by-step HTTP timing, DOM parsing, and filter decisions. |
| `python watcher.py --history` | Displays an ASCII table of recent execution traces and performance metrics. |
| `python watcher.py --preview-discord` | Prints the rich embed format and raw JSON payload in terminal. |
| `python watcher.py --test-discord` | Dispatches a live test card to your Discord webhook. |
| `python watcher.py --daemon --interval 60` | Runs continuously in the background, checking every N minutes. |

---

## ⚙️ Configuration (`config.yaml`)

Edit `config.yaml` to specify which sections of DBATU to track:

```yaml
pages:
  - name: "Students' Notice Board"
    url: "https://dbatu.ac.in/students-notice-board/"
    follow_pages_regex: "(?i)(time[-_ ]?tables?|timetable|examination|exam-form|notice|circular)"
    relevant_regex: "(?i)(computer|cse|b[-_ ]?tech|time[-_ ]?table|exam|academic|calendar|circular)"
    max_subpages: 10

  - name: "Examination Section"
    url: "https://dbatu.ac.in/exam-section1/"
    follow_pages_regex: "(?i)(time[-_ ]?tables?|timetable|examination|regular-supplementary)"
    relevant_regex: "(?i)(computer|cse|b[-_ ]?tech|time[-_ ]?table|exam)"
    max_subpages: 10

  - name: "Exam Time Tables (Winter 2026)"
    url: "https://dbatu.ac.in/winter-2026-examination-time-tables/"
    relevant_regex: "(?i)(DBATU_Time_Table_Sem_(3|4)_|computer|11245|combined)"

  - name: "Academic Calendar"
    url: "https://dbatu.ac.in/academic-calendar/"
    exclude_regex: "(?i)pharm|architect"
    relevant_regex: "(?i)engg|engineering|ug courses"

  - name: "Syllabus"
    url: "https://dbatu.ac.in/syllabus-2/"
    follow_pages_regex: "(?i)syllabus"
    relevant_regex: "(?i)computer|comp[-_ ]?sci|cse"
```

### Config Options:
- `relevant_regex`: Documents matching this receive priority ⭐ indicators and are uploaded directly to Discord as file attachments.
- `include_regex` / `exclude_regex`: Noise filters tested on URL, title, and section.
- `follow_pages_regex`: Automatically follows subpages (e.g. notices linking to timetable tables) and harvests their PDFs.
- `detect_replaced_files`: Compares remote file signatures (`Last-Modified`, `Content-Length`, `ETag`) to catch revised PDFs published under the same link.

---

## ⏰ Cronjob & Automation

### 1. GitHub Actions (Free Cloud Cron)
The workflow in `.github/workflows/watch.yml` runs automatically:
- **Monday – Saturday**: 09:30, 13:30, 17:30, 21:30 IST (`0 4,8,12,16 * * 1-6` UTC).
- **Sunday**: 11:30 IST (`0 6 * * 0` UTC).
- Supports manual execution via **Run workflow** with options for `dry_run`, `trace`, or `test_discord`.
- Automatically commits updated state (`state/seen.json`) and audit logs (`state/trace_history.json`).

### 2. Linux / VPS Cron
See `crontab.sample` for schedule presets:
```bash
# Example: 4 times daily
30 9,13,17,21 * * 1-6 cd /opt/dbatu-watcher && python3 watcher.py >> watcher.log 2>&1
```

### 3. Windows Task Scheduler
Use the included `run_watcher.bat` or `run_watcher.ps1` in Windows Task Scheduler:
1. Open Task Scheduler ➔ **Create Basic Task**.
2. Trigger: Daily or recurring.
3. Action: Start a program ➔ browse to `run_watcher.bat`.

---

## 🔍 State & Tracing

- `state/seen.json`: Keeps a record of previously discovered URLs, signatures, and timestamps to avoid redundant notifications.
- `state/trace_history.json`: Stores diagnostic metrics for the last 50 runs. Run `python watcher.py --history` to view.
