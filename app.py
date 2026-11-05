import os
import re
import json
import time
import threading
import urllib.request
import requests
import gradio as gr
from datetime import datetime

# --- ZeroGPU Compatibility Layer ---
try:
    import spaces
    has_spaces = True
except ImportError:
    has_spaces = False

def gpu_decorator(func):
    if has_spaces:
        return spaces.GPU(func)
    return func

# --- Global Monitor State ---
monitor_state = {
    "running": False,
    "thread": None,
    "cinema_url": "https://www.district.in/movies/inox-phoenix-market-city-formerly-jazz-cinemas-velachery-chennai-CD1020779",
    "target_date": "",
    "movie_filter": "Ramayana",
    "format_filter": "IMAX",
    "interval_sec": 20,
    "telegram_token": "",
    "telegram_chat_id": "",
    "ntfy_topic": "",
    "discord_webhook": "",
    "alerted_shows": set(),
    "check_count": 0,
    "last_check_time": None,
    "logs": []
}

lock = threading.Lock()

def add_log(msg):
    with lock:
        ts = datetime.now().strftime("%H:%M:%S")
        entry = f"[{ts}] {msg}"
        monitor_state["logs"].append(entry)
        if len(monitor_state["logs"]) > 250:
            monitor_state["logs"].pop(0)

# --- District.in Parser (Next.js Dehydrated State + JSON-LD) ---
def parse_district_shows(url):
    req = urllib.request.Request(
        url,
        headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
        }
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        html = response.read().decode('utf-8')

    found_shows = []
    cinema_name = "Cinema"

    # 1. Parse __NEXT_DATA__
    next_match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
    if next_match:
        try:
            next_data = json.loads(next_match.group(1))
            page_props = next_data.get('props', {}).get('pageProps', {}).get('data', {})
            cinema_name = page_props.get('cinemaName', cinema_name)
            cid = str(page_props.get('cinemaId', ''))

            sessions = page_props.get('pageData', {}).get('sessions', [])
            grouped = page_props.get('groupedMovies', [])

            if not sessions and cid:
                cin_state = page_props.get('serverState', {}).get(cid, {})
                sessions = cin_state.get('pageData', {}).get('sessions', [])
                grouped = cin_state.get('meta', {}).get('movies', [])

            movie_lookup = {}
            for m in grouped:
                mid = m.get('contentId') or m.get('id')
                movie_lookup[mid] = m.get('name') or m.get('label')

            for s in sessions:
                title = movie_lookup.get(s.get('contentId')) or movie_lookup.get(s.get('mid')) or s.get('lang', '') + ' Movie'
                fmt = s.get('scrnFmt') or s.get('premiumLabel') or '2D'
                show_time = s.get('showTime', '')
                avail = s.get('avail', 0)
                total = s.get('total', 0)
                price = s.get('areas', [{}])[0].get('price', 0) if s.get('areas') else 0

                url_path = f"/movies/seat-layout/{s.get('fid')}?encsessionid={s.get('encSessionId')}&fromdate={show_time.split('T')[0]}&freeseating=false&fromsessions=true&type=CINEMAS&contentid={s.get('contentId')}" if s.get('encSessionId') else ""
                book_url = ('https://www.district.in' + url_path) if url_path else url

                found_shows.append({
                    'title': title,
                    'format': fmt,
                    'time': show_time,
                    'audi': s.get('audi', ''),
                    'avail': avail,
                    'total': total,
                    'price': price,
                    'url': book_url
                })
        except Exception as e:
            add_log(f"Parser note: {e}")

    # 2. Parse JSON-LD ScreeningEvents (Advance booking shows)
    ld_matches = re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html, re.DOTALL)
    for block in ld_matches:
        try:
            item = json.loads(block)
            if item.get('@type') == 'ScreeningEvent':
                name = item.get('name', '')
                fmt = item.get('videoFormat') or ('IMAX 3D' if 'IMAX' in name else ('3D' if '3D' in name else '2D'))
                work = item.get('workPresented', {})
                title = work.get('name') or name
                offers = item.get('offers', {})
                price = offers.get('price', 0)
                book_url = offers.get('url') or url
                start_date = item.get('startDate', '')

                exists = any(s['title'].lower() == title.lower() and s['time'] == start_date for s in found_shows)
                if not exists:
                    found_shows.append({
                        'title': title,
                        'format': fmt,
                        'time': start_date,
                        'audi': '',
                        'avail': 'Available',
                        'total': 'Open',
                        'price': price,
                        'url': book_url
                    })
        except Exception:
            pass

    return cinema_name, found_shows

