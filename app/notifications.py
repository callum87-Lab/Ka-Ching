import json
import logging
import urllib.parse
import urllib.request
from datetime import date, timedelta

from . import db

logger = logging.getLogger("kaching")

SETTINGS_KEYS = [
    "notify_provider",      # "none" | "ntfy" | "gotify" | "telegram" | "webhook"
    "notify_hour",          # "0".."23"
    "ntfy_url",
    "ntfy_topic",
    "gotify_url",
    "gotify_token",
    "telegram_bot_token",
    "telegram_chat_id",
    "webhook_url",
    "webhook_json_template",
    "monthly_budget",       # "" or a number, e.g. "80.00"
    "notify_on_quiet_days", # "yes" | "no" - send a "nothing due" digest on quiet days, or stay silent
    "weekly_digest_enabled", # "yes" | "no" - optional Monday-style weekly overview, alongside the daily one
    "weekly_digest_day",    # "0".."6" (Monday=0 .. Sunday=6)
    "budget_cycle",         # "monthly" | "weekly" | "28day"
    "budget_rollover",      # "yes" | "no"
    "budget_alert_enabled", # "yes" | "no" - notify once when this month's spend crosses 80% of budget
    "currency_symbol",      # "gbp" | "usd" | "eur"
    "default_landing_page", # "dashboard" | "calendar" | "search" | "add"
    "auto_backup",          # "yes" | "no"
]

DEFAULTS = {
    "notify_provider": "none",
    "notify_hour": "8",
    "ntfy_url": "https://ntfy.sh",
    "webhook_json_template": '{"title": "{title}", "message": "{message}"}',
    "notify_on_quiet_days": "no",
    "weekly_digest_enabled": "no",
    "weekly_digest_day": "0",
    "budget_cycle": "monthly",
    "budget_rollover": "no",
    "budget_alert_enabled": "no",
    "currency_symbol": "gbp",
    "default_landing_page": "dashboard",
    "auto_backup": "no",
}


def get_setting(cur, key, default=None):
    # Settings are read many times per page; within one request each is
    # read from the database once (db.request_cache), and writes update it.
    cache = db.request_cache()
    if cache is not None and ("setting", key) in cache:
        value = cache[("setting", key)]
    else:
        cur.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cur.fetchone()
        value = None if row is None else row["value"]
        if cache is not None:
            cache[("setting", key)] = value
    if value is None:
        return DEFAULTS.get(key, default)
    return value


def get_all_settings(cur):
    return {key: get_setting(cur, key, "") for key in SETTINGS_KEYS}


def set_setting(cur, key, value):
    cur.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    cache = db.request_cache()
    if cache is not None:
        cache[("setting", key)] = value
        # anything worked out from settings this request is now stale
        for k in [k for k in cache if k and k[0] != "setting"]:
            del cache[k]


def save_settings(form_values: dict):
    conn = db.get_db()
    cur = conn.cursor()
    for key in SETTINGS_KEYS:
        if key in form_values:
            set_setting(cur, key, form_values[key])
    conn.commit()
    conn.close()


# --- Provider sends -----------------------------------------------------------
#
# Each raises on failure (caught by the caller) rather than swallowing errors,
# so a failed test notification can actually tell the person what went wrong
# instead of silently doing nothing.

def _post(url: str, data: bytes, headers: dict):
    """POST to a notification service. Only http(s) addresses are allowed,
    so a mistyped or odd setting (file:, ftp:...) can never be opened."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("The address must start with http:// or https://")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("User-Agent", "Ka-Ching!")
    for k, v in headers.items():
        req.add_header(k, v)
    urllib.request.urlopen(req, timeout=10)  # nosec B310 - scheme checked above


def send_ntfy(url: str, topic: str, title: str, message: str):
    if not url or not topic:
        raise ValueError("ntfy needs both a server URL and a topic")
    full_url = f"{url.rstrip('/')}/{urllib.parse.quote(topic.strip(), safe='')}"
    _post(full_url, message.encode("utf-8"), {"Title": title, "Tags": "books"})


def send_gotify(url: str, token: str, title: str, message: str):
    if not url or not token:
        raise ValueError("Gotify needs both a server URL and an app token")
    # The token goes in a header rather than the address, so it never ends
    # up in a proxy's or server's access log.
    payload = json.dumps({"title": title, "message": message, "priority": 5}).encode("utf-8")
    _post(f"{url.rstrip('/')}/message", payload, {"Content-Type": "application/json", "X-Gotify-Key": token})


def send_telegram(bot_token: str, chat_id: str, title: str, message: str):
    if not bot_token or not chat_id:
        raise ValueError("Telegram needs both a bot token and a chat ID")
    full_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    text = f"{title}\n{message}" if message else title
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    _post(full_url, payload, {"Content-Type": "application/json"})


def send_webhook(url: str, template: str, title: str, message: str):
    """Posts a JSON payload built from the person's own template - lets
    Ka-Ching! reach any service without needing native code for each one
    (Discord, Slack, Home Assistant, a custom script, whatever). Title and
    message get JSON-escaped before being substituted in, so a comic name
    with a quote or an ampersand in it can't break the payload."""
    if not url:
        raise ValueError("No webhook URL configured")
    title_escaped = json.dumps(title)[1:-1]
    message_escaped = json.dumps(message)[1:-1]
    body = (template or '{"title": "{title}", "message": "{message}"}').replace(
        "{title}", title_escaped
    ).replace("{message}", message_escaped)
    json.loads(body)  # fail loudly here if the template produces invalid JSON,
    # rather than silently posting something broken to someone's endpoint
    _post(url, body.encode("utf-8"), {"Content-Type": "application/json"})


