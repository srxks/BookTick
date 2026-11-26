"""BookTick: phone alerts the moment movie tickets open on District.

This file lays out the page and wires its events. The work happens in booktick/:
district.py reads District, engine.py checks watchers, tracker.py runs the seat trackers and
their reports, alerts.py sends alerts,
storage.py saves them, access.py decides who can see and change what, views.py and
handlers.py build the page, and static/ holds its CSS and JS.
"""
import json

import gradio as gr

from booktick import handlers as h
from booktick.actions import register as register_actions
from booktick.api import register as register_api
from booktick.guide import GUIDE_HTML
from booktick.seatmap import register as register_seatmap
from booktick.share import register as register_share
from booktick.feedback import register as register_feedback
from booktick.tracker import register as register_reports
from booktick.config import (APP_NAME, DEFAULT_CINEMA_LABEL, DEFAULT_CITY, DEFAULT_URL, FORMAT_CHOICES, MAX_ALERTS,
                             MAX_INTERVAL, MIN_INTERVAL, SEATS_MIN_DEFAULT, SEATS_MIN_MAX, WEBSITE_URL)
from booktick.core import state, today_ist
from booktick.district import city_label
from booktick.engine import start_engine
from booktick.storage import start_storage
from booktick.theme import CSS, HEAD, favicon_file, theme
from booktick.traffic import start_traffic
from booktick.views import (NTFY_CONNECT, NTFY_NOTE, TELEGRAM_STEPS, about_html, admin_status_html, cinema_picker_html,
                            date_picker_html, format_picker_html, engine_note_html, footer_html, header_html, hint, icon,
                            logs_skeleton, movie_picker_html, moved_html, phone_tip_html,
                            status_skeleton, step_head, watchers_skeleton)

# ---------------------------------------------------------------------------
# ZeroGPU compatibility
# ---------------------------------------------------------------------------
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


def live_region(region, html):
    """A block whose content the browser patches in place (see BookTick.render in app.js).

    Python never re-renders it. Fresh HTML goes into a hidden textbox, and its change
    event hands the HTML to the page script.
    """
    gr.HTML(f'<div class="bt-live-root" data-region="{region}">{html}</div>', elem_classes="bt-root-html")
    source = gr.Textbox(value=html, elem_classes="bt-hidden", show_label=False, container=False, max_lines=1)
    source.change(None, inputs=[source], js=f"(h) => (window.BookTick ? window.BookTick.render('{region}', h) : [])")
    return source


def hidden_box(elem_id=None, value=""):
    return gr.Textbox(value=value, elem_id=elem_id, elem_classes="bt-hidden", show_label=False, container=False, max_lines=1)


JS = "window.BookTick"  # every js= hook checks the page script loaded first