# --- Multi-Channel Notification Dispatcher ---
def send_notifications(shows, cinema_name):
    first = shows[0]
    total_shows = len(shows)
    time_str = first['time'].replace('T', ' ') if 'T' in first['time'] else first['time']
    price_str = f"₹{first['price']}" if first['price'] else "Check site"

    # 1. Telegram
    tg_token = monitor_state["telegram_token"].strip()
    tg_chat = monitor_state["telegram_chat_id"].strip()
    if tg_token and tg_chat:
        tg_text = (
            f"🚨 <b>TICKETS OPEN ON DISTRICT!</b> 🚨\n\n"
            f"🎬 <b>Movie:</b> {first['title']} ({first['format']})\n"
            f"🏛️ <b>Cinema:</b> {cinema_name}\n"
            f"⏰ <b>Showtime:</b> {time_str}\n"
            f"💵 <b>Price:</b> {price_str}\n"
            f"💺 <b>Status:</b> {first['avail']} seats available\n"
            f"🎟️ <i>Total matching shows: {total_shows}</i>\n\n"
            f"👉 <a href='{first['url']}'><b>CLICK HERE TO BOOK SEATS NOW</b></a>"
        )
        try:
            requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={
                    "chat_id": tg_chat,
                    "text": tg_text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": False
                },
                timeout=10
            )
            add_log("Telegram notification sent.")
        except Exception as e:
            add_log(f"Telegram error: {e}")

    # 2. ntfy.sh (Emergency High Priority Phone Push with Sound)
    ntfy_topic = monitor_state["ntfy_topic"].strip()
    if ntfy_topic:
        try:
            body = f"Movie: {first['title']} ({first['format']})\nCinema: {cinema_name}\nShowtime: {time_str}\nPrice: {price_str}\nSeats: {first['avail']}"
            res = requests.post(
                "https://ntfy.sh",
                json={
                    "topic": ntfy_topic,
                    "title": f"🚨 Tickets Open: {first['title']}!",
                    "message": body,
                    "priority": 5,
                    "tags": ["rotating_light", "ticket"],
                    "click": first['url']
                },
                timeout=10
            )
            if res.status_code == 200:
                add_log(f"ntfy.sh push sent to topic '{ntfy_topic}'.")
            else:
                add_log(f"ntfy.sh returned status {res.status_code}: {res.text}")
        except Exception as e:
            add_log(f"ntfy.sh error: {e}")

    # 3. Discord Webhook
    discord_url = monitor_state["discord_webhook"].strip()
    if discord_url:
        try:
            embed = {
                "title": f"🚨 Tickets Open: {first['title']} ({first['format']})",
                "url": first['url'],
                "color": 15158332,
                "fields": [
                    {"name": "Cinema", "value": cinema_name, "inline": True},
                    {"name": "Showtime", "value": time_str, "inline": True},
                    {"name": "Price", "value": str(price_str), "inline": True},
                    {"name": "Seats", "value": f"{first['avail']} open", "inline": True}
                ],
                "footer": {"text": "District.in Ticket Monitor"}
            }
            requests.post(discord_url, json={"content": "@everyone 🔥 TICKETS ARE OPEN!", "embeds": [embed]}, timeout=10)
            add_log("Discord notification sent.")
        except Exception as e:
            add_log(f"Discord error: {e}")

