import os
import re
import json
import time
import uuid
import threading
import urllib.request
import requests
import gradio as gr
from datetime import datetime, timezone, timedelta

# --- Indian Standard Time ---
# Hugging Face servers don't run on Indian time, so datetime.now() shows the
# server's clock. India has no daylight saving, so a fixed +5:30 offset is exact.
IST = timezone(timedelta(hours=5, minutes=30))

def now_ist():
    return datetime.now(IST)

# --- ZeroGPU Compatibility Layer ---
# This app never needs a GPU. A ZeroGPU Space refuses to start unless at least one
# function is decorated with @spaces.GPU, so we decorate a no-op that nothing calls.
# Never put the decorator on a real button handler: every click spends GPU quota.
try:
    import spaces

    @spaces.GPU
    def _zerogpu_placeholder():
        pass
except ImportError:
    pass

# --- Multi-User Task Storage ---
TASKS_FILE = "district_tasks.json"
tasks_lock = threading.Lock()

def load_tasks():
    if os.path.exists(TASKS_FILE):
        try:
            with open(TASKS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_tasks(tasks_dict):
    try:
        with open(TASKS_FILE, 'w', encoding='utf-8') as f:
            json.dump(tasks_dict, f, indent=2)
    except Exception:
        pass

# Global state
app_state = {
    "tasks": load_tasks(),
    "worker_running": False,
    "thread": None,
    "interval_sec": 5,
    "check_count": 0,
    "last_check_time": None,
    "logs": []
}

def add_log(msg):
    with tasks_lock:
        ts = now_ist().strftime("%H:%M:%S")
        entry = f"[{ts}] {msg}"
        app_state["logs"].append(entry)
        if len(app_state["logs"]) > 250:
            app_state["logs"].pop(0)

# --- District.in Parser ---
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

# --- Dispatcher to Specific Task's Channels ---
def send_task_notification(task, shows, cinema_name, alert_idx=1, max_alerts=1):
    first = shows[0]
    total_shows = len(shows)
    time_str = first['time'].replace('T', ' ') if 'T' in first['time'] else first['time']
    price_str = f"₹{first['price']}" if first['price'] else "Check site"
    spam_tag = f"[{alert_idx}/{max_alerts}]" if max_alerts > 1 else ""

    # 1. ntfy.sh (JSON API - UTF-8 safe)
    ntfy_topic = task.get("ntfy_topic", "").strip()
    if ntfy_topic:
        try:
            body = (
                f"🚨 ALERT {alert_idx} OF {max_alerts}!\n"
                f"Movie: {first['title']} ({first['format']})\n"
                f"Cinema: {cinema_name}\n"
                f"Showtime: {time_str}\n"
                f"Price: {price_str}\n"
                f"Seats: {first['avail']}"
            )
            res = requests.post(
                "https://ntfy.sh",
                json={
                    "topic": ntfy_topic,
                    "title": f"🚨 {spam_tag} Tickets Open: {first['title']}!".strip(),
                    "message": body,
                    "priority": 5,
                    "tags": ["rotating_light", "ticket"],
                    "click": first['url']
                },
                timeout=10
            )
            if res.status_code == 200:
                add_log(f"ntfy.sh push sent for [{task.get('user_label', 'User')}] ({alert_idx}/{max_alerts}) to '{ntfy_topic}'.")
            else:
                add_log(f"ntfy error for [{task.get('user_label')}]: status {res.status_code}")
        except Exception as e:
            add_log(f"ntfy send error: {e}")

    # 2. Telegram
    tg_token = task.get("telegram_token", "").strip()
    tg_chat = task.get("telegram_chat_id", "").strip()
    if tg_token and tg_chat:
        tg_text = (
            f"🚨 <b>TICKETS OPEN ON DISTRICT! {spam_tag}</b> 🚨\n\n"
            f"👤 <b>Watcher:</b> {task.get('user_label', 'Watcher')}\n"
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
            add_log(f"Telegram alert sent for [{task.get('user_label')}] ({alert_idx}/{max_alerts}).")
        except Exception as e:
            add_log(f"Telegram send error: {e}")

    # 3. Discord Webhook
    discord_url = task.get("discord_webhook", "").strip()
    if discord_url:
        try:
            embed = {
                "title": f"🚨 {spam_tag} Tickets Open: {first['title']} ({first['format']})",
                "url": first['url'],
                "color": 15158332,
                "fields": [
                    {"name": "Cinema", "value": cinema_name, "inline": True},
                    {"name": "Showtime", "value": time_str, "inline": True},
                    {"name": "Price", "value": str(price_str), "inline": True},
                    {"name": "Alert", "value": f"{alert_idx} of {max_alerts}", "inline": True}
                ],
                "footer": {"text": "District.in Ticket Monitor"}
            }
            requests.post(discord_url, json={"content": "@everyone 🔥 TICKETS ARE OPEN!", "embeds": [embed]}, timeout=10)
            add_log(f"Discord alert sent for [{task.get('user_label')}].")
        except Exception as e:
            add_log(f"Discord send error: {e}")

# --- Background Worker (Shared Polling Engine) ---
def multi_monitor_loop():
    add_log("▶ Multi-user monitoring engine started.")
    while app_state["worker_running"]:
        active_tasks = []
        with tasks_lock:
            active_tasks = [t for t in app_state["tasks"].values() if t.get("status") == "Active"]

        if not active_tasks:
            time.sleep(3)
            continue

        try:
            # Group active tasks by unique (cinema_url, target_date) to pool HTTP requests!
            grouped_queries = {}
            for t in active_tasks:
                base = t["cinema_url"].split("?")[0].strip()
                d = t.get("target_date", "").strip()
                query_url = f"{base}?fromdate={d}" if d else base
                if query_url not in grouped_queries:
                    grouped_queries[query_url] = []
                grouped_queries[query_url].append(t)

            for query_url, task_list in grouped_queries.items():
                if not app_state["worker_running"]:
                    break

                try:
                    cinema_name, all_shows = parse_district_shows(query_url)

                    # Check criteria for each task watching this cinema
                    for task in task_list:
                        raw_filter = task.get("movie_filter", "").strip().lower()
                        keywords = [k.strip() for k in raw_filter.split(",") if k.strip()] if raw_filter else []
                        target_fmt = task.get("format_filter", "ANY").strip().upper()

                        matching = []
                        for s in all_shows:
                            m_title = s['title'].lower()
                            m_fmt = s['format'].upper()
                            avail = s['avail']

                            title_ok = not keywords or any(kw in m_title for kw in keywords)
                            fmt_ok = target_fmt == "ANY" or target_fmt in m_fmt
                            seats_ok = avail != 0 and avail != 'Sold Out'

                            if title_ok and fmt_ok and seats_ok:
                                matching.append(s)

                        if matching:
                            max_alerts = int(task.get("max_alerts", 5))
                            current_alerts = int(task.get("alert_count", 0))

                            if current_alerts < max_alerts:
                                with tasks_lock:
                                    task["alert_count"] = current_alerts + 1
                                    save_tasks(app_state["tasks"])

                                add_log(f"🔥 [{task.get('user_label')}]: [Alert {task['alert_count']}/{max_alerts}] Target shows open ({len(matching)} found)! Sending alert...")
                                send_task_notification(task, matching, cinema_name, task["alert_count"], max_alerts)
                            else:
                                add_log(f"[{task.get('user_label')}]: Shows open, alert spam limit reached ({max_alerts}/{max_alerts}).")
                        else:
                            add_log(f"[{task.get('user_label')}]: Checked {cinema_name} ({len(all_shows)} shows scanned, none matched yet).")

                except Exception as e:
                    add_log(f"Error checking {query_url[:60]}: {e}")

            with tasks_lock:
                app_state["check_count"] += 1
                app_state["last_check_time"] = now_ist().strftime("%H:%M:%S IST")

        except Exception as e:
            add_log(f"Worker iteration error: {e}")

        # Sleep for user-configured interval (5s, 10s, 15s...)
        current_interval = max(5, int(app_state.get("interval_sec", 5)))
        for _ in range(current_interval):
            if not app_state["worker_running"]:
                break
            time.sleep(1)

    add_log("⏹ Monitoring engine stopped.")

def ensure_worker_started():
    if not app_state["worker_running"]:
        app_state["worker_running"] = True
        thread = threading.Thread(target=multi_monitor_loop, daemon=True)
        app_state["thread"] = thread
        thread.start()

# --- Gradio UI Actions ---
def add_new_watcher(user_name, cin_url, movie_names, fmt_val, date_val, interval_val, max_alerts_val, ntfy_top, tg_tok, tg_chat, disc_url):
    if not cin_url or not cin_url.startswith("http"):
        return "❌ Please enter a valid District.in cinema URL!", get_tasks_table()

    # Update global check interval to whatever the user chose
    new_interval = max(5, int(interval_val or 5))
    app_state["interval_sec"] = new_interval

    task_id = "w_" + uuid.uuid4().hex[:6]
    name = user_name.strip() or f"User-{len(app_state['tasks'])+1}"

    new_task = {
        "id": task_id,
        "user_label": name,
        "cinema_url": cin_url.strip(),
        "target_date": date_val.strip(),
        "movie_filter": movie_names.strip(),
        "format_filter": fmt_val,
        "max_alerts": int(max_alerts_val or 5),
        "alert_count": 0,
        "ntfy_topic": ntfy_top.strip(),
        "telegram_token": tg_tok.strip(),
        "telegram_chat_id": tg_chat.strip(),
        "discord_webhook": disc_url.strip(),
        "status": "Active",
        "created_at": now_ist().strftime("%d-%b %H:%M"),
        "alerted_shows": []
    }

    with tasks_lock:
        app_state["tasks"][task_id] = new_task
        save_tasks(app_state["tasks"])

    ensure_worker_started()
    add_log(f"➕ Added new watcher '{name}' for '{movie_names or 'All'}' (Interval: {new_interval}s, Spam limit: {new_task['max_alerts']}).")
    return f"✅ Watcher '{name}' added! Checking every {new_interval}s with up to {new_task['max_alerts']} alerts.", get_tasks_table()

def delete_watcher(task_id):
    if not task_id:
        return "Select a watcher to delete.", get_tasks_table()
    with tasks_lock:
        if task_id in app_state["tasks"]:
            del app_state["tasks"][task_id]
            save_tasks(app_state["tasks"])
            add_log(f"🗑️ Deleted watcher {task_id}.")
            return f"🗑️ Deleted watcher {task_id}.", get_tasks_table()
    return "Watcher not found.", get_tasks_table()

def reset_task_alerts(task_id):
    if not task_id:
        return "Enter a Task ID to reset.", get_tasks_table()
    with tasks_lock:
        if task_id in app_state["tasks"]:
            app_state["tasks"][task_id]["alert_count"] = 0
            save_tasks(app_state["tasks"])
            add_log(f"🔄 Reset alert count to 0 for {task_id}.")
            return f"🔄 Alert count reset to 0 for {task_id}!", get_tasks_table()
    return "Task not found.", get_tasks_table()

def toggle_worker_status():
    if app_state["worker_running"]:
        app_state["worker_running"] = False
        return "⏹ Monitoring Paused."
    else:
        ensure_worker_started()
        return "▶ Monitoring Running."

def change_interval(val):
    new_sec = max(5, int(val))
    app_state["interval_sec"] = new_sec
    add_log(f"⏱️ Check interval changed to {new_sec} seconds.")
    return f"⏱️ Check interval set to {new_sec}s"

def test_user_notification(user_name, cin_url, ntfy_top, tg_tok, tg_chat, disc_url):
    dummy_task = {
        "user_label": user_name.strip() or "Test User",
        "ntfy_topic": ntfy_top.strip(),
        "telegram_token": tg_tok.strip(),
        "telegram_chat_id": tg_chat.strip(),
        "discord_webhook": disc_url.strip()
    }
    dummy_show = [{
        'title': 'Test Movie',
        'format': 'IMAX 3D',
        'time': now_ist().strftime('%Y-%m-%d %H:%M'),
        'avail': '120',
        'price': '450',
        'url': cin_url.strip() if cin_url else "https://www.district.in"
    }]
    send_task_notification(dummy_task, dummy_show, "District Cinema", alert_idx=1, max_alerts=5)
    return "🔔 Test notification dispatched! Check your phone."

def get_tasks_table():
    with tasks_lock:
        rows = []
        for tid, t in app_state["tasks"].items():
            alerts_to = []
            if t.get("ntfy_topic"): alerts_to.append(f"ntfy:{t['ntfy_topic']}")
            if t.get("telegram_chat_id"): alerts_to.append(f"TG:{t['telegram_chat_id']}")
            if t.get("discord_webhook"): alerts_to.append("Discord")

            cin_slug = t["cinema_url"].split("/movies/")[-1].split("?")[0][:30] + "..."
            alert_progress = f"{t.get('alert_count', 0)} / {t.get('max_alerts', 5)}"

            rows.append([
                tid,
                t.get("user_label", ""),
                cin_slug,
                t.get("movie_filter") or "All Movies",
                t.get("format_filter", "ANY"),
                t.get("target_date") or "Today",
                alert_progress,
                ", ".join(alerts_to) or "None set",
                t.get("status", "Active")
            ])
        return rows

def poll_status():
    with tasks_lock:
        active_count = sum(1 for t in app_state["tasks"].values() if t.get("status") == "Active")
    interval_val = app_state.get("interval_sec", 5)
    status = f"🟢 Running (every {interval_val}s)" if app_state["worker_running"] else "🔴 Stopped"
    stats = (
        f"**Engine Status:** {status}\n\n"
        f"**Check Speed:** Sweeps every {interval_val} seconds\n\n"
        f"**Active Watchers:** {active_count} users/tasks\n\n"
        f"**Sweeps Completed:** {app_state['check_count']}\n\n"
        f"**Last Checked:** {app_state['last_check_time'] or 'Never'}"
    )
    logs_text = "\n".join(app_state["logs"])
    return stats, logs_text, get_tasks_table()

# --- Gradio UI Layout ---
with gr.Blocks(title="District Multi-User Ticket Monitor 🎟️", theme=gr.themes.Soft()) as demo:
    gr.Markdown("# 🎟️ District.in Multi-User Movie Ticket & Seat Monitor")
    gr.Markdown("Multiple people can add watchers for different cinemas, movies, and dates. Alerts are sent to your personal phone!")

    with gr.Tabs():
        with gr.Tab("➕ Add New Watcher"):
            with gr.Row():
                with gr.Column(scale=2):
                    with gr.Row():
                        user_name_input = gr.Textbox(label="Your Name / Label", placeholder="e.g. Arun, Suresh, Myself", value="Me")
                        target_date_input = gr.Textbox(label="Target Date (YYYY-MM-DD)", placeholder="e.g. 2026-11-06 (or blank for today)")

                    cin_url_input = gr.Textbox(
                        label="District Cinema URL",
                        value="https://www.district.in/movies/inox-phoenix-market-city-formerly-jazz-cinemas-velachery-chennai-CD1020779",
                        placeholder="https://www.district.in/movies/..."
                    )

                    with gr.Row():
                        movie_filter_input = gr.Textbox(label="Movie Keyword(s)", value="Ramayana", placeholder="e.g. Ramayana, Jailer 2 (comma-separated or blank)")
                        format_filter_input = gr.Dropdown(label="Format", choices=["ANY", "IMAX", "4DX", "3D", "2D"], value="IMAX")

                    with gr.Row():
                        interval_slider = gr.Slider(
                            label="⏱️ Check Interval (seconds)",
                            minimum=5,
                            maximum=60,
                            value=5,
                            step=5,
                            info="How often the engine checks District (5s, 10s, 15s...)"
                        )
                        max_alerts_slider = gr.Slider(
                            label="🚨 Alarm Spam Count (Number of alerts)",
                            minimum=1,
                            maximum=20,
                            value=5,
                            step=1,
                            info="How many times it rings your phone every check"
                        )

                    gr.Markdown("#### 📱 Where should we alert you?")
                    with gr.Tabs():
                        with gr.Tab("ntfy.sh (Recommended)"):
                            gr.Markdown("Download the free **ntfy** app on your phone and enter your topic name:")
                            ntfy_topic_input = gr.Textbox(label="Your ntfy Topic Name", placeholder="e.g. arun_tickets_982")

                        with gr.Tab("Telegram Bot"):
                            gr.Markdown("Enter your Telegram Bot Token & Chat ID:")
                            with gr.Row():
                                tg_token_input = gr.Textbox(label="Bot Token", type="password", placeholder="123456:ABC-DEF...")
                                tg_chat_input = gr.Textbox(label="Your Chat ID", placeholder="123456789")

                        with gr.Tab("Discord Webhook"):
                            disc_hook_input = gr.Textbox(label="Discord Webhook URL", placeholder="https://discord.com/api/webhooks/...")

                    with gr.Row():
                        test_notify_btn = gr.Button("🔔 Test My Phone Alert", variant="secondary")
                        add_task_btn = gr.Button("🚀 Add Watcher & Start Tracking", variant="primary", scale=2)

                    add_result_lbl = gr.Markdown("")

                with gr.Column(scale=1):
                    engine_stats_box = gr.Markdown("**Engine Status:** Starting...\n\n**Active Watchers:** 0")
                    gr.Markdown("### ⚙️ Quick Control")
                    toggle_engine_btn = gr.Button("⏯ Toggle Pause/Resume", variant="secondary")

        with gr.Tab("📋 Active Watchers Dashboard"):
            gr.Markdown("### Currently Active Cinema Watchers")
            tasks_table = gr.Dataframe(
                headers=["Task ID", "User", "Cinema", "Movie Filter", "Format", "Date", "Alerts Sent / Limit", "Alerts To", "Status"],
                value=get_tasks_table(),
                interactive=False
            )
            with gr.Row():
                selected_task_id = gr.Textbox(label="Task ID", placeholder="e.g. w_abc123")
                reset_count_btn = gr.Button("🔄 Reset Alert Count", variant="secondary")
                delete_task_btn = gr.Button("🗑️ Delete Selected Watcher", variant="stop")
            manage_status_lbl = gr.Markdown("")

        with gr.Tab("📜 Live Scraper Logs"):
            live_logs_box = gr.Textbox(label="Live Engine Activity Log", lines=22, max_lines=30, interactive=False)

    # Handlers
    test_notify_btn.click(
        test_user_notification,
        inputs=[user_name_input, cin_url_input, ntfy_topic_input, tg_token_input, tg_chat_input, disc_hook_input],
        outputs=[add_result_lbl]
    )

    add_task_btn.click(
        add_new_watcher,
        inputs=[user_name_input, cin_url_input, movie_filter_input, format_filter_input, target_date_input, interval_slider, max_alerts_slider, ntfy_topic_input, tg_token_input, tg_chat_input, disc_hook_input],
        outputs=[add_result_lbl, tasks_table]
    )

    delete_task_btn.click(
        delete_watcher,
        inputs=[selected_task_id],
        outputs=[manage_status_lbl, tasks_table]
    )

    reset_count_btn.click(
        reset_task_alerts,
        inputs=[selected_task_id],
        outputs=[manage_status_lbl, tasks_table]
    )

    toggle_engine_btn.click(toggle_worker_status, outputs=[add_result_lbl])
    interval_slider.change(change_interval, inputs=[interval_slider], outputs=[add_result_lbl])

    # Auto-poll status and logs
    timer = gr.Timer(3)
    timer.tick(poll_status, outputs=[engine_stats_box, live_logs_box, tasks_table])

# Auto-start engine if any tasks exist on launch
ensure_worker_started()

demo.queue().launch(server_name="0.0.0.0", server_port=7860)
