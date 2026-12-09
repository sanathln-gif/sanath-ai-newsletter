import os
import re
import secrets
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import escape, unescape
from urllib.parse import urlencode

import psycopg
import requests
from flask import Flask, jsonify, request, Response, send_from_directory
from psycopg.rows import dict_row

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

app = Flask(__name__, static_folder=".", static_url_path="")
DATABASE_URL = os.getenv("DATABASE_URL")
BREVO_API_KEY = os.getenv("BREVO_API_KEY")
BREVO_SENDER_EMAIL = os.getenv("BREVO_SENDER_EMAIL")
BREVO_SENDER_NAME = os.getenv("BREVO_SENDER_NAME", "Sanath AI Newsletter")
BREVO_REPLY_TO = os.getenv("BREVO_REPLY_TO", BREVO_SENDER_EMAIL or "")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
NEWSLETTER_JOB_TOKEN = os.getenv("NEWSLETTER_JOB_TOKEN")
CACHE_SECONDS = 300
_cache = {"time": 0, "articles": []}
_cache_lock = threading.Lock()
_setup_lock = threading.Lock()
_setup_done = False
_brevo_lists = None

VALID_CATEGORIES = ["All", "World", "Germany & Europe", "Technology", "Business", "Science", "Sports"]
FEEDS = {
    "World": "(site:bbc.com/news OR site:theguardian.com/world OR site:aljazeera.com) world news when:7d",
    "Germany & Europe": "(site:dw.com OR site:euronews.com OR site:france24.com) Germany Europe news when:7d",
    "Technology": "(site:theverge.com OR site:techcrunch.com OR site:bbc.com/news/technology) technology news when:7d",
    "Business": "(site:cnbc.com OR site:ft.com OR site:theguardian.com/business) business economy markets when:7d",
    "Science": "(site:nasa.gov OR site:nature.com OR site:sciencedaily.com) science research news when:7d",
    "Sports": "(site:espn.com OR site:bbc.com/sport) sports news when:7d",
}

def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured in Render.")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)