# --- Background Worker Thread ---
def monitor_loop():
    add_log("▶ Monitoring loop started.")
    while monitor_state["running"]:
        try:
            base_url = monitor_state["cinema_url"].split('?')[0]
            target_date = monitor_state["target_date"].strip()
            url = f"{base_url}?fromdate={target_date}" if target_date else base_url

            cinema_name, all_shows = parse_district_shows(url)

            target_movie = monitor_state["movie_filter"].strip().lower()
            movie_keywords = [m.strip() for m in target_movie.split(",") if m.strip()] if target_movie else []
            target_fmt = monitor_state["format_filter"].strip().upper()

            matching = []
            for s in all_shows:
                m_title = s['title'].lower()
                m_fmt = s['format'].upper()

                title_ok = not movie_keywords or any(kw in m_title for kw in movie_keywords)
                fmt_ok = target_fmt == "ANY" or target_fmt in m_fmt
                avail = s['avail']
                seats_ok = avail != 0 and avail != 'Sold Out'

                if title_ok and fmt_ok and seats_ok:
                    matching.append(s)

            with lock:
                monitor_state["check_count"] += 1
                monitor_state["last_check_time"] = datetime.now().strftime("%H:%M:%S")

            if matching:
                new_shows = []
                for s in matching:
                    key = f"{s['title']}_{s['format']}_{s['time']}"
                    if key not in monitor_state["alerted_shows"]:
                        monitor_state["alerted_shows"].add(key)
                        new_shows.append(s)

                if new_shows:
                    add_log(f"🔥 TICKETS FOUND: {len(new_shows)} matching show(s)! Sending alerts to phone...")
                    send_notifications(new_shows, cinema_name)
                else:
                    add_log(f"Target shows open ({len(matching)} found), already notified.")
            else:
                add_log(f"Check #{monitor_state['check_count']}: No target shows open yet (scanned {len(all_shows)} total shows).")

        except Exception as e:
            add_log(f"Fetch error: {e}")

        # Sleep interval with early exit
        for _ in range(monitor_state["interval_sec"]):
            if not monitor_state["running"]:
                break
            time.sleep(1)

    add_log("⏹ Monitoring loop terminated.")

# --- Gradio UI Handlers ---
def start_monitoring(url, date_val, movie_val, fmt_val, interval_val, tg_tok, tg_chat, ntfy_top, disc_url):
    if monitor_state["running"]:
        return "⚠️ Already running!"

    monitor_state["cinema_url"] = url.strip()
    monitor_state["target_date"] = date_val.strip()
    monitor_state["movie_filter"] = movie_val.strip()
    monitor_state["format_filter"] = fmt_val
    monitor_state["interval_sec"] = int(interval_val)
    monitor_state["telegram_token"] = tg_tok.strip()
    monitor_state["telegram_chat_id"] = tg_chat.strip()
    monitor_state["ntfy_topic"] = ntfy_top.strip()
    monitor_state["discord_webhook"] = disc_url.strip()
    monitor_state["alerted_shows"] = set()
    monitor_state["check_count"] = 0
    monitor_state["running"] = True

    thread = threading.Thread(target=monitor_loop, daemon=True)
    monitor_state["thread"] = thread
    thread.start()

    return "🟢 Monitoring started successfully!"

def stop_monitoring():
    if not monitor_state["running"]:
        return "⚠️ Monitor is not running."
    monitor_state["running"] = False
    return "⏹ Stop requested."

# Decorated for ZeroGPU startup check compliance
@gpu_decorator
def test_notification(tg_tok, tg_chat, ntfy_top, disc_url):
    monitor_state["telegram_token"] = tg_tok.strip()
    monitor_state["telegram_chat_id"] = tg_chat.strip()
    monitor_state["ntfy_topic"] = ntfy_top.strip()
    monitor_state["discord_webhook"] = disc_url.strip()

    dummy_show = [{
        'title': 'Test Movie',
        'format': 'IMAX 3D',
        'time': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'avail': '120',
        'price': '450',
        'url': monitor_state["cinema_url"]
    }]
    send_notifications(dummy_show, "Test Cinema - District.in")
    return "✅ Test notification sent! Check your phone."