def send_via_configured_provider(cur, title: str, message: str):
    """Returns (ok: bool, error: str | None)."""
    provider = get_setting(cur, "notify_provider", "none")
    ok, error = True, None
    try:
        if provider == "ntfy":
            send_ntfy(get_setting(cur, "ntfy_url"), get_setting(cur, "ntfy_topic"), title, message)
        elif provider == "gotify":
            send_gotify(get_setting(cur, "gotify_url"), get_setting(cur, "gotify_token"), title, message)
        elif provider == "telegram":
            send_telegram(get_setting(cur, "telegram_bot_token"), get_setting(cur, "telegram_chat_id"), title, message)
        elif provider == "webhook":
            send_webhook(get_setting(cur, "webhook_url"), get_setting(cur, "webhook_json_template"), title, message)
        else:
            ok, error = False, "No notification provider is set up yet."
    except Exception as exc:
        logger.warning("NOTIFICATION SEND FAILED: provider=%s error=%s", provider, exc)
        ok, error = False, str(exc)

    cur.execute(
        "INSERT INTO notification_log (sent_at, title, message, provider, success, error) VALUES (?, ?, ?, ?, ?, ?)",
        (db.utc_now(), title, message, provider, int(ok), error),
    )
    cur.connection.commit()
    return ok, error


# --- The actual daily check ----------------------------------------------------

def check_and_notify_tomorrow(force: bool = False):
    """Looks at what's releasing tomorrow and sends one digest notification,
    grouped by shop. Stays silent on quiet days unless force=True (used by
    the manual "test" button, so clicking it always gives visible feedback)."""
    conn = db.get_db()
    cur = conn.cursor()

    provider = get_setting(cur, "notify_provider", "none")
    if provider == "none" and not force:
        conn.close()
        return None

    tomorrow = date.today() + timedelta(days=1)
    cur.execute(
        """
        SELECT * FROM items
        WHERE status != 'cancelled' AND release_date = ?
        ORDER BY source, name
        """,
        (tomorrow.isoformat(),),
    )
    items = [dict(r) for r in cur.fetchall()]

    if not items:
        notify_on_quiet = get_setting(cur, "notify_on_quiet_days", "no") == "yes"
        if force or notify_on_quiet:
            ok, err = send_via_configured_provider(cur, "Ka-Ching!", "Nothing releasing tomorrow.")
            conn.close()
            return (ok, err)
        conn.close()
        return None

    by_source = {}
    for it in items:
        by_source.setdefault(it["source"], []).append(it)

    currency_symbol = {"gbp": "\u00a3", "usd": "$", "eur": "\u20ac"}.get(
        get_setting(cur, "currency_symbol", "gbp"), "\u00a3"
    )
    total = sum(i["price"] for i in items)
    lines = []
    for src, its in sorted(by_source.items()):
        sub = sum(i["price"] for i in its)
        lines.append(f"{src}: {len(its)} item(s), {currency_symbol}{sub:,.2f}")
    message = "\n".join(lines)
    title = f"Tomorrow: {len(items)} item{'s' if len(items) != 1 else ''}, {currency_symbol}{total:,.2f}"

    result = send_via_configured_provider(cur, title, message)
    conn.close()
    logger.info("DAILY DIGEST: tomorrow=%s items=%d result=%s", tomorrow.isoformat(), len(items), result)
    return result


def check_and_notify_week(force: bool = False):
    """Looks at what's releasing over the next 7 days and sends one weekly
    digest, grouped by shop - an optional companion to the daily one, for
    a Monday-morning-style overview rather than a day-by-day ping."""
    conn = db.get_db()
    cur = conn.cursor()

    provider = get_setting(cur, "notify_provider", "none")
    if provider == "none" and not force:
        conn.close()
        return None

    enabled = get_setting(cur, "weekly_digest_enabled", "no") == "yes"
    if not enabled and not force:
        conn.close()
        return None

    today = date.today()
    week_end = today + timedelta(days=6)
    cur.execute(
        """
        SELECT * FROM items
        WHERE status != 'cancelled' AND release_date >= ? AND release_date <= ?
        ORDER BY source, name
        """,
        (today.isoformat(), week_end.isoformat()),
    )
    items = [dict(r) for r in cur.fetchall()]

    if not items:
        ok, err = send_via_configured_provider(cur, "Ka-Ching!", "Nothing releasing this week.")
        conn.close()
        return (ok, err)

    by_source = {}
    for it in items:
        by_source.setdefault(it["source"], []).append(it)

    currency_symbol = {"gbp": "\u00a3", "usd": "$", "eur": "\u20ac"}.get(
        get_setting(cur, "currency_symbol", "gbp"), "\u00a3"
    )
    total = sum(i["price"] for i in items)
    lines = []
    for src, its in sorted(by_source.items()):
        sub = sum(i["price"] for i in its)
        lines.append(f"{src}: {len(its)} item(s), {currency_symbol}{sub:,.2f}")
    message = "\n".join(lines)
    title = f"This week: {len(items)} item{'s' if len(items) != 1 else ''}, {currency_symbol}{total:,.2f}"

    result = send_via_configured_provider(cur, title, message)
    conn.close()
    logger.info("WEEKLY DIGEST: week=%s to %s items=%d result=%s", today.isoformat(), week_end.isoformat(), len(items), result)
    return result
