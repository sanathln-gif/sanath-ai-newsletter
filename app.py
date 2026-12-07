from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from email.message import EmailMessage
from flask import Flask, jsonify, send_from_directory, request, Response
from html import unescape
from urllib.parse import urlencode
from apscheduler.schedulers.background import BackgroundScheduler
from zoneinfo import ZoneInfo
import os, re, secrets, sqlite3, smtplib, threading, time
import requests
import xml.etree.ElementTree as ET

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

app = Flask(__name__, static_folder=".", static_url_path="")
CACHE_SECONDS = 300
_cache = {"time": 0, "articles": []}
_cache_lock = threading.Lock()
DB_PATH = os.path.join(os.path.dirname(__file__), "signalbrief_subscribers.db")
VALID_CATEGORIES = {"All", "World", "Germany & Europe", "Technology", "Business", "Science", "Sports"}
FEEDS = {
    "World": '(site:bbc.com/news OR site:theguardian.com/world OR site:aljazeera.com) world news when:7d',
    "Germany & Europe": '(site:dw.com OR site:euronews.com OR site:france24.com) Germany Europe news when:7d',
    "Technology": '(site:theverge.com OR site:techcrunch.com OR site:bbc.com/news/technology) technology news when:7d',
    "Business": '(site:cnbc.com OR site:ft.com OR site:theguardian.com/business) business economy markets when:7d',
    "Science": '(site:nasa.gov OR site:nature.com OR site:sciencedaily.com) science research news when:7d',
    "Sports": '(site:espn.com OR site:bbc.com/sport) sports news when:7d',
}

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS subscribers (
            id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            category TEXT NOT NULL, token TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL, last_sent_at TEXT)''')
init_db()        

def strip_html(value):
    value = re.sub(r"<[^>]*>", " ", value or "")
    return re.sub(r"\s+", " ", unescape(value)).strip()

def parse_date(value):
    if not value: return datetime.now(timezone.utc).isoformat()
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception: return datetime.now(timezone.utc).isoformat()

def fetch_category(category, query):
    params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    url = "https://news.google.com/rss/search?" + urlencode(params)
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; SignalBrief/1.0)"}, timeout=18)
    response.raise_for_status(); root = ET.fromstring(response.content); items = []
    for item in root.findall(".//item")[:10]:
        title = strip_html(item.findtext("title", "")); link = (item.findtext("link", "") or "").strip()
        desc = strip_html(item.findtext("description", "")); source_el = item.find("source")
        source = strip_html(source_el.text if source_el is not None else "News publisher")
        if title and link:
            items.append({"category": category, "title": title, "link": link, "description": desc[:260], "source": source, "date": parse_date(item.findtext("pubDate", ""))})
    return items

def fetch_news_for(category):
    names = list(FEEDS) if category == "All" else [category]
    articles = []
    with ThreadPoolExecutor(max_workers=min(6, len(names))) as pool:
        futures = [pool.submit(fetch_category, name, FEEDS[name]) for name in names]
        for future in as_completed(futures):
            try: articles.extend(future.result())
            except Exception as exc: print('Newsletter feed error:', exc)
    articles.sort(key=lambda x: x['date'], reverse=True)
    return articles[:18]

def send_email(recipient, subject, html_body, text_body):
    host = os.getenv('SMTP_HOST'); user = os.getenv('SMTP_USER'); password = os.getenv('SMTP_PASSWORD')
    if not all([host, user, password]):
        raise RuntimeError('Email is not configured. Add SMTP_HOST, SMTP_USER and SMTP_PASSWORD to the .env file.')
    port = int(os.getenv('SMTP_PORT', '587'))
    msg = EmailMessage(); msg['Subject'] = subject; msg['From'] = os.getenv('MAIL_FROM', user); msg['To'] = recipient
    msg.set_content(text_body); msg.add_alternative(html_body, subtype='html')
    with smtplib.SMTP(host, port, timeout=30) as server:
        server.starttls(); server.login(user, password); server.send_message(msg)

def digest_content(category, token, articles):
    base = os.getenv('PUBLIC_BASE_URL', 'http://127.0.0.1:5000').rstrip('/')
    unsubscribe = f"{base}/unsubscribe/{token}"
    if not articles:
        items_html = '<p>No matching stories were available this week. Visit SignalBrief for the latest updates.</p>'
        items_text = 'No matching stories were available this week.'
    else:
        items_html = ''.join(f'''<div style="padding:14px 0;border-bottom:1px solid #e5e5e5"><div style="font-size:12px;color:#52745c;font-weight:bold">{a['category']} · {a['source']}</div><h3 style="font-size:17px;margin:6px 0"><a style="color:#18221b;text-decoration:none" href="{a['link']}">{a['title']}</a></h3><p style="font-size:13px;color:#626a63">{a['description']}</p><a href="{a['link']}">Read original story →</a></div>''' for a in articles)
        items_text = '\n\n'.join(f"{a['category']} | {a['source']}\n{a['title']}\n{a['description']}\n{a['link']}" for a in articles)
    html = f'''<div style="font-family:Arial,sans-serif;max-width:640px;margin:auto;color:#18221b"><h1>signalbrief<span style="color:#52745c">.</span></h1><p>Your weekly news briefing · Topic: {category}</p>{items_html}<p style="font-size:12px;color:#777;margin-top:24px">You receive this because you subscribed to SignalBrief. <a href="{unsubscribe}">Unsubscribe</a></p></div>'''
    text = f"SIGNALBRIEF WEEKLY — {category}\n\n{items_text}\n\nUnsubscribe: {unsubscribe}"
    return html, text

def send_weekly_digests():
    with db() as conn:
        subscribers = conn.execute('SELECT * FROM subscribers WHERE active=1').fetchall()
    print(f'Starting weekly newsletter for {len(subscribers)} subscriber(s).')
    for sub in subscribers:
        try:
            articles = fetch_news_for(sub['category'])
            html, plain = digest_content(sub['category'], sub['token'], articles)
            send_email(sub['email'], f"Your SignalBrief weekly digest — {sub['category']}", html, plain)
            with db() as conn: conn.execute('UPDATE subscribers SET last_sent_at=? WHERE id=?', (datetime.now(timezone.utc).isoformat(), sub['id']))
            print('Newsletter sent to', sub['email'])
        except Exception as exc: print('Could not send newsletter to', sub['email'], ':', exc)

@app.get('/')
def home(): return send_from_directory('.', 'index.html')

@app.get('/api/news')
def news():
    now = time.time()
    with _cache_lock:
        if _cache['articles'] and now - _cache['time'] < CACHE_SECONDS: return jsonify({'articles': _cache['articles'], 'cached': True})
    articles, errors = [], []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fetch_category, name, query): name for name, query in FEEDS.items()}
        for future in as_completed(futures):
            category = futures[future]
            try: articles.extend(future.result())
            except Exception as exc: errors.append(f'{category}: {type(exc).__name__}: {exc}')
    articles.sort(key=lambda x: x['date'], reverse=True)
    if articles:
        with _cache_lock: _cache['time'] = time.time(); _cache['articles'] = articles
        return jsonify({'articles': articles, 'cached': False, 'feed_errors': errors})
    return jsonify({'articles': [], 'error': 'No publisher feeds could be reached. Check your internet connection and try again.', 'feed_errors': errors}), 502

@app.post('/api/subscribe')
def subscribe():
    data = request.get_json(silent=True) or {}; email = str(data.get('email', '')).strip().lower(); category = str(data.get('category', 'All')).strip()
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email): return jsonify({'error': 'Please enter a valid email address.'}), 400
    if category not in VALID_CATEGORIES: return jsonify({'error': 'Please choose a valid news topic.'}), 400
    token = secrets.token_urlsafe(32)
    try:
        with db() as conn:
            existing = conn.execute('SELECT id FROM subscribers WHERE email=?', (email,)).fetchone()
            if existing:
                conn.execute('UPDATE subscribers SET category=?, active=1, token=? WHERE id=?', (category, token, existing['id']))
                message = 'Your subscription preferences have been updated.'
            else:
                conn.execute('INSERT INTO subscribers(email,category,token,created_at) VALUES(?,?,?,?)', (email, category, token, datetime.now(timezone.utc).isoformat()))
                message = 'You are subscribed! Your weekly digest is scheduled for Monday at 8:00 AM (Berlin time).'
    except sqlite3.IntegrityError: return jsonify({'error': 'That email address is already subscribed.'}), 409
    return jsonify({'ok': True, 'message': message})

@app.get('/unsubscribe/<token>')
def unsubscribe(token):
    with db() as conn: cur = conn.execute('UPDATE subscribers SET active=0 WHERE token=?', (token,))
    if cur.rowcount:
        return Response('<h2>You are unsubscribed.</h2><p>You will no longer receive SignalBrief weekly emails.</p>', mimetype='text/html')
    return Response('<h2>Link not found</h2><p>This unsubscribe link may already have been used.</p>', status=404, mimetype='text/html')

if __name__ == '__main__':
    init_db()
    scheduler = BackgroundScheduler(timezone=ZoneInfo('Europe/Berlin'))
    scheduler.add_job(send_weekly_digests, 'cron', day_of_week='mon', hour=8, minute=0, id='weekly_newsletter', replace_existing=True)
    scheduler.start()
    print('\nSignalBrief is starting.'); print('Open: http://127.0.0.1:5000')
    print('Weekly newsletter schedule: Monday 08:00 Europe/Berlin.')
    if not all(os.getenv(k) for k in ['SMTP_HOST','SMTP_USER','SMTP_PASSWORD']): print('NOTE: Configure SMTP settings in .env to send real emails.')
    print('Keep this window open; press Ctrl+C to stop.\n')
    try: app.run(host='127.0.0.1', port=5000, debug=False, use_reloader=False)
    finally: scheduler.shutdown()