def poll_status():
    status = "🟢 Running" if monitor_state["running"] else "🔴 Stopped"
    stats = (
        f"**Status:** {status}\n\n"
        f"**Checks completed:** {monitor_state['check_count']}\n\n"
        f"**Last check:** {monitor_state['last_check_time'] or 'Never'}"
    )
    logs_text = "\n".join(monitor_state["logs"])
    return stats, logs_text

# --- Gradio UI Layout ---
with gr.Blocks(title="District Ticket Monitor 🎟️", theme=gr.themes.Soft()) as demo:
    gr.Markdown("# 🎟️ District.in 24/7 Movie Ticket & Seat Monitor")
    gr.Markdown("Monitors showtimes and seat openings on District by Zomato and sends instant alerts to your phone.")

    with gr.Row():
        with gr.Column(scale=2):
            cin_url_input = gr.Textbox(
                label="Cinema URL (from District.in)",
                value="https://www.district.in/movies/inox-phoenix-market-city-formerly-jazz-cinemas-velachery-chennai-CD1020779",
                placeholder="https://www.district.in/movies/..."
            )
            with gr.Row():
                movie_input = gr.Textbox(label="Movie Keyword Filter", value="Ramayana", placeholder="e.g. Ramayana, Jailer (or leave blank for all)")
                format_input = gr.Dropdown(label="Screen Format", choices=["ANY", "IMAX", "4DX", "3D", "2D"], value="IMAX")
            with gr.Row():
                date_input = gr.Textbox(label="Target Date (YYYY-MM-DD)", placeholder="Optional (e.g. 2026-11-06), leave blank for today")
                interval_slider = gr.Slider(label="Check Interval (seconds)", minimum=10, maximum=120, value=20, step=5)

            gr.Markdown("### 📱 Phone Push Notifications")
            with gr.Tabs():
                with gr.Tab("ntfy.sh (Easiest — 30 sec setup)"):
                    gr.Markdown("1. Download the free **ntfy** app on Android or iOS (or open [ntfy.sh](https://ntfy.sh)).\n2. Subscribe to any unique secret topic name (e.g. `district_ramayana_alert_9182`).")
                    ntfy_input = gr.Textbox(label="ntfy Topic Name", placeholder="e.g. district_ramayana_alert_9182")

                with gr.Tab("Telegram Bot"):
                    gr.Markdown("1. Message `@BotFather` on Telegram to create a bot and get `Token`.\n2. Message `@userinfobot` to get your `Chat ID`.")
                    with gr.Row():
                        tg_tok_input = gr.Textbox(label="Bot Token", type="password", placeholder="123456:ABC-DEF...")
                        tg_chat_input = gr.Textbox(label="Your Chat ID", placeholder="123456789")

                with gr.Tab("Discord Webhook"):
                    disc_input = gr.Textbox(label="Discord Webhook URL", placeholder="https://discord.com/api/webhooks/...")

            test_btn = gr.Button("🔔 Send Test Notification to Phone", variant="secondary")
            test_status_lbl = gr.Markdown("")

            with gr.Row():
                start_btn = gr.Button("▶ Start 24/7 Monitoring", variant="primary", scale=2)
                stop_btn = gr.Button("⏹ Stop Monitoring", variant="stop", scale=1)

            action_status = gr.Markdown("")

        with gr.Column(scale=1):
            stats_box = gr.Markdown("**Status:** 🔴 Stopped\n\n**Checks completed:** 0\n\n**Last check:** Never")
            logs_box = gr.Textbox(label="Live Activity Log", lines=20, max_lines=28, interactive=False)

    # Event handlers
    test_btn.click(test_notification, inputs=[tg_tok_input, tg_chat_input, ntfy_input, disc_input], outputs=[test_status_lbl])
    start_btn.click(start_monitoring, inputs=[cin_url_input, date_input, movie_input, format_input, interval_slider, tg_tok_input, tg_chat_input, ntfy_input, disc_input], outputs=[action_status])
    stop_btn.click(stop_monitoring, outputs=[action_status])

    # Auto-refresh status & log box every 2 seconds
    timer = gr.Timer(2)
    timer.tick(poll_status, outputs=[stats_box, logs_box])

demo.queue().launch(server_name="0.0.0.0", server_port=7860)