def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscribers (
                id BIGSERIAL PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                last_sent_at TEXT,
                consent_at TEXT,
                consent_version TEXT
            )
        """)
        conn.execute("ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS consent_at TEXT")
        conn.execute("ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS consent_version TEXT")

def ensure_database():
    global _setup_done
    if _setup_done:
        return
    with _setup_lock:
        if not _setup_done:
            init_db()
            _setup_done = True

def brevo_request(method, path, payload=None, params=None):
    if not BREVO_API_KEY:
        raise RuntimeError("BREVO_API_KEY is missing in Render environment variables.")
    response = requests.request(
        method,
        "https://api.brevo.com/v3" + path,
        headers={"api-key": BREVO_API_KEY, "accept": "application/json",
                 "content-type": "application/json"},
        json=payload,
        params=params,
        timeout=30,
    )
    if not response.ok:
        try:
            detail = response.json()
        except Exception:
            detail = response.text[:500]
        raise RuntimeError(f"Brevo API error ({response.status_code}): {detail}")
    return response.json() if response.content else {}

def ensure_brevo_lists():
    """Create one Brevo contact list for each newsletter topic, if not already present."""
    global _brevo_lists
    if _brevo_lists:
        return _brevo_lists

    folders_data = brevo_request("GET", "/contacts/folders", params={"limit": 50, "offset": 0})
    folders = folders_data.get("folders", [])
    folder = next((f for f in folders if f.get("name") == "Sanath AI Newsletter"), None)
    if folder:
        folder_id = folder["id"]
    else:
        folder_id = brevo_request(
            "POST", "/contacts/folders", {"name": "Sanath AI Newsletter"}
        )["id"]

    lists_data = brevo_request(
        "GET", f"/contacts/folders/{folder_id}/lists",
        params={"limit": 50, "offset": 0}
    )
    existing = {item["name"]: item["id"] for item in lists_data.get("lists", [])}
    result = {}
    for category in VALID_CATEGORIES:
        list_name = "SAN - " + category
        if list_name in existing:
            result[category] = existing[list_name]
        else:
            created = brevo_request(
                "POST", "/contacts/lists",
                {"folderId": folder_id, "name": list_name}
            )
            result[category] = created["id"]
    _brevo_lists = result
    return result

def sync_brevo_contact(email, category):
    """Ensure a contact belongs to exactly one managed newsletter list."""
    if category not in VALID_CATEGORIES:
        raise ValueError("Invalid newsletter category.")

    lists = ensure_brevo_lists()
    selected_id = lists[category]
    managed_ids = set(lists.values())
    encoded_email = requests.utils.quote(email, safe="")

    try:
        contact = brevo_request("GET", "/contacts/" + encoded_email)
    except RuntimeError as exc:
        if "(404)" not in str(exc):
            raise
        # New contact: add it only to the selected category list.
        brevo_request("POST", "/contacts", {
            "email": email,
            "listIds": [selected_id],
            "emailBlacklisted": False,
        })
        return

    # Include every currently assigned list, not just our seven managed lists.
    # This cleans up memberships left behind by earlier versions of the app.
    current_ids = set(contact.get("listIds", []))
    unlink_ids = (managed_ids | current_ids) - {selected_id}

    brevo_request("PUT", "/contacts/" + encoded_email, {
        "listIds": [selected_id],
        "unlinkListIds": sorted(unlink_ids),
        "emailBlacklisted": False,
    })

def remove_brevo_contact(email):
    lists = ensure_brevo_lists()
    brevo_request("PUT", "/contacts/" + requests.utils.quote(email, safe=""), {
        "emailBlacklisted": True,
        "unlinkListIds": list(lists.values()),
    })

def strip_html(value):
    value = re.sub(r"<[^>]*>", " ", value or "")
    return re.sub(r"\s+", " ", unescape(value)).strip()

def parse_date(value):
    if not value:
        return datetime.now(timezone.utc).isoformat()
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return datetime.now(timezone.utc).isoformat()

def fetch_category(category, query):
    params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    url = "https://news.google.com/rss/search?" + urlencode(params)
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; SanathAINewsletter/1.0)"}, timeout=18)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    items = []
    for item in root.findall(".//item")[:10]:
        title = strip_html(item.findtext("title", ""))
        link = (item.findtext("link", "") or "").strip()
        desc = strip_html(item.findtext("description", ""))
        source_el = item.find("source")
        source = strip_html(source_el.text if source_el is not None else "News publisher")
        if title and link:
            items.append({
                "category": category, "title": title, "link": link,
                "description": desc[:260], "source": source,
                "date": parse_date(item.findtext("pubDate", ""))
            })
    return items

def fetch_news_for(category):
    names = list(FEEDS) if category == "All" else [category]
    articles = []
    with ThreadPoolExecutor(max_workers=min(6, len(names))) as pool:
        futures = [pool.submit(fetch_category, name, FEEDS[name]) for name in names]
        for future in as_completed(futures):
            try:
                articles.extend(future.result())
            except Exception as exc:
                print("News feed error:", exc)
    articles.sort(key=lambda item: item["date"], reverse=True)
    return articles[:18]

def build_campaign_html(category, articles):
    safe_category = escape(category)
    if articles:
        blocks = []
        for article in articles:
            blocks.append(
                '<div style="padding:14px 0;border-bottom:1px solid #e5e5e5">'
                f'<div style="font-size:12px;color:#52745c;font-weight:bold">{escape(article["category"])} · {escape(article["source"])}</div>'
                f'<h3 style="font-size:17px;margin:6px 0"><a style="color:#18221b;text-decoration:none" href="{escape(article["link"], quote=True)}">{escape(article["title"])}</a></h3>'
                f'<p style="font-size:13px;color:#626a63">{escape(article["description"])}</p>'
                f'<a href="{escape(article["link"], quote=True)}">Read original story →</a></div>'
            )
        stories = "".join(blocks)
    else:
        stories = "<p>No matching stories were available this week. Visit the website for the latest updates.</p>"

    return f"""<!doctype html><html><body style="font-family:Arial,sans-serif;max-width:640px;margin:auto;color:#18221b;padding:20px">
    <h1>Sanath AI Newsletter</h1>
    <p>Your weekly news briefing · Topic: <strong>{safe_category}</strong></p>
    {stories}
    <hr style="border:0;border-top:1px solid #ddd;margin-top:28px">
    <p style="font-size:12px;color:#777">You receive this because you subscribed to Sanath AI Newsletter.
    <a href="{{{{ unsubscribe }}}}">Unsubscribe</a></p>
    </body></html>"""

def send_campaign(category, list_id):
    articles = fetch_news_for(category)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    payload = {
        "name": f"Sanath AI Newsletter - {category} - {now}",
        "subject": f"Your weekly news digest: {category}",
        "sender": {"name": BREVO_SENDER_NAME, "email": BREVO_SENDER_EMAIL},
        "replyTo": BREVO_REPLY_TO,
        "recipients": {"listIds": [list_id]},
        "htmlContent": build_campaign_html(category, articles),
        "tag": "sanath-ai-newsletter",
    }
    created = brevo_request("POST", "/emailCampaigns", payload)
    campaign_id = created.get("id")
    if not campaign_id:
        raise RuntimeError("Brevo did not return a campaign ID.")
    brevo_request("POST", f"/emailCampaigns/{campaign_id}/sendNow")
    return campaign_id, len(articles)

@app.get("/")
def home():
    return send_from_directory(".", "index.html")

@app.get("/health")
def health():
    return jsonify({"ok": True, "service": "Sanath AI Newsletter"})

@app.get("/api/news")
def news():
    now = time.time()
    with _cache_lock:
        if _cache["articles"] and now - _cache["time"] < CACHE_SECONDS:
            return jsonify({"articles": _cache["articles"], "cached": True})
    articles = []
    errors = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fetch_category, name, query): name for name, query in FEEDS.items()}
        for future in as_completed(futures):
            try:
                articles.extend(future.result())
            except Exception as exc:
                errors.append(f"{futures[future]}: {type(exc).__name__}")
    articles.sort(key=lambda item: item["date"], reverse=True)
    if articles:
        with _cache_lock:
            _cache["time"] = time.time()
            _cache["articles"] = articles
        return jsonify({"articles": articles, "cached": False, "feed_errors": errors})
    return jsonify({"articles": [], "error": "News feeds could not be reached.", "feed_errors": errors}), 502

@app.post("/api/subscribe")
def subscribe():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    category = str(data.get("category", "All")).strip()
    consent = data.get("consent") is True

    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if category not in VALID_CATEGORIES:
        return jsonify({"error": "Please choose a valid news topic."}), 400
    if not consent:
        return jsonify({"error": "Please confirm that you agree to receive the weekly newsletter."}), 400
    if not BREVO_SENDER_EMAIL:
        return jsonify({"error": "The newsletter sender email is not configured yet."}), 503

    try:
        ensure_database()
        sync_brevo_contact(email, category)
        token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc).isoformat()
        with db() as conn:
            existing = conn.execute("SELECT id FROM subscribers WHERE email=%s", (email,)).fetchone()
            if existing:
                conn.execute(
                    """UPDATE subscribers SET category=%s, active=1, token=%s,
                       consent_at=%s, consent_version=%s WHERE id=%s""",
                    (category, token, now, "newsletter-consent-v1", existing["id"])
                )
                message = "Your newsletter preferences have been updated."
            else:
                conn.execute(
                    """INSERT INTO subscribers(email,category,token,created_at,consent_at,consent_version)
                       VALUES(%s,%s,%s,%s,%s,%s)""",
                    (email, category, token, now, now, "newsletter-consent-v1")
                )
                message = "You're subscribed! Your weekly digest is scheduled for Monday."
        return jsonify({"ok": True, "message": message})
    except Exception as exc:
        app.logger.exception("Subscription failed")
        return jsonify({"error": "We could not save your subscription. Please try again later."}), 500

@app.get("/unsubscribe/<token>")
def unsubscribe(token):
    try:
        ensure_database()
        with db() as conn:
            subscriber = conn.execute(
                "SELECT email FROM subscribers WHERE token=%s AND active=1", (token,)
            ).fetchone()
            if not subscriber:
                return Response("<h2>Link not found</h2><p>This unsubscribe link may already have been used.</p>",
                                status=404, mimetype="text/html")
            remove_brevo_contact(subscriber["email"])
            conn.execute("UPDATE subscribers SET active=0 WHERE token=%s", (token,))
        return Response("<h2>You are unsubscribed.</h2><p>You will no longer receive Sanath AI Newsletter emails.</p>",
                        mimetype="text/html")
    except Exception:
        app.logger.exception("Unsubscribe failed")
        return Response("<h2>We could not process your request.</h2><p>Please try again later.</p>",
                        status=500, mimetype="text/html")

@app.post("/api/admin/send-weekly")
def admin_send_weekly():
    supplied = request.headers.get("X-Job-Token", "")
    if not NEWSLETTER_JOB_TOKEN or not secrets.compare_digest(supplied, NEWSLETTER_JOB_TOKEN):
        return jsonify({"error": "Unauthorized"}), 401

    # A dry run is deliberately read-only: it does not call Brevo, change
    # list memberships, create campaigns, or send emails.
    dry_run = request.headers.get("X-Dry-Run", "false").strip().lower() == "true"

    try:
        ensure_database()
        with db() as conn:
            subscribers = conn.execute(
                "SELECT email, category FROM subscribers WHERE active=1"
            ).fetchall()

        results = []
        for category in VALID_CATEGORIES:
            category_subscribers = [
                item for item in subscribers if item["category"] == category
            ]
            if not category_subscribers:
                results.append({
                    "category": category, "status": "would_skip" if dry_run else "skipped",
                    "subscribers": 0
                })
                continue

            if dry_run:
                results.append({
                    "category": category,
                    "status": "dry_run_only",
                    "subscribers": len(category_subscribers),
                    "campaign_would_be_created": True,
                    "email_would_be_sent": True
                })
                continue

            lists = ensure_brevo_lists()

            # Reconcile memberships immediately before sending. Each active
            # subscriber is kept in their one selected category list.
            for subscriber in category_subscribers:
                sync_brevo_contact(subscriber["email"], category)

            campaign_id, story_count = send_campaign(category, lists[category])
            results.append({
                "category": category, "status": "submitted",
                "subscribers": len(category_subscribers),
                "campaign_id": campaign_id, "stories": story_count
            })

        return jsonify({
            "ok": True,
            "mode": "dry_run" if dry_run else "live_send",
            "emails_sent": 0 if dry_run else None,
            "results": results
        })
    except Exception:
        app.logger.exception("Weekly campaign run failed")
        return jsonify({"error": "The weekly campaign could not be completed. Check Render logs."}), 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")))