with gr.Blocks(title=f"{APP_NAME} · Movie ticket alerts for District", theme=theme, css=CSS, head=HEAD) as demo:
    # Per-tab, server-side: whose watchers these are, and whether this tab is the admin.
    session = gr.State({})

    if WEBSITE_URL:  # the website is live: a banner that opens it, with this browser's watchers
        gr.HTML(moved_html(WEBSITE_URL), elem_classes="bt-root-html")
    gr.HTML(header_html(), elem_classes="bt-root-html")
    status_box = live_region("status", status_skeleton())

    with gr.Tabs(elem_id="bt-tabs"):
        # --- New watcher -----------------------------------------------------
        with gr.Tab("New watcher", id="new", elem_id="tab-new"):
            with gr.Row(equal_height=False):
                with gr.Column(min_width=340, elem_classes=["bt-stack", "bt-form"]):
                    edit_banner = gr.HTML(visible=False, elem_id="bt-edit-banner")  # while a watcher is being edited
                    with gr.Column(elem_classes="bt-step"):
                        gr.HTML(step_head("1", "Pick your show", "The movie, then where and when you'd watch it."))
                        city_input = gr.Dropdown(
                            label="City", choices=[(city_label(DEFAULT_CITY), DEFAULT_CITY)], value=DEFAULT_CITY,
                            info="Type to search 790+ cities.", min_width=180, elem_id="bt-city",
                            elem_classes=["bt-dd", "bt-dir"],
                        )
                        gr.HTML(movie_picker_html(), elem_classes="bt-root-html")
                        gr.HTML(cinema_picker_html(), elem_classes="bt-root-html")
                        cinema_info = gr.HTML(elem_id="bt-cinema-info", elem_classes="bt-root-html")
                        gr.HTML(format_picker_html(), elem_classes="bt-root-html")
                        gr.HTML(date_picker_html(today_ist()), elem_classes="bt-root-html")
                        slots_input = gr.CheckboxGroup(
                            label="Show time", choices=h.SLOT_CHOICES, value=[], elem_id="bt-slots",
                            info="Leave all unticked for any time. Morning is before 12 PM, afternoon 12–4, "
                                 "evening 4–8, night after 8.",
                        )
                        with gr.Accordion("Or paste a cinema link", open=False, elem_classes="bt-accordion") as link_accordion:
                            cin_url_input = gr.Textbox(
                                label="Cinema page on District",
                                value="",
                                max_lines=1,
                                placeholder="https://www.district.in/movies/...",
                                info="For a cinema that isn't in the list: open it on district.in and copy the link from the "
                                     "address bar. It's added to your cinemas.",
                            )
                        preview_btn = gr.Button("Preview shows", variant="secondary")
                        preview_out = gr.HTML(elem_id="bt-preview")

                    with gr.Column(elem_classes="bt-step"):
                        gr.HTML(step_head("2", "Where should we alert you?", "Fill in one or more. ntfy is the quickest."))
                        with gr.Tabs(elem_id="bt-channel-tabs"):
                            with gr.Tab("ntfy (easiest)"):
                                gr.HTML('<p class="bt-hint">Install the free <b>ntfy</b> app, tap <b>+</b> and subscribe to a topic. Enter the same topic here.</p>')
                                ntfy_topic_input = gr.Textbox(label="ntfy topic", placeholder="e.g. arun_tickets_982", max_lines=1,
                                                              elem_id="bt-ntfy")
                                gr.HTML(NTFY_NOTE + NTFY_CONNECT, elem_classes="bt-root-html")
                                # Filled in by static/ntfy_connect.js: never shown, and never sent back to the page.
                                ntfy_token_input = gr.Textbox(type="password", max_lines=1, elem_id="bt-ntfy-token",
                                                              elem_classes="bt-hidden", show_label=False)
                                gr.HTML(phone_tip_html("bt-test-btn"), elem_classes="bt-root-html")
                            with gr.Tab("Telegram"):
                                gr.HTML(TELEGRAM_STEPS)
                                with gr.Row():
                                    tg_token_input = gr.Textbox(label="Bot token", type="password", placeholder="123456789:AAH…")
                                    tg_chat_input = gr.Textbox(label="Chat ID", placeholder="123456789", max_lines=1)
                                gr.HTML(phone_tip_html("bt-test-btn", "Telegram"), elem_classes="bt-root-html")
                            with gr.Tab("Discord"):
                                gr.HTML('<p class="bt-hint">In your server: <b>Edit channel → Integrations → Webhooks → New webhook</b>, then copy its URL.</p>')
                                disc_hook_input = gr.Textbox(label="Webhook URL", placeholder="https://discord.com/api/webhooks/…", max_lines=1)

                    with gr.Column(elem_classes="bt-step"):
                        gr.HTML(step_head("3", "Start watching", "Send a test alert to check it reaches you, then start. "
                                                                 "The other settings suit most people as they are."))
                        with gr.Accordion("More settings (optional)", open=False, elem_classes="bt-accordion",
                                          elem_id="bt-more-acc"):
                            user_name_input = gr.Textbox(
                                label="Your name", value="", placeholder="e.g. Arun", max_lines=1, elem_id="bt-name",
                                info="Shown on the watcher card so you can spot yours.",
                            )
                            max_alerts_slider = gr.Slider(
                                label="Alerts when bookings open", minimum=1, maximum=MAX_ALERTS, value=MAX_ALERTS,
                                step=1,
                                info="The first alert plus reminders, one per check, until you tap a button in one. "
                                     "After that, BookTick still tells you if seats free up or bookings close and reopen.",
                            )
                            seats_min_input = gr.Slider(
                                label="Seats released alerts", minimum=0, maximum=SEATS_MIN_MAX, value=SEATS_MIN_DEFAULT,
                                step=1,
                                info="Once bookings are open, alert when a show already on sale gets at least this "
                                     "many seats back at once (unblocked, or back from sold out). Booking for 10? Set "
                                     "10, and a seat or two coming back won't disturb you. 0 turns these alerts off.",
                            )
                            with gr.Accordion("Only seats in certain rows (optional)", open=False,
                                              elem_classes="bt-accordion", elem_id="bt-rows-acc"):
                                gr.HTML('<p class="bt-hint">For one cinema: pick from which row to which row. Seats '
                                        'released alerts then come only when that many seats are free <b>next to each '
                                        'other</b> in those rows. An IMAX watcher sees just the IMAX screen.</p>'
                                        '<div id="bt-rows-now" class="bt-rows-now"></div>', elem_classes="bt-root-html")
                                rows_btn = gr.Button("Show rows", variant="secondary", size="sm", elem_id="bt-rows-btn")
                                rows_out = gr.HTML(elem_id="bt-rows-preview")
                        with gr.Row(elem_classes="bt-cta-row"):
                            test_notify_btn = gr.Button("Send test alert", variant="secondary", scale=1, min_width=150,
                                                        elem_id="bt-test-btn")
                            add_task_btn = gr.Button("Start watching", variant="primary", scale=2, min_width=180,
                                                     elem_id="bt-save-btn")
                        cancel_edit_btn = gr.Button("Cancel editing", variant="secondary", visible=False,
                                                    elem_id="bt-cancel-edit")
                        add_result_lbl = gr.HTML(elem_id="bt-add-result")


        # --- Watchers --------------------------------------------------------
        with gr.Tab("Watchers", id="watchers", elem_id="tab-watchers") as watchers_tab:
            watchers_box = live_region("watchers", watchers_skeleton())

        # --- Seat tracker ----------------------------------------------------
        with gr.Tab("Seat tracker", id="tracker", elem_id="tab-tracker", visible=False) as tracker_tab:  # admin only
            trackers_box = live_region("trackers", "")
            with gr.Row(equal_height=False):
                with gr.Column(min_width=340, elem_classes=["bt-stack", "bt-form"]):
                    with gr.Column(elem_classes="bt-step"):
                        gr.HTML(step_head(icon("seat"), "Track how seats are blocked",
                                          "Some cinemas hold seats back and release them before the show. Pick a cinema "
                                          "and a day: BookTick notes every time seats come back or go in one go, and "
                                          "sends you a report after the last show starts."))
                        with gr.Row():
                            tr_city = gr.Dropdown(
                                label="City", choices=[(city_label(DEFAULT_CITY), DEFAULT_CITY)], value=DEFAULT_CITY,
                                scale=2, min_width=180, elem_classes="bt-dd",
                            )
                            tr_cinema = gr.Dropdown(
                                label="Cinema", choices=[(DEFAULT_CINEMA_LABEL, DEFAULT_URL)], value=DEFAULT_URL,
                                info="Type part of the name or the area.", scale=3, min_width=240, elem_classes="bt-dd",
                            )
                        with gr.Row():
                            tr_day = gr.Dropdown(label="Day", choices=h.tracker_days(), value=today_ist(),
                                                 info="Today or the next few days.", min_width=170, elem_classes="bt-dd")
                            tr_format = gr.Dropdown(label="Format", choices=FORMAT_CHOICES, value="ANY",
                                                    allow_custom_value=True, info="ANY follows every format.",
                                                    min_width=150, elem_classes="bt-dd")
                        tr_movie = gr.Dropdown(label="Movie", choices=[h.ALL_MOVIES], value=h.ALL_MOVIES,
                                               allow_custom_value=True, elem_classes="bt-dd",
                                               info="Every movie at the cinema, or just one.")
                    with gr.Column(elem_classes="bt-step"):
                        gr.HTML(step_head(icon("bell"), "Where should the report go?", "Fill in one or more, like for alerts."))
                        tr_name = gr.Textbox(label="Your name", value="", placeholder="e.g. Arun", max_lines=1, elem_id="bt-tr-name",
                                             info="Shown on the tracker card so you can spot yours.")
                        with gr.Tabs(elem_id="bt-tr-channel-tabs"):
                            with gr.Tab("ntfy"):
                                tr_ntfy = gr.Textbox(label="ntfy topic", placeholder="e.g. arun_tickets_982", max_lines=1,
                                                     elem_id="bt-tr-ntfy")
                                gr.HTML(phone_tip_html("bt-tr-test-btn"), elem_classes="bt-root-html")
                            with gr.Tab("Telegram"):
                                gr.HTML(TELEGRAM_STEPS)
                                with gr.Row():
                                    tr_tg_token = gr.Textbox(label="Bot token", type="password", placeholder="123456789:AAH…")
                                    tr_tg_chat = gr.Textbox(label="Chat ID", placeholder="123456789", max_lines=1)
                            with gr.Tab("Discord"):
                                tr_discord = gr.Textbox(label="Webhook URL", placeholder="https://discord.com/api/webhooks/…",
                                                        max_lines=1)
                        with gr.Row(elem_classes="bt-cta-row"):
                            tr_test_btn = gr.Button("Send test alert", variant="secondary", scale=1, min_width=150,
                                                    elem_id="bt-tr-test-btn")
                            tr_add_btn = gr.Button("Start tracking", variant="primary", scale=2, min_width=180)
                        tr_result = gr.HTML()

        # --- Activity --------------------------------------------------------
        with gr.Tab("Activity", id="activity", elem_id="tab-activity") as activity_tab:
            with gr.Row(elem_classes="bt-log-bar"):
                gr.HTML('<div class="bt-section-title"><h3>Activity log</h3><p>Newest first: every check result, alert and change for your watchers.</p></div>')
                copy_log_btn = gr.Button("Copy log", size="sm", elem_id="bt-copy-log", scale=0, min_width=110)
                clear_logs_btn = gr.Button("Clear log", size="sm", scale=0, min_width=110, visible=False)
            log_box = gr.HTML(logs_skeleton(), elem_id="bt-log")

        # --- How to use ------------------------------------------------------
        with gr.Tab("How to use", id="guide", elem_id="tab-guide"):
            gr.HTML(GUIDE_HTML, elem_classes="bt-root-html")

        # --- Settings --------------------------------------------------------
        with gr.Tab("Settings", id="settings", elem_id="tab-settings"):
            with gr.Row(equal_height=False):
                with gr.Column(scale=3, min_width=320, elem_classes="bt-stack"):
                    with gr.Column(elem_classes="bt-step"):
                        gr.HTML(step_head(icon("activity"), "Engine", "How often BookTick checks District, for every watcher."))
                        engine_note = gr.HTML(engine_note_html({}))
                        with gr.Column(visible=False) as engine_controls:
                            interval_slider = gr.Slider(
                                label="Check every (seconds)", minimum=MIN_INTERVAL, maximum=MAX_INTERVAL, step=5,
                                value=state["interval_sec"],
                                info="Very frequent checks can get the Space blocked by District.",
                            )
                            toggle_engine_btn = gr.Button("Pause all checking", variant="secondary")
                    with gr.Column(elem_classes="bt-step", visible=False) as traffic_panel:
                        gr.HTML(step_head(icon("eye"), "Traffic", "Who's opening BookTick. Only the admin sees this."))
                        traffic_box = gr.HTML(hint("Loading…"))
                    with gr.Column(elem_classes="bt-step"):
                        gr.HTML(step_head(icon("shield"), "Admin", "For whoever runs this Space."))
                        admin_status = gr.HTML(admin_status_html({}))
                        with gr.Row(elem_classes="bt-admin-row", visible=False) as unlock_row:
                            admin_key_input = gr.Textbox(label="Admin key", type="password", max_lines=1, scale=3,
                                                         placeholder="The ADMIN_KEY secret")
                            admin_btn = gr.Button("Unlock", variant="primary", scale=1, min_width=110)
                        lock_btn = gr.Button("Sign out of admin", variant="secondary", visible=False)
                    with gr.Column(elem_classes="bt-step", visible=False) as health_panel:
                        gr.HTML(step_head(icon("bell"), "Your alerts as admin",
                                          "BookTick tells you here when something needs a look: a restart, District "
                                          "refusing requests, checks stopping, ntfy turning alerts away, or people's "
                                          "alerts not reaching them. Only the admin sees this."))
                        admin_ntfy = gr.Textbox(label="ntfy topics", placeholder="e.g. sabs_booktick, sabs_backup",
                                                max_lines=1, info="One or more, separated by commas. Subscribe to each "
                                                                  "in the ntfy app.")
                        with gr.Row():
                            admin_tg_token = gr.Textbox(label="Telegram bot token", type="password",
                                                        placeholder="123456789:AAH…", max_lines=1)
                            admin_tg_chat = gr.Textbox(label="Telegram chat ID", placeholder="123456789", max_lines=1)
                        admin_discord = gr.Textbox(label="Discord webhook", placeholder="https://discord.com/api/webhooks/…",
                                                   max_lines=1)
                        with gr.Row(elem_classes="bt-cta-row"):
                            admin_alerts_test = gr.Button("Send test", variant="secondary", scale=1, min_width=130)
                            admin_alerts_save = gr.Button("Save", variant="primary", scale=1, min_width=130)
                        admin_alerts_out = gr.HTML()
                with gr.Column(scale=2, min_width=280):
                    gr.HTML(about_html(), elem_classes="bt-root-html")

    gr.HTML(footer_html(), elem_classes="bt-root-html")

    # Hidden bridges for the page script (see static/app.js): who you are, the admin key to
    # remember, the date picked in the calendar, the movies picked and the posters to pick
    # from, and the buttons on the watcher cards.
    identity_box = hidden_box("bt-identity")
    admin_store = hidden_box("bt-admin-store")
    target_date_input = hidden_box("bt-date", today_ist())
    movie_value = hidden_box("bt-movie-value", '["Ramayana"]')
    movie_catalog = hidden_box("bt-movie-catalog")
    cinema_value = hidden_box("bt-cinema-value", json.dumps([DEFAULT_URL]))
    cinema_catalog = hidden_box("bt-cinema-catalog")
    cinema_add = hidden_box("bt-cinema-add")  # a pasted link, for the picker to add
    formats_value = hidden_box("bt-formats-value", "[]")  # [] means any format
    rows_value = hidden_box("bt-rows-value")  # rows picked per screen (rows.py), "" for any seats
    action_box = hidden_box("bt-action")
    action_btn = gr.Button("Run action", elem_id="bt-action-btn", elem_classes="bt-hidden")
    edit_box = hidden_box("bt-edit")  # the watcher whose Edit button was tapped…
    edit_btn = gr.Button("Edit watcher", elem_id="bt-edit-btn", elem_classes="bt-hidden")
    edit_info = hidden_box("bt-edit-info")  # …and, once it's in the form, what the page script needs to know

    # --- Events ---------------------------------------------------------------
    pick_inputs = [cinema_value, cin_url_input, movie_value, formats_value, slots_input, target_date_input]
    channels = [ntfy_topic_input, tg_token_input, tg_chat_input, disc_hook_input, ntfy_token_input]
    admin_views = [engine_controls, unlock_row, lock_btn, clear_logs_btn, traffic_panel, tracker_tab, health_panel]
    admin_alert_fields = [admin_ntfy, admin_tg_token, admin_tg_chat, admin_discord]
    fill_admin_alerts = dict(fn=h.admin_alerts_form, inputs=[session], outputs=admin_alert_fields + [admin_alerts_out],
                             show_progress="hidden")
    live = [status_box, watchers_box, log_box, trackers_box]
    tr_channels = [tr_ntfy, tr_tg_token, tr_tg_chat, tr_discord]

    city_input.input(
        h.on_city_change, inputs=[city_input], outputs=[cinema_catalog, movie_catalog, cinema_info, link_accordion],
    )
    cin_url_input.input(
        h.on_link_input, inputs=[cin_url_input, city_input], outputs=[cinema_add, cinema_info, cin_url_input],
        show_progress="hidden", trigger_mode="always_last",
    )
    # New cinemas to pick from, or a pasted one to add: the page script redraws the picker.
    cinema_catalog.change(None, inputs=[cinema_catalog], js=f"(v) => ({JS} && {JS}.cinemas ? {JS}.cinemas.load(v) : [])")
    cinema_add.change(None, inputs=[cinema_add], js=f"(v) => ({JS} && {JS}.cinemas ? {JS}.cinemas.add(v) : [])")
    # New posters to pick from (a new city or cinema): the page script redraws the picker.
    movie_catalog.change(None, inputs=[movie_catalog], js=f"(v) => ({JS} && {JS}.movies ? {JS}.movies.load(v) : [])")
    preview_btn.click(h.preview_shows, inputs=pick_inputs, outputs=[preview_out])
    rows_reread = f"(v) => ({JS} && {JS}.rows ? {JS}.rows.reread(v) : [])"
    rows_btn.click(h.load_rows, inputs=[cinema_value, cin_url_input, formats_value, target_date_input, rows_value],
                   outputs=[rows_out]).then(None, inputs=[rows_value], js=rows_reread)
    # Rows filled in (a watcher being edited, or put back): the page script redraws what's picked.
    rows_value.change(None, inputs=[rows_value], js=rows_reread)
    test_notify_btn.click(
        h.test_user_notification, inputs=[session, user_name_input, cinema_value, cin_url_input] + channels,
        outputs=[add_result_lbl],
    )
    # Editing a watcher fills the form in (FORM_FIELDS, in handlers.FORM_KEYS order with the
    # city's lists after the city), and Save changes or Cancel puts back what it held before.
    form_now = [city_input, cinema_value, cin_url_input, movie_value, formats_value, slots_input, target_date_input,
                max_alerts_slider, seats_min_input, user_name_input] + channels + [rows_value]
    form_fields = [city_input, cinema_catalog, movie_catalog, cinema_info] + form_now[1:]
    edit_mode = [edit_info, edit_banner, add_task_btn, cancel_edit_btn]
    edit_loaded = dict(fn=None, inputs=[edit_info], js=f"(m) => ({JS} && {JS}.edit ? {JS}.edit.loaded(m) : [])")

    # A js= hook gets the inputs then the outputs, and must hand back just the inputs.
    def hold(n):
        return f"(...a) => {{ if ({JS} && {JS}.edit) {JS}.edit.hold(); return a.slice(0, {n}); }}"

    save_inputs = ([session, user_name_input] + pick_inputs[:5] + [target_date_input, max_alerts_slider, seats_min_input]
                   + channels + [rows_value, city_input])
    add_task_btn.click(
        h.save_watcher, inputs=save_inputs,
        outputs=[add_result_lbl, watchers_box, status_box, session] + edit_mode + form_fields, js=hold(len(save_inputs)),
    ).then(**edit_loaded)
    edit_inputs = [edit_box, session] + form_now
    edit_btn.click(
        h.start_edit, inputs=edit_inputs,
        outputs=[session] + edit_mode + [add_result_lbl] + form_fields,
        js=f"(...a) => [{JS} && {JS}.edit ? {JS}.edit.take() : '', ...a.slice(1, {len(edit_inputs)})]",
        show_progress="hidden",
    ).then(**edit_loaded)
    cancel_edit_btn.click(
        h.cancel_edit, inputs=[session, city_input], outputs=[session] + edit_mode + [add_result_lbl] + form_fields,
        js=hold(2),
    ).then(**edit_loaded)

    tr_city.input(h.tracker_city_change, inputs=[tr_city], outputs=[tr_cinema, tr_movie])
    tr_cinema.input(h.tracker_cinema_change, inputs=[tr_city, tr_cinema], outputs=[tr_movie], show_progress="hidden")
    tr_test_btn.click(h.test_tracker_channels, inputs=[session, tr_name, tr_cinema] + tr_channels, outputs=[tr_result])
    tr_add_btn.click(h.add_tracker, inputs=[session, tr_name, tr_cinema, tr_day, tr_format, tr_movie] + tr_channels,
                     outputs=[tr_result, trackers_box])
    tracker_tab.select(h.refresh_trackers, inputs=[session], outputs=[session, trackers_box], show_progress="hidden")

    action_btn.click(
        h.run_watcher_action, inputs=[action_box, session],
        outputs=[session, status_box, watchers_box, engine_note, toggle_engine_btn, trackers_box],
        js=f"(v, s) => [{JS} ? {JS}.take() : '', s]",
        show_progress="hidden", trigger_mode="multiple",
    )
    watchers_tab.select(h.refresh_watchers, inputs=[session], outputs=[session, watchers_box], show_progress="hidden")
    activity_tab.select(h.refresh_logs, inputs=[session], outputs=[session, log_box], show_progress="hidden")
    copy_log_btn.click(None, js=f"() => ({JS} ? {JS}.copyLog() : [])")
    clear_logs_btn.click(h.clear_logs, inputs=[session], outputs=[log_box], show_progress="hidden")

    toggle_engine_btn.click(
        h.toggle_engine, inputs=[session],
        outputs=[session, engine_note, toggle_engine_btn, status_box, watchers_box],
    )
    interval_slider.release(h.change_interval, inputs=[interval_slider, session],
                            outputs=[engine_note, interval_slider, status_box])
    for trigger in (admin_btn.click, admin_key_input.submit):
        trigger(h.admin_login, inputs=[admin_key_input, session],
                outputs=[session, admin_store, admin_key_input, admin_status, engine_note] + admin_views + live
                ).then(**fill_admin_alerts)
    lock_btn.click(h.admin_logout, inputs=[session],
                   outputs=[session, admin_store, admin_status, engine_note] + admin_views + live
                   ).then(**fill_admin_alerts)
    admin_alerts_save.click(h.save_admin_alerts, inputs=[session] + admin_alert_fields,
                            outputs=[admin_alerts_out] + admin_alert_fields)
    admin_alerts_test.click(h.test_admin_alerts, inputs=[session] + admin_alert_fields, outputs=[admin_alerts_out])
    admin_store.change(None, inputs=[admin_store], js=f"(k) => ({JS} ? {JS}.storeAdmin(k) : [])")

    # Python sets the date too (on page load), so keep the calendar's button text in step.
    target_date_input.change(None, inputs=[target_date_input],
                             js=f"(v) => ({JS} && {JS}.date ? {JS}.date.sync(v) : [])")

    timer = gr.Timer(3)
    timer.tick(h.poll_status, inputs=[session], outputs=[session] + live + [traffic_box, engine_note],
               show_progress="hidden")
    demo.load(
        h.on_page_load, inputs=[identity_box],
        outputs=[session, admin_store, target_date_input, interval_slider, engine_note, toggle_engine_btn,
                 admin_status] + admin_views + live + [user_name_input, tr_name, ntfy_topic_input, tr_ntfy],
        js=f"() => ({JS} ? {JS}.identity() : '')",
        show_progress="hidden",
    ).then(**fill_admin_alerts)
    # Separate so a slow District page never holds up the rest of the page.
    demo.load(
        h.load_directory, inputs=[city_input],
        outputs=[city_input, cinema_catalog, movie_catalog, cinema_info],
        show_progress="hidden",
    ).then(None, js=f"() => ({JS} ? {JS}.booted() : [])")  # runs even if loading failed
    # The tracker's form: its own city and cinema lists, and the coming week (fresh every load).
    demo.load(h.load_tracker_form, inputs=[tr_city, tr_cinema], outputs=[tr_city, tr_cinema, tr_day, tr_movie],
              show_progress="hidden")

# --- Launch -------------------------------------------------------------------
start_storage()
start_engine()
start_traffic()
# launch() must start the app: ZeroGPU Spaces only accept apps started that way.
demo.queue(default_concurrency_limit=8).launch(server_name="0.0.0.0", server_port=7860, favicon_path=favicon_file(),
                                               prevent_thread_lock=True,
                                               show_api=False)  # no "Use via API" link in the footer
register_actions(demo.app)  # the addresses the buttons in alerts call (see booktick/actions.py)
register_feedback(demo.app)  # "has BookTick been helpful?" answers (see booktick/feedback.py)
register_seatmap(demo.app)  # seat map images (see booktick/seatmap.py)
register_reports(demo.app)  # seat tracker reports (see booktick/tracker.py)
register_share(demo)  # link previews on WhatsApp, Twitter/X and the like (see booktick/share.py)
register_api(demo.app)  # the JSON API the website (frontend/, on Vercel) calls, under /v1 (see booktick/api.py)
demo.block_thread()
