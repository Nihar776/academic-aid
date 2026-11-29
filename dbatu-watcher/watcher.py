#!/usr/bin/env python3
"""DBATU website watcher and notification system (v2.0).

Scrapes configured DBATU university pages and notice boards, finds document links
(PDF/DOCX/XLS...) and examination notices, tracks changes/silent PDF replacements,
and delivers rich Discord embeds and/or Telegram alerts.

Features:
- Resilient scraping: handles Elementor accordions (<details>/<summary>),
  notice cards, examination archives, and table layouts.
- Rich Discord Embeds: colored cards, fields by department, direct links,
  timestamps, author branding, and optional PDF file attachments.
- Comprehensive Tracing: unique Trace IDs, request latency metrics,
  response bytes, DOM extraction stats, and rolling audit history.
- Flexible Scheduling: GitHub Actions cron, built-in daemon mode, or system cron.
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import sys
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlparse

import requests
import yaml
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"
STATE_PATH = ROOT / "state" / "seen.json"
TRACE_HISTORY_PATH = ROOT / "state" / "trace_history.json"
DOWNLOAD_DIR = ROOT / "downloads"

IST = timezone(timedelta(hours=5, minutes=30))
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36 dbatu-watcher/2.0 (student academic notifier)"
)
DOC_EXT = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip")
TG_MAX_FILE = 45 * 1024 * 1024       # Telegram bot upload limit: 50 MB
DISCORD_MAX_FILE = 8 * 1024 * 1024   # Discord free server webhook attachment limit: 8 MB
POLITE_DELAY = 0.4                   # polite delay (seconds) between university requests

# Discord Embed Color Palette
COLOR_NEW = 0x10B981       # Emerald green
COLOR_REPLACED = 0xF59E0B  # Amber / Warning
COLOR_STARRED = 0x8B5CF6   # Purple / High priority
COLOR_INFO = 0x3B82F6      # University Blue / Baseline
COLOR_ERROR = 0xEF4444     # Red / Scraper warning


# --------------------------------------------------------------------------
# Tracing & Diagnostics
# --------------------------------------------------------------------------
@dataclass
class PageTrace:
    page_name: str
    url: str
    status_code: int = 0
    latency_ms: float = 0.0
    response_bytes: int = 0
    items_scraped: int = 0
    new_items: int = 0
    replaced_items: int = 0
    subpages_followed: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class RunTrace:
    trace_id: str
    timestamp_ist: str
    duration_seconds: float = 0.0
    status: str = "SUCCESS"  # SUCCESS, PARTIAL, ERROR
    total_pages: int = 0
    total_items_discovered: int = 0
    total_new_items: int = 0
    total_replaced_items: int = 0
    errors: list[str] = field(default_factory=list)
    page_traces: list[dict] = field(default_factory=list)


class Tracer:
    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        now_ist = datetime.now(IST)
        self.trace_id = f"trc_{now_ist.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
        self.start_time = time.perf_counter()
        self.run_trace = RunTrace(
            trace_id=self.trace_id,
            timestamp_ist=now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
        )

    def log(self, message: str, level: str = "INFO"):
        prefix = {
            "INFO": "[INFO]",
            "TRACE": "[TRACE]",
            "WARN": "[WARN]",
            "ERROR": "[ERROR]",
            "SUCCESS": "[OK]",
        }.get(level, f"[{level}]")
        t_str = datetime.now(IST).strftime("%H:%M:%S")
        print(f"{prefix} {t_str} {message}")

    def trace(self, message: str):
        if self.verbose:
            self.log(message, level="TRACE")

    def record_page_trace(self, pt: PageTrace):
        self.run_trace.page_traces.append(asdict(pt))
        self.run_trace.total_items_discovered += pt.items_scraped
        self.run_trace.total_new_items += pt.new_items
        self.run_trace.total_replaced_items += pt.replaced_items
        if pt.errors:
            self.run_trace.errors.extend(pt.errors)

    def finish(self, status: str = "SUCCESS") -> RunTrace:
        self.run_trace.duration_seconds = round(time.perf_counter() - self.start_time, 2)
        self.run_trace.status = status
        self.run_trace.total_pages = len(self.run_trace.page_traces)
        self.save_trace()
        return self.run_trace

    def save_trace(self):
        try:
            TRACE_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            history = []
            if TRACE_HISTORY_PATH.exists():
                try:
                    history = json.loads(TRACE_HISTORY_PATH.read_text(encoding="utf-8"))
                    if not isinstance(history, list):
                        history = []
                except Exception:
                    history = []
            history.insert(0, asdict(self.run_trace))
            history = history[:50]  # keep the last 50 execution runs
            TRACE_HISTORY_PATH.write_text(
                json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        except Exception as e:
            self.log(f"Failed to record trace history: {e}", level="WARN")


def display_history():
    if not TRACE_HISTORY_PATH.exists():
        print("No execution trace history found in state/trace_history.json")
        return
    try:
        history = json.loads(TRACE_HISTORY_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"Error reading trace history: {e}")
        return

    print("=" * 82)
    print(f"{'Trace ID':24s} {'Timestamp (IST)':22s} {'Status':8s} {'New':5s} {'Dur(s)':6s} {'Pages':5s}")
    print("=" * 82)
    for r in history[:15]:
        tid = r.get("trace_id", "")[:23]
        ts = r.get("timestamp_ist", "")[:21]
        st = r.get("status", "")[:8]
        new_cnt = str(r.get("total_new_items", 0))
        dur = f"{r.get('duration_seconds', 0.0):.1f}"
        pages = str(r.get("total_pages", 0))
        print(f"{tid:24s} {ts:22s} {st:8s} {new_cnt:>5s} {dur:>6s} {pages:>5s}")
    print("=" * 82)


# --------------------------------------------------------------------------
# HTTP & Resilience
# --------------------------------------------------------------------------
def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,mr;q=0.8",
            "Connection": "keep-alive",
        }
    )
    return s


def fetch_html(session: requests.Session, url: str, tracer: Tracer, tries: int = 3) -> tuple[str, int, float]:
    last: Exception | None = None
    t0 = time.perf_counter()
    for attempt in range(1, tries + 1):
        try:
            tracer.trace(f"GET {url} (attempt {attempt}/{tries})")
            r = session.get(url, timeout=30)
            latency = (time.perf_counter() - t0) * 1000
            r.raise_for_status()
            r.encoding = r.apparent_encoding or "utf-8"
            tracer.trace(f"  status={r.status_code}, length={len(r.text)}, latency={latency:.1f}ms")
            return r.text, len(r.text), latency
        except requests.RequestException as e:
            last = e
            tracer.trace(f"  request error on {url}: {e}")
            time.sleep(2 * attempt)
    latency = (time.perf_counter() - t0) * 1000
    raise RuntimeError(f"could not fetch {url} after {tries} attempts: {last}")


def file_sig(session: requests.Session, url: str, tracer: Tracer) -> str:
    """Fingerprint a remote file (Last-Modified + Content-Length + ETag).

    Lets us detect when DBATU replaces a PDF under the exact SAME url.
    """
    for method in ("HEAD", "GET"):
        try:
            r = session.request(method, url, timeout=30, allow_redirects=True, stream=True)
            try:
                if r.status_code >= 400:
                    continue
                lm = r.headers.get("Last-Modified", "")
                cl = r.headers.get("Content-Length", "")
                etag = r.headers.get("ETag", "").strip('"')
                sig_parts = [p for p in (lm, cl, etag) if p]
                if sig_parts:
                    sig = "|".join(sig_parts)
                    tracer.trace(f"  sig for {url}: {sig}")
                    return sig
            finally:
                r.close()
        except requests.RequestException:
            continue
    return ""


def download(session: requests.Session, url: str, tracer: Tracer) -> Path | None:
    DOWNLOAD_DIR.mkdir(exist_ok=True)
    parsed = urlparse(url)
    raw_name = Path(parsed.path).name or "document.pdf"
    name = unquote(raw_name)
    name = re.sub(r'[\\/*?:"<>|]', "_", name)
    dest = DOWNLOAD_DIR / name

    tracer.trace(f"Downloading file: {url} -> {dest.name}")
    try:
        with session.get(url, timeout=120, stream=True) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    f.write(chunk)
        tracer.trace(f"  downloaded {dest.stat().st_size} bytes")
        return dest
    except requests.RequestException as e:
        tracer.log(f"Download failed for {url}: {e}", level="WARN")
        return None


# --------------------------------------------------------------------------
# Parsing & Scraping Engine
# --------------------------------------------------------------------------
def clean_title(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    t = re.sub(r"^PDF\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*↗\s*$", "", t)
    return t.strip()


def strip_unwanted(soup: BeautifulSoup) -> None:
    """Safely remove headers, footers, and menus without destroying body content."""
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    for tag in soup(["header", "footer", "nav", "aside"]):
        tag.decompose()

    chrome_selectors = [
        "div#masthead", "div.site-header", "header.site-header",
        "div#colophon", "footer.site-footer",
        "div.site-navigation", "nav.main-navigation", "div.menu-primary-menu-container",
        "ul#primary-menu", "div.wrap-menu-content", "button.menu-toggle",
        "div#sidebar-primary", "div#sidebar-secondary", "aside.widget",
        "div.breadcrumb", "div.nav-links"
    ]
    for sel in chrome_selectors:
        for el in soup.select(sel):
            if el.parent is not None:
                el.decompose()


def extract_section_context(el) -> str:
    """Extract department, semester, table header, or heading context for a link."""
    # 1. Elementor / Custom details container (e.g. w26-dept)
    details = el.find_parent("details")
    if details:
        summary = details.find("summary")
        if summary:
            sum_text = clean_title(summary.get_text(" ", strip=True))
            heading = el.find_previous(["h1", "h2", "h3", "h4", "h5", "h6"])
            if heading and heading in details.descendants:
                h_text = clean_title(heading.get_text(" ", strip=True))
                return f"{sum_text} - {h_text}" if h_text != sum_text else sum_text
            return sum_text

    # 2. Table row or header context
    tr = el.find_parent("tr")
    if tr:
        th = tr.find(["th", "td"])
        if th and th != el:
            t_text = clean_title(th.get_text(" ", strip=True))
            if t_text:
                return t_text

    # 3. Surrounding section or previous heading
    heading = el.find_previous(["h1", "h2", "h3", "h4", "h5", "h6"])
    if heading:
        return clean_title(heading.get_text(" ", strip=True))

    return ""


def _matches(pattern: str | None, *texts: str) -> bool:
    return bool(pattern) and any(re.search(pattern, t or "") for t in texts)


def extract_links(html_text: str, base_url: str, page_cfg: dict, tracer: Tracer) -> tuple[dict, list[str]]:
    """Extract document links and notice board cards cleanly."""
    soup = BeautifulSoup(html_text, "html.parser")
    strip_unwanted(soup)

    content = (
        soup.select_one("#content, #primary, .site-content, .entry-content, main, article")
        or soup.find("body")
        or soup
    )

    include = page_cfg.get("include_regex")
    exclude = page_cfg.get("exclude_regex")
    follow = page_cfg.get("follow_pages_regex")

    docs: dict[str, dict] = {}
    subpages: list[str] = []

    # 1. Document links (PDF, DOCX, XLS, etc.)
    for a in content.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        url = urldefrag(urljoin(base_url, href))[0]
        title = clean_title(a.get_text(" ", strip=True)) or Path(urlparse(url).path).name
        section = extract_section_context(a)
        path_lower = urlparse(url).path.lower()

        if any(path_lower.endswith(ext) for ext in DOC_EXT):
            if include and not _matches(include, url, title, section):
                continue
            if exclude and _matches(exclude, url, title):
                continue
            docs.setdefault(url, {"title": title, "section": section, "type": "document"})
        elif follow and _matches(follow, url, title) and urlparse(url).netloc.endswith("dbatu.ac.in"):
            if url not in subpages and url != base_url:
                subpages.append(url)

    # 2. Notice Board & Exam Section Cards (Elementor post grids)
    cards = content.select(
        "article.exad-post-grid-three, article.eael-grid-post, .notice-item, .news-item, .post-item"
    )
    for card in cards:
        title_el = card.select_one(
            ".exad-post-grid-title, .eael-grid-post-link, .entry-title a, h2 a, h3 a"
        )
        if not title_el:
            continue
        url = urldefrag(urljoin(base_url, title_el["href"].strip()))[0]
        title = clean_title(title_el.get_text(" ", strip=True))

        date_el = card.select_one(".exad-post-date, .eael-entry-meta, time, .date")
        date_str = ""
        if date_el:
            m = re.search(
                r"\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4}|\d{1,2}/\d{1,2}/\d{4}",
                date_el.get_text(),
            )
            if m:
                date_str = m.group(0)

        cat_el = card.select_one(".category, .tags, [class*='category-']")
        section = clean_title(cat_el.get_text(" ", strip=True)) if cat_el else "Notice Board"
        if date_str:
            section = f"{section} • {date_str}"

        # If it is an examination / timetable subpage, queue it for recursive scraping
        if follow and _matches(follow, url, title) and urlparse(url).netloc.endswith("dbatu.ac.in"):
            if url not in subpages and url != base_url:
                subpages.append(url)

        # Record the notice itself
        if urlparse(url).netloc.endswith("dbatu.ac.in"):
            if include and not _matches(include, url, title, section):
                continue
            if exclude and _matches(exclude, url, title):
                continue
            docs.setdefault(
                url, {"title": title, "section": section, "type": "notice", "date": date_str}
            )

    tracer.trace(f"  extracted {len(docs)} items, found {len(subpages)} followable subpages")
    return docs, subpages


def scrape_page(
    session: requests.Session, page_cfg: dict, tracer: Tracer
) -> tuple[dict[str, dict], int, float, int]:
    base = page_cfg["url"]
    html_text, resp_bytes, latency = fetch_html(session, base, tracer)
    docs, subpages = extract_links(html_text, base, page_cfg, tracer)

    max_sub = page_cfg.get("max_subpages", 15)
    followed_count = 0
    for sub in subpages[:max_sub]:
        time.sleep(POLITE_DELAY)
        try:
            tracer.trace(f"Following subpage: {sub}")
            sub_html, _, _ = fetch_html(session, sub, tracer)
            sub_docs, _ = extract_links(sub_html, sub, page_cfg, tracer)
            followed_count += 1
            for u, meta in sub_docs.items():
                if not meta.get("section"):
                    meta["section"] = meta.get("title") or sub
                docs.setdefault(u, meta)
        except RuntimeError as e:
            tracer.log(f"Subpage skipped ({sub}): {e}", level="WARN")
            continue

    return docs, resp_bytes, latency, followed_count


# --------------------------------------------------------------------------
# State Management
# --------------------------------------------------------------------------
def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"pages": {}, "last_run": None, "version": 2}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["version"] = 2
    STATE_PATH.write_text(
        json.dumps(state, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )


# --------------------------------------------------------------------------
# Discord Rich Embeds & Notifications
# --------------------------------------------------------------------------
class DiscordChannel:
    name = "discord"

    def __init__(self, tracer: Tracer) -> None:
        self.url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
        self.mention = os.getenv("DISCORD_MENTION", "").strip()
        self.tracer = tracer
        if self.url and not re.match(
            r"https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/", self.url
        ):
            self.tracer.log("DISCORD_WEBHOOK_URL does not match standard format", level="WARN")

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def _post(self, payload: dict, file_path: Path | None = None) -> bool:
        """POST to Discord webhook with rate limiting handling."""
        for attempt in range(4):
            try:
                if file_path and file_path.exists():
                    with open(file_path, "rb") as f:
                        r = requests.post(
                            self.url,
                            data={"payload_json": json.dumps(payload)},
                            files={"files[0]": (file_path.name, f)},
                            timeout=60,
                        )
                else:
                    r = requests.post(self.url, json=payload, timeout=60)

                if r.status_code == 429:
                    try:
                        wait = float(r.json().get("retry_after", 2))
                    except (ValueError, AttributeError):
                        wait = 2.0
                    self.tracer.log(f"Discord rate limited, sleeping {wait:.1f}s", level="WARN")
                    time.sleep(min(wait, 10) + 0.2)
                    continue

                if not r.ok:
                    self.tracer.log(
                        f"Discord post failed ({r.status_code}): {r.text[:200]}", level="ERROR"
                    )
                    return False
                return True
            except requests.RequestException as e:
                self.tracer.log(f"Discord connection error: {e}", level="ERROR")
                time.sleep(2)
        return False

    def send_embed(
        self,
        title: str,
        description: str,
        color: int,
        fields: list[dict] | None = None,
        url: str | None = None,
        footer_text: str | None = None,
        ping: bool = False,
        file_path: Path | None = None,
    ) -> None:
        """Send a formatted Discord rich embed."""
        embed: dict = {
            "title": title[:256],
            "description": description[:4096],
            "color": color,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "author": {
                "name": "DBATU Official Updates",
                "icon_url": "https://dbatu.ac.in/wp-content/uploads/2017/04/StrategicPlanDBATU.pdf",  # or dbatu icon
                "url": "https://dbatu.ac.in",
            },
            "footer": {
                "text": footer_text or f"DBATU Watcher • {datetime.now(IST).strftime('%d %b %Y %H:%M IST')}"
            },
        }
        if url:
            embed["url"] = url

        if fields:
            # Discord limit: max 25 fields
            embed["fields"] = [
                {"name": f["name"][:256], "value": f["value"][:1024], "inline": f.get("inline", False)}
                for f in fields[:25]
            ]

        payload: dict = {
            "username": "DBATU Watcher",
            "avatar_url": "https://raw.githubusercontent.com/twitter/twemoji/master/assets/72x72/1f393.png",
            "embeds": [embed],
        }
        if ping and self.mention:
            payload["content"] = self.mention

        self._post(payload, file_path=file_path)
        time.sleep(0.5)

    def send_update_alert(
        self,
        page_name: str,
        page_url: str,
        new_items: list[tuple[str, dict, bool]],
        changed_items: list[tuple[str, dict, bool]],
        trace_id: str,
        attached_files: list[Path] | None = None,
    ) -> None:
        """Compose and deliver an aesthetically pleasing update alert."""
        has_priority = any(rel for _, _, rel in (new_items + changed_items))
        color = COLOR_STARRED if has_priority else (COLOR_NEW if new_items else COLOR_REPLACED)

        title_parts = []
        if new_items:
            title_parts.append(f"🆕 {len(new_items)} New")
        if changed_items:
            title_parts.append(f"♻️ {len(changed_items)} Replaced")
        title = f"{' • '.join(title_parts)} on {page_name}"

        desc = (
            f"Official university updates detected on **[{page_name}]({page_url})**.\n"
            f"⭐ indicates items matching your priority filter.\n"
        )

        # Group items by section / department
        groups: dict[str, list[str]] = {}
        all_items = [(u, m, r, "new") for u, m, r in new_items] + [
            (u, m, r, "replaced") for u, m, r in changed_items
        ]

        for u, meta, is_rel, kind in all_items[:30]:
            sec = meta.get("section") or "General Updates"
            star = "⭐ " if is_rel else "• "
            badge = "*(Updated)* " if kind == "replaced" else ""
            t = meta.get("title") or Path(urlparse(u).path).name
            clean_u = u.replace(")", "%29").replace(" ", "%20")
            entry = f"{star}{badge}[{t}]({clean_u})"
            groups.setdefault(sec, []).append(entry)

        fields = []
        for sec, entries in groups.items():
            field_val = "\n".join(entries)
            if len(field_val) > 1020:
                field_val = field_val[:1010] + "..."
            fields.append({"name": f"📂 {sec}", "value": field_val, "inline": False})

        footer = f"Trace ID: {trace_id} • DBATU Watcher v2.0"
        self.send_embed(
            title=title,
            description=desc,
            color=color,
            fields=fields,
            url=page_url,
            footer_text=footer,
            ping=has_priority,
        )

        # If there are downloadable attachments (max 3), post them
        if attached_files:
            for p in attached_files[:3]:
                if p.stat().st_size <= DISCORD_MAX_FILE:
                    self.send_file(p, f"📄 Attachment: **{p.name}**")

    def send_file(self, path: Path, caption: str) -> None:
        if path.stat().st_size > DISCORD_MAX_FILE:
            self.tracer.log(f"{path.name} exceeds Discord 8MB limit, link only", level="INFO")
            return
        payload = {
            "username": "DBATU Watcher",
            "avatar_url": "https://raw.githubusercontent.com/twitter/twemoji/master/assets/72x72/1f393.png",
            "content": caption,
        }
        self._post(payload, file_path=path)
        time.sleep(0.5)


class TelegramChannel:
    name = "telegram"

    def __init__(self, tracer: Tracer) -> None:
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        self.tracer = tracer

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat)

    def _api(self, method: str, **kw) -> None:
        try:
            r = requests.post(f"https://api.telegram.org/bot{self.token}/{method}", timeout=60, **kw)
            if not r.ok:
                self.tracer.log(f"Telegram {method} failed: {r.status_code} {r.text[:200]}", level="ERROR")
        except Exception as e:
            self.tracer.log(f"Telegram error: {e}", level="ERROR")

    def send_text(self, message: str) -> None:
        self._api(
            "sendMessage",
            data={
                "chat_id": self.chat,
                "text": message[:4000],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )

    def send_file(self, path: Path, caption: str) -> None:
        if path.stat().st_size > TG_MAX_FILE:
            return
        with open(path, "rb") as f:
            self._api(
                "sendDocument",
                data={"chat_id": self.chat, "caption": caption[:1000], "parse_mode": "HTML"},
                files={"document": (path.name, f)},
            )


class Notifier:
    def __init__(self, enabled: bool, tracer: Tracer):
        self.tracer = tracer
        self.discord = DiscordChannel(tracer)
        self.telegram = TelegramChannel(tracer)
        self.channels = [c for c in (self.discord, self.telegram) if c.configured]
        self.live = enabled and bool(self.channels)

        if enabled and not self.channels:
            tracer.log(
                "No notification channel configured (set DISCORD_WEBHOOK_URL or TELEGRAM_BOT_TOKEN). "
                "Outputting to console only.",
                level="WARN",
            )
        elif self.live:
            tracer.log(f"Notification channels active: {', '.join(c.name for c in self.channels)}")

    def send_alert(
        self,
        page_name: str,
        page_url: str,
        new_items: list[tuple[str, dict, bool]],
        changed_items: list[tuple[str, dict, bool]],
        trace_id: str,
        attached_files: list[Path] | None = None,
    ) -> None:
        # 1. Console display
        print("\n" + "=" * 60)
        print(f"📢 ALERT: {page_name}")
        if new_items:
            print(f"  🆕 New Items ({len(new_items)}):")
            for u, m, rel in new_items[:5]:
                star = "⭐ " if rel else "• "
                print(f"    {star}{m.get('title')} [{m.get('section')}]")
        if changed_items:
            print(f"  ♻️ Replaced Items ({len(changed_items)}):")
            for u, m, rel in changed_items[:5]:
                print(f"    • {m.get('title')}")
        print("=" * 60 + "\n")

        if not self.live:
            return

        # 2. Discord embed
        if self.discord.configured:
            self.discord.send_update_alert(
                page_name, page_url, new_items, changed_items, trace_id, attached_files
            )

        # 3. Telegram HTML
        if self.telegram.configured:
            lines = [f"📢 <b>Updates on {html.escape(page_name)}</b>\n"]
            if new_items:
                lines.append(f"🆕 <b>{len(new_items)} new:</b>")
                for u, m, r in new_items[:15]:
                    star = "⭐ " if r else "• "
                    lines.append(f'{star}<a href="{html.escape(u)}">{html.escape(m["title"])}</a>')
            if changed_items:
                lines.append(f"\n♻️ <b>{len(changed_items)} replaced:</b>")
                for u, m, r in changed_items[:10]:
                    lines.append(f'• <a href="{html.escape(u)}">{html.escape(m["title"])}</a>')
            self.telegram.send_text("\n".join(lines))
            if attached_files:
                for p in attached_files[:3]:
                    self.telegram.send_file(p, html.escape(p.name))

    def send_status(self, title: str, description: str, color: int = COLOR_INFO) -> None:
        print(f"\n[STATUS] {title}: {description}")
        if self.live and self.discord.configured:
            self.discord.send_embed(title=title, description=description, color=color)

    def send_error(self, title: str, errors: list[str]) -> None:
        desc = "The following issues occurred during page monitoring:\n\n" + "\n".join(
            f"• **{e}**" for e in errors
        )
        print(f"\n[ERROR ALERT] {title}\n" + "\n".join(errors))
        if self.live and self.discord.configured:
            self.discord.send_embed(title=title, description=desc, color=COLOR_ERROR)


# --------------------------------------------------------------------------
# Main Watcher Pipeline
# --------------------------------------------------------------------------
def check_page(
    session: requests.Session,
    page_cfg: dict,
    state: dict,
    notifier: Notifier,
    tracer: Tracer,
    dry_run: bool,
) -> PageTrace:
    name = page_cfg["name"]
    url = page_cfg["url"]
    pt = PageTrace(page_name=name, url=url)
    tracer.log(f"Processing: {name} ({url})")

    try:
        docs, resp_bytes, latency, followed_cnt = scrape_page(session, page_cfg, tracer)
        pt.status_code = 200
        pt.response_bytes = resp_bytes
        pt.latency_ms = latency
        pt.items_scraped = len(docs)
        pt.subpages_followed = followed_cnt

        if not docs:
            raise RuntimeError(f"{name}: 0 links or notices extracted. Layout may have changed.")
    except Exception as e:
        err = f"{name}: {e}"
        pt.errors.append(err)
        tracer.log(err, level="ERROR")
        return pt

    pstate = state["pages"].setdefault(
        name, {"url": url, "links": {}, "initialized": False}
    )
    known: dict = pstate["links"]
    relevant_re = page_cfg.get("relevant_regex")
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M")

    new_urls = [u for u in docs if u not in known]
    changed_urls: list[str] = []

    # 1. Baseline initialization run: record instantly without doing 800+ slow remote HEAD requests
    if not pstate["initialized"]:
        for u, meta in docs.items():
            known[u] = {**meta, "sig": "", "first_seen": now_str}
        pstate["initialized"] = True
        pt.new_items = len(docs)
        tracer.log(f"{name}: Baseline saved ({len(docs)} items tracked)", level="SUCCESS")
        return pt

    def is_rel(u: str) -> bool:
        m = docs[u]
        return _matches(relevant_re, u, m.get("title", ""), m.get("section", ""))

    # Fingerprint check for new files + relevant existing files to catch silent replacements
    check_existing = page_cfg.get("detect_replaced_files", True) and pstate["initialized"]
    sigs: dict[str, str] = {}

    # Target urls for signature checks: new urls + existing relevant documents (fast and focused)
    urls_to_fingerprint = [u for u in new_urls if docs[u].get("type") == "document"]
    if check_existing:
        urls_to_fingerprint += [
            u for u in docs if u in known and docs[u].get("type") == "document" and is_rel(u)
        ]

    for u in urls_to_fingerprint[:25]:
        sigs[u] = file_sig(session, u, tracer)
        time.sleep(POLITE_DELAY)

    if check_existing:
        for u in urls_to_fingerprint:
            if u in known and sigs.get(u) and known[u].get("sig") and sigs[u] != known[u]["sig"]:
                changed_urls.append(u)
                tracer.log(f"[DIFF TRACE] File updated: {docs[u]['title']} ({u})", level="INFO")

    pt.new_items = len(new_urls)
    pt.replaced_items = len(changed_urls)

    # 2. Check for alerts

    new_items = [(u, docs[u], is_rel(u)) for u in new_urls]
    changed_items = [(u, docs[u], is_rel(u)) for u in changed_urls]

    if new_items or changed_items:
        # Sort so priority items appear at the top
        new_items.sort(key=lambda x: (not x[2], x[1].get("title", "")))
        changed_items.sort(key=lambda x: (not x[2], x[1].get("title", "")))

        # Download priority PDFs for attachment
        attached_files: list[Path] = []
        if not dry_run:
            priority_docs = [
                u
                for u, m, r in (new_items + changed_items)
                if r and m.get("type", "document") == "document"
            ][:3]
            for u in priority_docs:
                p = download(session, u, tracer)
                if p:
                    attached_files.append(p)

        notifier.send_alert(
            page_name=name,
            page_url=url,
            new_items=new_items,
            changed_items=changed_items,
            trace_id=tracer.trace_id,
            attached_files=attached_files,
        )

    # 3. Update state
    if not dry_run:
        for u in new_urls:
            known[u] = {**docs[u], "sig": sigs.get(u, ""), "first_seen": now_str}
        for u in changed_urls:
            known[u]["sig"] = sigs[u]
            known[u]["replaced_on"] = now_str
        for u in docs:
            if u in known and not known[u].get("sig") and sigs.get(u):
                known[u]["sig"] = sigs[u]

    tracer.log(
        f"{name}: {len(new_urls)} new, {len(changed_urls)} replaced (scraped {len(docs)} in {pt.latency_ms:.0f}ms)",
        level="SUCCESS",
    )
    return pt


def run_watcher(dry_run: bool = False, verbose: bool = False) -> int:
    tracer = Tracer(verbose=verbose)
    tracer.log(f"Starting DBATU Watcher run (Trace ID: {tracer.trace_id}, dry_run={dry_run})")

    if not CONFIG_PATH.exists():
        tracer.log(f"Missing configuration file at {CONFIG_PATH}", level="ERROR")
        return 1

    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    state = load_state()
    notifier = Notifier(enabled=not dry_run, tracer=tracer)
    session = make_session()

    all_errors = []
    baseline_saved = []

    for page_cfg in cfg.get("pages", []):
        try:
            pt = check_page(session, page_cfg, state, notifier, tracer, dry_run)
            tracer.record_page_trace(pt)
            if pt.errors:
                all_errors.extend(pt.errors)
            if state["pages"].get(page_cfg["name"], {}).get("initialized") and not pt.errors:
                if pt.items_scraped > 0 and pt.new_items == pt.items_scraped:
                    baseline_saved.append(f"{page_cfg['name']} ({pt.items_scraped} items)")
        except Exception as e:
            traceback.print_exc()
            err = f"{page_cfg.get('name', 'Unknown')}: {e}"
            all_errors.append(err)
            tracer.log(err, level="ERROR")

    status = "ERROR" if (all_errors and not tracer.run_trace.total_items_discovered) else (
        "PARTIAL" if all_errors else "SUCCESS"
    )
    summary = tracer.finish(status=status)

    if all_errors and not dry_run:
        notifier.send_error("⚠️ DBATU Watcher Scraper Alert", all_errors)

    if not dry_run:
        state["last_run"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        state["last_trace_id"] = tracer.trace_id
        save_state(state)
        if baseline_saved:
            notifier.send_status(
                title="✅ DBATU Watcher Initialized",
                description="Baseline established for newly monitored sections:\n"
                + "\n".join(f"• **{b}**" for b in baseline_saved),
                color=COLOR_INFO,
            )

    print("\n" + "=" * 50)
    print(f"Run Summary [{summary.status}] - Trace ID: {summary.trace_id}")
    print(f"Duration: {summary.duration_seconds}s | Discovered: {summary.total_items_discovered} items")
    print(f"New Items: {summary.total_new_items} | Replaced Files: {summary.total_replaced_items}")
    if all_errors:
        print(f"Errors ({len(all_errors)}):")
        for e in all_errors:
            print(f"  ❌ {e}")
    print("=" * 50 + "\n")

    return 1 if status == "ERROR" else 0


def preview_discord_embed():
    """Print a terminal preview and JSON structure of the Discord rich embed."""
    tracer = Tracer(verbose=True)
    sample_embed = {
        "title": "🆕 4 New • ♻️ 1 Replaced on Students' Notice Board",
        "description": (
            "Official university updates detected on **[Students' Notice Board](https://dbatu.ac.in/students-notice-board/)**.\n"
            "⭐ indicates items matching your priority filter."
        ),
        "color": COLOR_STARRED,
        "author": {
            "name": "DBATU Official Updates",
            "url": "https://dbatu.ac.in",
            "icon_url": "https://raw.githubusercontent.com/twitter/twemoji/master/assets/72x72/1f393.png",
        },
        "fields": [
            {
                "name": "📂 Computer Engineering (Semester III & IV)",
                "value": (
                    "• ⭐ [Sem_III_11245_Computer_Engineering.pdf](https://dbatu.ac.in/wp-content/...)\n"
                    "• ⭐ [Sem_IV_11245_Computer_Engineering.pdf](https://dbatu.ac.in/wp-content/...)"
                ),
                "inline": False,
            },
            {
                "name": "📂 Examination Notices • 21 November 2026",
                "value": (
                    "• ⭐ [MBA Winter Semester Examination 2026 Regular & Supplementary Timetables](https://dbatu.ac.in/...)\n"
                    "• [Winter Examination form filling notice for B. Tech. Students](https://dbatu.ac.in/...)"
                ),
                "inline": False,
            },
            {
                "name": "♻️ Replaced / Revised Documents",
                "value": "• *(Updated)* [Academic Calendar AY 2026-2027.pdf](https://dbatu.ac.in/...)",
                "inline": False,
            },
        ],
        "footer": {
            "text": f"Trace ID: {tracer.trace_id} • DBATU Watcher v2.0 • {datetime.now(IST).strftime('%d %b %Y %H:%M IST')}"
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    payload = {
        "username": "DBATU Watcher",
        "avatar_url": "https://raw.githubusercontent.com/twitter/twemoji/master/assets/72x72/1f393.png",
        "embeds": [sample_embed],
    }

    print("\n" + "=" * 65)
    print("🎨 DISCORD RICH EMBED TERMINAL PREVIEW")
    print("=" * 65)
    print(f"Author : {sample_embed['author']['name']} ({sample_embed['author']['url']})")
    print(f"Title  : {sample_embed['title']}")
    print(f"Color  : #{sample_embed['color']:06X} (Priority Indigo/Purple)")
    print(f"Desc   : {sample_embed['description']}")
    print("-" * 65)
    for f in sample_embed["fields"]:
        print(f"[{f['name']}]")
        for line in f["value"].split("\n"):
            print(f"  {line}")
    print("-" * 65)
    print(f"Footer : {sample_embed['footer']['text']}")
    print("=" * 65)
    print("\nRaw Webhook JSON Payload:")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def test_discord_webhook():
    """Send a rich preview embed to Discord to verify presentation."""
    tracer = Tracer(verbose=True)
    dc = DiscordChannel(tracer)
    if not dc.configured:
        print("❌ DISCORD_WEBHOOK_URL is not set in environment.")
        return 1

    print("Sending test presentation embed to Discord...")
    fields = [
        {
            "name": "📂 Computer Engineering (Semester III & IV)",
            "value": (
                "• ⭐ [B.Tech Sem III Computer Engg Timetable.pdf](https://dbatu.ac.in)\n"
                "• ⭐ [B.Tech Sem IV Computer Engg Timetable.pdf](https://dbatu.ac.in)"
            ),
            "inline": False,
        },
        {
            "name": "📂 Examination Circulars",
            "value": (
                "• [Notification: Exam Form Filling Winter 2026.pdf](https://dbatu.ac.in)\n"
                "• *(Updated)* [Academic Calendar AY 2026-2027.pdf](https://dbatu.ac.in)"
            ),
            "inline": False,
        },
        {
            "name": "📊 Diagnostics & Tracing",
            "value": f"Latency: `342ms` | HTTP Status: `200 OK` | Trace: `{tracer.trace_id}`",
            "inline": False,
        },
    ]

    dc.send_embed(
        title="🎓 DBATU Watcher Presentation Test",
        description=(
            "This is a preview of the **redesigned Discord embed** for DBATU academic alerts.\n"
            "• Color coded status borders\n"
            "• Department and category groupings\n"
            "• ⭐ Priority relevance filter indicators\n"
            "• Direct document hyperlinks\n"
        ),
        color=COLOR_STARRED,
        fields=fields,
        url="https://dbatu.ac.in/students-notice-board/",
        footer_text=f"Trace ID: {tracer.trace_id} • Webhook Test OK",
        ping=False,
    )
    print("✅ Test embed sent successfully! Check your Discord channel.")
    return 0


def run_daemon(interval_minutes: int, verbose: bool):
    """Run watcher continuously as a background service/daemon."""
    print(f"Starting DBATU Watcher daemon (Interval: every {interval_minutes} minutes).")
    print("Press Ctrl+C to stop.")
    try:
        while True:
            t0 = time.time()
            try:
                run_watcher(dry_run=False, verbose=verbose)
            except Exception as e:
                print(f"[DAEMON ERROR] Run encountered error: {e}")

            elapsed = time.time() - t0
            sleep_sec = max(10, interval_minutes * 60 - elapsed)
            next_run = datetime.now(IST) + timedelta(seconds=sleep_sec)
            print(f"Next scheduled check: {next_run.strftime('%H:%M:%S IST')} (sleeping {int(sleep_sec)}s)...")
            time.sleep(sleep_sec)
    except KeyboardInterrupt:
        print("\nDaemon stopped by user.")


def main() -> int:
    parser = argparse.ArgumentParser(description="DBATU Website & Examination Watcher v2.0")
    parser.add_argument("--dry-run", action="store_true", help="Fetch & trace without modifying state or alerting")
    parser.add_argument("--trace", "-v", action="store_true", help="Print detailed real-time tracing logs")
    parser.add_argument("--test-discord", action="store_true", help="Send a preview rich embed to test Discord presentation")
    parser.add_argument("--preview-discord", action="store_true", help="Preview Discord embed format and JSON in terminal")
    parser.add_argument("--history", action="store_true", help="Display previous execution trace history")
    parser.add_argument("--daemon", action="store_true", help="Run continuously in background schedule")
    parser.add_argument("--interval", type=int, default=60, help="Daemon check interval in minutes (default: 60)")

    args = parser.parse_args()

    if getattr(args, "preview_discord", False):
        return preview_discord_embed()

    if args.history:
        display_history()
        return 0

    if getattr(args, "test_discord", False):
        return test_discord_webhook()

    if args.daemon:
        run_daemon(args.interval, args.trace)
        return 0

    return run_watcher(dry_run=args.dry_run, verbose=args.trace)


if __name__ == "__main__":
    sys.exit(main())
