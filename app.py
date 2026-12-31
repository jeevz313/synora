import logging
import os
import re
import secrets
import sqlite3
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception

from flask import (
    Flask,
    abort,
    flash,
    g,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
IS_VERCEL = os.environ.get("VERCEL", "").lower() in ("1", "true")
IS_PROD = (
    os.environ.get("LIFESYNC_ENV", "").lower() == "production"
    or os.environ.get("FLASK_ENV", "").lower() == "production"
)


def _resolve_db_path():
    raw = os.environ.get("LIFESYNC_DB", "").strip()
    temp_dir = Path(tempfile.gettempdir())
    if IS_VERCEL and (not raw or not raw.startswith("/tmp")):
        fallback = temp_dir / "lifesync.db"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback
    candidate = Path(raw) if raw else (BASE_DIR / "lifesync.db")
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate
    except OSError:
        fallback = temp_dir / "lifesync.db"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback


DB_PATH = _resolve_db_path()

# Configure India Standard Time (Asia/Kolkata) with safe fixed-offset fallback
# when system tzdata is unavailable (e.g., fresh Windows Python installs).
_TZ_NAME = os.environ.get("LIFESYNC_TZ", "Asia/Kolkata")
if ZoneInfo is not None:
    try:
        APP_TZ = ZoneInfo(_TZ_NAME)
    except ZoneInfoNotFoundError:
        APP_TZ = timezone(timedelta(hours=5, minutes=30), name="IST")
else:  # pragma: no cover
    APP_TZ = timezone(timedelta(hours=5, minutes=30), name="IST")


def now_local():
    """Return current naive datetime in APP_TZ (IST by default) for SQLite ISO storage."""
    return datetime.now(APP_TZ).replace(tzinfo=None)


def today_local():
    """Return current date in APP_TZ (IST by default)."""
    return datetime.now(APP_TZ).date()


def _load_secret_key():
    env_key = os.environ.get("SECRET_KEY", "").strip()
    weak_defaults = {"dev-change-this-secret-key", "changeme", "secret", "dev"}
    if env_key:
        if IS_PROD and (len(env_key) < 32 or env_key.lower() in weak_defaults):
            raise RuntimeError(
                "SECRET_KEY is too weak for production. Set a random 32+ character SECRET_KEY env var."
            )
        return env_key
    if IS_PROD:
        raise RuntimeError(
            "SECRET_KEY environment variable must be set when running in production."
        )
    key_file = BASE_DIR / ".secret_key"
    try:
        if key_file.exists():
            stored = key_file.read_text(encoding="utf-8").strip()
            if len(stored) >= 32:
                return stored
        generated = secrets.token_hex(32)
        key_file.write_text(generated, encoding="utf-8")
        return generated
    except OSError:
        return secrets.token_hex(32)


app = Flask(__name__)
app.secret_key = _load_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "1" if IS_PROD else "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    MAX_CONTENT_LENGTH=1 * 1024 * 1024,  # 1 MB max request body
)

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("lifesync")

if IS_PROD and os.environ.get("FLASK_DEBUG") == "1":
    raise RuntimeError("FLASK_DEBUG=1 is forbidden in production.")

ALLOWED_OWNED_TABLES = frozenset({"deadlines", "activities", "goals", "reminders"})
ALLOWED_DEADLINE_CATEGORIES = ("Assignment", "Exam", "Project", "Other")
ALLOWED_PRIORITIES = ("High", "Medium", "Low")
ALLOWED_STATUSES = ("Pending", "In Progress", "Completed")
ALLOWED_ACTIVITY_CATEGORIES = ("Academic", "Personal", "Health", "Other")
ALLOWED_GOAL_TYPES = ("Academic", "Personal")
ALLOWED_LEAD_MINUTES = (30, 60, 120, 1440)
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
PASSWORD_HAS_DIGIT = re.compile(r"\d")
DUMMY_PASSWORD_HASH = generate_password_hash("LifeSync-Dummy-Timing-Guard-1")

# Rate-limiting defaults (per 15-minute window, backed by SQLite so multi-worker safe)
RATE_WINDOW_SECONDS = 15 * 60
LOGIN_IP_LIMIT = int(os.environ.get("LOGIN_IP_LIMIT", "15"))
LOGIN_EMAIL_LIMIT = int(os.environ.get("LOGIN_EMAIL_LIMIT", "5"))
REGISTER_IP_LIMIT = int(os.environ.get("REGISTER_IP_LIMIT", "10"))

STORE_CATALOG = {
    "Snacks": [
        ("Cookie break", 5, "A virtual cookie and a tiny pause."),
        ("Bubble tea treat", 10, "A cheerful drink for your study break."),
        ("Fruit bowl", 8, "A fresh little pick-me-up."),
        ("Choco brownie", 12, "Rich, cozy and completely virtual."),
        ("Fancy latte", 18, "A warm cup for a focused hour."),
        ("Snack box", 25, "A mix of study-time favorites."),
    ],
    "Books": [
        ("Pocket poetry", 8, "A few lovely lines for later."),
        ("Creative journal", 12, "A fresh page for your thoughts."),
        ("Mystery novella", 15, "A cozy story for your next break."),
        ("Study skills guide", 20, "Gentle ideas for focused learning."),
        ("Fantasy adventure", 25, "A new world to get lost in."),
        ("Bookshop bundle", 30, "A virtual stack of delightful reads."),
    ],
    "Toys": [
        ("Tiny plant buddy", 5, "A low-maintenance virtual friend."),
        ("Desk duck", 8, "Your tiny desk cheerleader."),
        ("Cloud plush", 12, "Soft vibes for a busy week."),
        ("Pixel pet", 18, "A little digital companion."),
        ("Pocket puzzle", 22, "A brain break in miniature."),
        ("Star plushie", 30, "A soft star who believes in you."),
    ],
}

COMPLIMENTS = [
    "Congratulations, {name}! You just made this place brighter.",
    "Look at you, getting your life together so beautifully. We’re impressed!",
    "Future you is already blushing with pride. Welcome, {name}!",
    "Smart, ambitious and here early? You’re a delight.",
    "Your next chapter looks extra lovely already, {name}.",
    "Big plans, kind heart, excellent taste in tools. Welcome!",
    "You have that ‘I can do this’ glow, {name}. Keep it close.",
    "A little organization looks wonderful on you.",
    "Here’s to bright ideas and even brighter you, {name}!",
    "You showed up for yourself today. That’s genuinely lovely.",
    "Your potential called. It says it’s excited to meet you.",
    "Welcome, {name}! The future is lucky to have you.",
]

app.jinja_env.filters["tomorrow"] = lambda value, offset=1: (
    date.fromisoformat(value) + timedelta(days=int(offset))
).isoformat()
app.jinja_env.globals["today_iso"] = lambda: today_local().isoformat()
app.jinja_env.globals["now_time"] = lambda: now_local().strftime("%H:%M")
app.jinja_env.globals["now_iso"] = lambda: now_local().isoformat(timespec="minutes")
app.jinja_env.globals["greeting"] = lambda: (
    "morning" if now_local().hour < 12 else "afternoon" if now_local().hour < 17 else "evening"
)

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
 course TEXT NOT NULL DEFAULT '', semester TEXT NOT NULL DEFAULT '', reminder_lead_minutes INTEGER NOT NULL DEFAULT 120,
 notifications INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, welcomed_at TEXT
);
CREATE TABLE IF NOT EXISTS deadlines (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 title TEXT NOT NULL, description TEXT DEFAULT '', course_code TEXT DEFAULT '', category TEXT NOT NULL,
 priority TEXT NOT NULL, due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Pending', completed_at TEXT
);
CREATE TABLE IF NOT EXISTS activities (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 title TEXT NOT NULL, description TEXT DEFAULT '', date TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL,
 category TEXT NOT NULL, is_done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS goals (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 title TEXT NOT NULL, type TEXT NOT NULL, target_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Active', completed_at TEXT
);
CREATE TABLE IF NOT EXISTS milestones (
 id INTEGER PRIMARY KEY, goal_id INTEGER NOT NULL REFERENCES goals(id) ON DELETE CASCADE, title TEXT NOT NULL, is_done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reminders (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 deadline_id INTEGER REFERENCES deadlines(id) ON DELETE CASCADE, title TEXT NOT NULL, remind_at TEXT NOT NULL,
 is_read INTEGER NOT NULL DEFAULT 0, triggered_at TEXT
);
CREATE TABLE IF NOT EXISTS coin_transactions (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 amount INTEGER NOT NULL, reason TEXT NOT NULL, earned_date TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS store_items (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, price_coins INTEGER NOT NULL, image TEXT DEFAULT '', description TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS purchases (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 item_id INTEGER NOT NULL REFERENCES store_items(id), price_paid INTEGER NOT NULL, purchased_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_attempts (
 id INTEGER PRIMARY KEY, key TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_deadlines_user_due ON deadlines(user_id,due_at);
CREATE INDEX IF NOT EXISTS idx_activities_user_date ON activities(user_id,date);
CREATE INDEX IF NOT EXISTS idx_reminders_user_date ON reminders(user_id,remind_at);
CREATE INDEX IF NOT EXISTS idx_milestones_goal ON milestones(goal_id);
CREATE INDEX IF NOT EXISTS idx_coin_tx_user_created ON coin_transactions(user_id,created_at);
CREATE INDEX IF NOT EXISTS idx_purchases_user_time ON purchases(user_id,purchased_at);
CREATE INDEX IF NOT EXISTS idx_auth_attempts_key_time ON auth_attempts(key,created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_store_items_unique ON store_items(name,category);
CREATE UNIQUE INDEX IF NOT EXISTS idx_daily_coin_award ON coin_transactions(user_id,earned_date)
 WHERE amount=1 AND reason='Daily planner streak';
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=10.0)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
        g.db.execute("PRAGMA busy_timeout=5000")
    return g.db


@app.teardown_appcontext
def close_db(_error):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    try:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(SCHEMA)
        if conn.execute("SELECT 1 FROM store_items LIMIT 1").fetchone() is None:
            for category, items in STORE_CATALOG.items():
                conn.executemany(
                    "INSERT OR IGNORE INTO store_items(name,category,price_coins,description) VALUES(?,?,?,?)",
                    [(name, category, price, description) for name, price, description in items],
                )
        conn.commit()
    finally:
        conn.close()


if IS_VERCEL:
    logger.warning(
        "Running on Vercel with SQLite at %s (EPHEMERAL storage — data resets on cold starts/redeploys). "
        "For persistent data, host on Render/Railway with a persistent disk or switch to PostgreSQL.",
        DB_PATH,
    )


def _client_ip():
    # Use X-Forwarded-For only when behind a trusted reverse proxy configured via env.
    if os.environ.get("TRUST_PROXY", "0") == "1":
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return (request.remote_addr or "unknown")[:64]


def _rate_limited(keys_and_limits):
    now_ts = datetime.now(timezone.utc).timestamp()
    cutoff = now_ts - RATE_WINDOW_SECONDS
    conn = db()
    conn.execute("DELETE FROM auth_attempts WHERE created_at < ?", (now_ts - 3600,))
    for key, limit in keys_and_limits:
        count = conn.execute(
            "SELECT COUNT(*) FROM auth_attempts WHERE key=? AND created_at >= ?",
            (key, cutoff),
        ).fetchone()[0]
        if count >= limit:
            conn.commit()
            return True
    return False


def _record_auth_attempt(*keys):
    now_ts = datetime.now(timezone.utc).timestamp()
    conn = db()
    conn.executemany("INSERT INTO auth_attempts(key,created_at) VALUES(?,?)", [(k, now_ts) for k in keys])
    conn.commit()


def _clear_auth_attempts(*keys):
    conn = db()
    for k in keys:
        conn.execute("DELETE FROM auth_attempts WHERE key=?", (k,))
    conn.commit()


@app.before_request
def csrf_guard():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    if request.method == "POST":
        token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not token or not secrets.compare_digest(token, session.get("csrf", "")):
            abort(400, "Invalid or missing CSRF token")


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if app.config.get("SESSION_COOKIE_SECURE"):
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    # Prevent browser back-button from revealing private pages after logout.
    if session.get("user_id") and response.mimetype == "text/html":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


@app.context_processor
def common_context():
    user = None
    unread = 0
    balance = 0
    semester = 0
    if session.get("user_id"):
        user = db().execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()
        if user:
            unread = db().execute(
                "SELECT COUNT(*) FROM reminders WHERE user_id=? AND is_read=0",
                (user["id"],),
            ).fetchone()[0]
            balance = db().execute(
                "SELECT COALESCE(SUM(amount),0) FROM coin_transactions WHERE user_id=?",
                (user["id"],),
            ).fetchone()[0]
            stats = get_deadline_stats(user["id"])
            semester = (
                round((stats["completed"] + stats["upcoming"] + stats["safe"]) / stats["total"] * 100)
                if stats["total"]
                else 0
            )
    return {
        "current_user": user,
        "unread_count": unread,
        "coin_balance": balance,
        "semester_progress": semester,
        "today_label": today_local().strftime("%a, %b %d"),
        "csrf_token": session["csrf"],
    }


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required"}), 401
            return redirect(url_for("login"))
        return fn(*args, **kwargs)

    return wrapped


def current_id():
    return int(session["user_id"])


def form_id(name="id"):
    value = request.form.get(name, "")
    if not value.isdecimal() or len(value) > 18:
        abort(400)
    return int(value)


def parse_dt(value):
    if not value:
        raise ValueError("A date and time are required.")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is not None:
        raise ValueError("Use a local date and time.")
    return parsed


def deadline_urgency(row, now=None):
    if row["status"] == "Completed":
        return "completed"
    due = datetime.fromisoformat(row["due_at"])
    delta = due - (now or now_local())
    if delta.total_seconds() < 0:
        return "overdue"
    if delta <= timedelta(hours=24):
        return "critical"
    if delta <= timedelta(days=7):
        return "upcoming"
    return "safe"


app.jinja_env.globals["urgency"] = deadline_urgency
app.jinja_env.globals["deadline_urgency"] = deadline_urgency


def get_deadline_stats(uid):
    cache_key = f"_deadline_stats_{uid}"
    if hasattr(g, cache_key):
        return getattr(g, cache_key)
    rows = db().execute(
        "SELECT status, due_at FROM deadlines WHERE user_id=?",
        (uid,),
    ).fetchall()
    now = now_local()
    counts = {key: 0 for key in ("completed", "overdue", "critical", "upcoming", "safe")}
    for row in rows:
        counts[deadline_urgency(row, now)] += 1
    counts["total"] = len(rows)
    counts["pending"] = counts["critical"] + counts["upcoming"] + counts["safe"]
    setattr(g, cache_key, counts)
    return counts


def daily_progress(uid, day=None):
    day = day or today_local()
    day_str = day.isoformat()
    act_row = db().execute(
        "SELECT COUNT(*) AS total, COALESCE(SUM(is_done),0) AS done "
        "FROM activities WHERE user_id=? AND date=?",
        (uid, day_str),
    ).fetchone()
    dl_row = db().execute(
        "SELECT COUNT(*) AS total, "
        "COALESCE(SUM(CASE WHEN status='Completed' THEN 1 ELSE 0 END),0) AS done "
        "FROM deadlines WHERE user_id=? AND date(due_at)<=?",
        (uid, day_str),
    ).fetchone()
    total = act_row["total"] + dl_row["total"]
    completed = act_row["done"] + dl_row["done"]
    return {
        "total": total,
        "completed": completed,
        "percent": round(completed / total * 100) if total else 0,
    }


def planner_streak(uid, day=None):
    day = day or today_local()
    start_day = (day - timedelta(days=6)).isoformat()
    end_day = day.isoformat()
    rows = db().execute(
        "SELECT date, COUNT(*) AS total, COALESCE(SUM(is_done),0) AS completed "
        "FROM activities WHERE user_id=? AND date BETWEEN ? AND ? GROUP BY date",
        (uid, start_day, end_day),
    ).fetchall()
    by_day = {r["date"]: (r["total"], r["completed"]) for r in rows}
    for offset in range(7):
        day_str = (day - timedelta(days=offset)).isoformat()
        total, completed = by_day.get(day_str, (0, 0))
        if total < 3 or total != completed:
            return False
    return True


def dashboard_badges(uid, progress):
    completed_goals = db().execute(
        "SELECT COUNT(*) FROM goals WHERE user_id=? AND status='Completed'",
        (uid,),
    ).fetchone()[0]
    completed_deadlines = db().execute(
        "SELECT COUNT(*) FROM deadlines WHERE user_id=? AND status='Completed'",
        (uid,),
    ).fetchone()[0]
    return [
        {
            "name": "100% Day",
            "detail": "Every item due today is complete.",
            "earned": progress["total"] > 0 and progress["percent"] == 100,
        },
        {
            "name": "7-Day Planner Streak",
            "detail": "Three or more completed activities, seven days in a row.",
            "earned": planner_streak(uid),
        },
        {
            "name": "Goal Getter",
            "detail": "Finish a goal you set for yourself.",
            "earned": completed_goals > 0,
        },
        {
            "name": "Deadline Hero",
            "detail": "Complete ten deadlines.",
            "earned": completed_deadlines >= 10,
        },
    ]


def owned(table, record_id, uid=None):
    uid = uid or current_id()
    if table == "milestones":
        row = db().execute(
            "SELECT m.*,g.user_id FROM milestones m JOIN goals g ON g.id=m.goal_id "
            "WHERE m.id=? AND g.user_id=?",
            (record_id, uid),
        ).fetchone()
    else:
        if table not in ALLOWED_OWNED_TABLES:
            raise ValueError(f"Disallowed table: {table}")
        row = db().execute(
            f"SELECT * FROM {table} WHERE id=? AND user_id=?",
            (record_id, uid),
        ).fetchone()
    if row is None:
        abort(404)
    return row


def redirect_back(default="dashboard"):
    dest = request.form.get("next", "")
    if (
        dest
        and dest.startswith("/")
        and not dest.startswith("//")
        and "\\" not in dest
        and "\r" not in dest
        and "\n" not in dest
    ):
        return redirect(dest)
    return redirect(url_for(default))


@app.route("/health")
def health():
    try:
        db().execute("SELECT 1").fetchone()
        return jsonify({"status": "ok"}), 200
    except Exception:
        logger.exception("Health check failed")
        return jsonify({"status": "error"}), 500


@app.route("/")
def index():
    return redirect(url_for("dashboard" if session.get("user_id") else "login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        ip_key = f"reg_ip:{_client_ip()}"
        if _rate_limited([(ip_key, REGISTER_IP_LIMIT)]):
            resp = app.make_response(
                render_template(
                    "auth.html",
                    mode="register",
                    errors={"email": "Too many sign-up attempts. Please wait a few minutes."},
                    values=request.form,
                )
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = str(RATE_WINDOW_SECONDS)
            return resp
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        errors = {}
        if len(name) < 2 or len(name) > 100:
            errors["name"] = "Enter a full name between 2 and 100 characters."
        if len(email) > 254 or not EMAIL_RE.fullmatch(email):
            errors["email"] = "Enter a valid college email address."
        if len(password) < 8 or len(password) > 128 or not PASSWORD_HAS_DIGIT.search(password):
            errors["password"] = "Use 8 to 128 characters with at least one number."
        if password != confirm:
            errors["confirm"] = "Passwords do not match. Check and try again."
        if not errors.get("email") and db().execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            errors["email"] = "An account with this email already exists."
        if errors:
            _record_auth_attempt(ip_key)
            return render_template("auth.html", mode="register", errors=errors, values=request.form)
        try:
            cur = db().execute(
                "INSERT INTO users(name,email,password_hash,created_at) VALUES(?,?,?,?)",
                (name, email, generate_password_hash(password), now_local().isoformat(timespec="seconds")),
            )
            db().commit()
        except sqlite3.IntegrityError:
            errors["email"] = "An account with this email already exists."
            return render_template("auth.html", mode="register", errors=errors, values=request.form)
        session.clear()
        session.permanent = True
        session["user_id"] = cur.lastrowid
        session["csrf"] = secrets.token_urlsafe(32)
        return redirect(url_for("celebration"))
    return render_template("auth.html", mode="register", errors={}, values={})


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))
    error = False
    rate_error = False
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")[:128]
        ip_key = f"login_ip:{_client_ip()}"
        email_key = f"login_email:{email}"
        if _rate_limited([(ip_key, LOGIN_IP_LIMIT), (email_key, LOGIN_EMAIL_LIMIT)]):
            rate_error = True
            resp = app.make_response(
                render_template(
                    "auth.html",
                    mode="login",
                    error=False,
                    rate_error=rate_error,
                    errors={},
                    values=request.form,
                )
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = str(RATE_WINDOW_SECONDS)
            return resp
        user = db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        pw_hash = user["password_hash"] if user else DUMMY_PASSWORD_HASH
        if user and check_password_hash(pw_hash, password):
            _clear_auth_attempts(email_key)
            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["csrf"] = secrets.token_urlsafe(32)
            return redirect(url_for("dashboard"))
        if not user:
            check_password_hash(DUMMY_PASSWORD_HASH, password)
        _record_auth_attempt(ip_key, email_key)
        error = True
    return render_template("auth.html", mode="login", error=error, rate_error=rate_error, errors={}, values=request.form)


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/welcome")
@login_required
def celebration():
    user = db().execute("SELECT * FROM users WHERE id=?", (current_id(),)).fetchone()
    if not user:
        session.clear()
        return redirect(url_for("login"))
    if user["welcomed_at"]:
        return redirect(url_for("dashboard"))
    first_name = user["name"].split()[0]
    return render_template(
        "welcome.html",
        first_name=first_name,
        compliment=COMPLIMENTS[secrets.randbelow(len(COMPLIMENTS))].format(name=first_name),
    )


@app.route("/welcome/start", methods=["POST"])
@login_required
def welcome_done():
    db().execute(
        "UPDATE users SET welcomed_at=? WHERE id=? AND welcomed_at IS NULL",
        (now_local().isoformat(timespec="seconds"), current_id()),
    )
    db().commit()
    return redirect(url_for("dashboard"))


@app.route("/dashboard")
@login_required
def dashboard():
    uid = current_id()
    stats = get_deadline_stats(uid)
    rows = db().execute(
        "SELECT * FROM deadlines WHERE user_id=? AND status!='Completed' ORDER BY due_at",
        (uid,),
    ).fetchall()
    now = now_local()
    ranked = sorted(
        (row for row in rows if deadline_urgency(row, now) != "overdue"),
        key=lambda row: (
            {"critical": 0, "upcoming": 1, "safe": 2}[deadline_urgency(row, now)],
            {"High": 0, "Medium": 1, "Low": 2}[row["priority"]],
            row["due_at"],
        ),
    )
    today = today_local().isoformat()
    activities = db().execute(
        "SELECT * FROM activities WHERE user_id=? AND date=? ORDER BY start_time",
        (uid, today),
    ).fetchall()
    goals = goal_rows(uid, active=True)
    weekly = weekly_activity_data(uid)
    progress_data = daily_progress(uid)
    badges = dashboard_badges(uid, progress_data)
    return render_template(
        "dashboard.html",
        stats=stats,
        deadlines=ranked[:3],
        activities=activities,
        goals=goals,
        weekly=weekly,
        daily_progress=progress_data,
        badges=badges,
    )


def goal_rows(uid, active=None):
    query = "SELECT * FROM goals WHERE user_id=?"
    args = [uid]
    if active is True:
        query += " AND status='Active'"
    if active is False:
        query += " AND status='Completed'"
    goals = db().execute(query + " ORDER BY target_date", args).fetchall()
    if not goals:
        return []
    goal_ids = [g_row["id"] for g_row in goals]
    placeholders = ",".join("?" * len(goal_ids))
    ms_rows = db().execute(
        f"SELECT * FROM milestones WHERE goal_id IN ({placeholders}) ORDER BY id",
        goal_ids,
    ).fetchall()
    ms_by_goal = defaultdict(list)
    for m in ms_rows:
        ms_by_goal[m["goal_id"]].append(dict(m))
    result = []
    for goal in goals:
        milestones = ms_by_goal[goal["id"]]
        pct = round(sum(m["is_done"] for m in milestones) / len(milestones) * 100) if milestones else 0
        result.append(
            {
                "row": dict(goal),
                "milestones": milestones,
                "progress": 100 if goal["status"] == "Completed" else pct,
            }
        )
    return result


def weekly_activity_data(uid):
    today = today_local()
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    dl_rows = db().execute(
        "SELECT date(completed_at) AS d, COUNT(*) AS c FROM deadlines "
        "WHERE user_id=? AND status='Completed' AND date(completed_at) BETWEEN ? AND ? "
        "GROUP BY date(completed_at)",
        (uid, monday.isoformat(), sunday.isoformat()),
    ).fetchall()
    act_rows = db().execute(
        "SELECT date AS d, COUNT(*) AS c FROM activities "
        "WHERE user_id=? AND is_done=1 AND date BETWEEN ? AND ? "
        "GROUP BY date",
        (uid, monday.isoformat(), sunday.isoformat()),
    ).fetchall()
    dl_map = {r["d"]: r["c"] for r in dl_rows}
    act_map = {r["d"]: r["c"] for r in act_rows}
    labels, values = [], []
    for offset in range(7):
        day = monday + timedelta(days=offset)
        day_str = day.isoformat()
        labels.append(day.strftime("%a"))
        values.append(dl_map.get(day_str, 0) + act_map.get(day_str, 0))
    return {"labels": labels, "values": values}


@app.route("/radar")
@login_required
def radar():
    uid = current_id()
    all_rows = db().execute("SELECT * FROM deadlines WHERE user_id=?", (uid,)).fetchall()
    now = now_local()
    rows = sorted(
        all_rows,
        key=lambda r: (
            0 if deadline_urgency(r, now) == "overdue" else 1,
            {"critical": 0, "upcoming": 1, "safe": 2, "overdue": 3, "completed": 4}[deadline_urgency(r, now)],
            {"High": 0, "Medium": 1, "Low": 2}[r["priority"]],
            r["due_at"],
        ),
    )
    stats = get_deadline_stats(uid)
    open_not_overdue = [r for r in all_rows if deadline_urgency(r, now) in ("critical", "upcoming", "safe")]
    nxt = sorted(
        open_not_overdue,
        key=lambda r: (
            {"critical": 0, "upcoming": 1, "safe": 2}[deadline_urgency(r, now)],
            {"High": 0, "Medium": 1, "Low": 2}[r["priority"]],
            r["due_at"],
        ),
    )
    reminder_rows = db().execute(
        "SELECT deadline_id,remind_at FROM reminders WHERE user_id=? AND triggered_at IS NULL ORDER BY id DESC",
        (uid,),
    ).fetchall()
    reminder_by_deadline = {}
    for reminder in reminder_rows:
        reminder_by_deadline.setdefault(reminder["deadline_id"], reminder["remind_at"])
    rows = [dict(row) for row in rows]
    for row in rows:
        row["remind_at"] = reminder_by_deadline.get(row["id"], "")
    grouped = {key: [r for r in rows if deadline_urgency(r, now) == key] for key in ("overdue", "critical", "upcoming", "safe")}
    filter_value = request.args.get("filter", "")
    status_filter = request.args.get("status", "")
    next_deadline = dict(nxt[0]) if nxt else None
    if next_deadline:
        next_deadline["remind_at"] = reminder_by_deadline.get(next_deadline["id"], "")
    return render_template(
        "radar.html",
        rows=rows,
        stats=stats,
        next_deadline=next_deadline,
        groups=grouped,
        filter_value=filter_value,
        status_filter=status_filter,
    )


@app.route("/planner")
@login_required
def planner():
    selected = request.args.get("date", today_local().isoformat())
    try:
        date.fromisoformat(selected)
    except ValueError:
        selected = today_local().isoformat()
    activities = db().execute(
        "SELECT * FROM activities WHERE user_id=? AND date=? ORDER BY start_time",
        (current_id(), selected),
    ).fetchall()
    return render_template(
        "planner.html",
        activities=[dict(a) for a in activities],
        selected=selected,
        day_label=date.fromisoformat(selected).strftime("%A, %B %d"),
    )


@app.route("/goals")
@login_required
def goals():
    return render_template(
        "goals.html",
        active_goals=goal_rows(current_id(), True),
        completed_goals=goal_rows(current_id(), False),
    )


@app.route("/progress")
@login_required
def progress():
    uid = current_id()
    stats = get_deadline_stats(uid)
    active = goal_rows(uid, True)
    goal_pct = round(sum(x["progress"] for x in active) / len(active)) if active else 0
    weekly = weekly_activity_data(uid)
    cat_rows = db().execute(
        "SELECT category, COUNT(*) AS c FROM deadlines WHERE user_id=? GROUP BY category",
        (uid,),
    ).fetchall()
    categories = {cat: 0 for cat in ALLOWED_DEADLINE_CATEGORIES}
    for r in cat_rows:
        if r["category"] in categories:
            categories[r["category"]] = r["c"]
    pri_rows = db().execute(
        "SELECT priority, status, COUNT(*) AS c FROM deadlines WHERE user_id=? GROUP BY priority, status",
        (uid,),
    ).fetchall()
    priority = {p: {s: 0 for s in ALLOWED_STATUSES} for p in ALLOWED_PRIORITIES}
    for r in pri_rows:
        if r["priority"] in priority and r["status"] in priority[r["priority"]]:
            priority[r["priority"]][r["status"]] = r["c"]
    daily_count = db().execute(
        "SELECT COUNT(*) FROM activities WHERE user_id=? AND date=?",
        (uid, today_local().isoformat()),
    ).fetchone()[0]
    daily = daily_progress(uid)
    star_progress = daily["percent"]
    star_mood = (
        "dim"
        if star_progress == 0
        else "yellow"
        if star_progress <= 33
        else "orange"
        if star_progress <= 66
        else "pink"
        if star_progress < 100
        else "blue"
    )
    happy = star_progress == 100
    return render_template(
        "progress.html",
        stats=stats,
        goal_pct=goal_pct,
        active_count=len(active),
        weekly=weekly,
        categories=categories,
        priority=priority,
        happy=happy,
        today_count=daily_count,
        daily_count=daily_count,
        daily_progress=daily,
        star_progress=star_progress,
        star_mood=star_mood,
    )


@app.route("/reminders")
@login_required
def reminders():
    items = db().execute(
        "SELECT r.*,d.title AS deadline_title,d.course_code FROM reminders r "
        "LEFT JOIN deadlines d ON d.id=r.deadline_id WHERE r.user_id=? ORDER BY r.remind_at DESC",
        (current_id(),),
    ).fetchall()
    deadlines = db().execute(
        "SELECT id,title FROM deadlines WHERE user_id=? AND status!='Completed' ORDER BY due_at",
        (current_id(),),
    ).fetchall()
    now = now_local().isoformat(timespec="minutes")
    triggered = [row for row in items if row["triggered_at"] or row["remind_at"] <= now]
    upcoming = [row for row in items if not row["triggered_at"] and row["remind_at"] > now]
    return render_template(
        "reminders.html",
        triggered_reminders=triggered,
        upcoming_reminders=upcoming,
        deadlines=deadlines,
        now=now,
    )


@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        action = request.form.get("action")
        user = db().execute("SELECT * FROM users WHERE id=?", (current_id(),)).fetchone()
        if not user:
            session.clear()
            return redirect(url_for("login"))
        if action == "profile":
            name = request.form.get("name", "").strip()
            course = request.form.get("course", "").strip()
            semester = request.form.get("semester", "").strip()
            try:
                lead_minutes = int(request.form.get("lead_minutes", ""))
            except ValueError:
                lead_minutes = 0
            notifications = request.form.get("notifications", "0")
            if len(name) < 2 or len(name) > 100:
                flash("Use a display name between 2 and 100 characters.", "error")
            elif len(course) > 100 or len(semester) > 100:
                flash("Course and semester must be 100 characters or fewer.", "error")
            elif lead_minutes not in ALLOWED_LEAD_MINUTES or notifications not in ("0", "1"):
                flash("Choose a valid reminder preference.", "error")
            else:
                db().execute(
                    "UPDATE users SET name=?,course=?,semester=?,reminder_lead_minutes=?,notifications=? WHERE id=?",
                    (name, course, semester, lead_minutes, int(notifications), current_id()),
                )
                flash("Profile saved.", "success")
        elif action == "password":
            old = request.form.get("current_password", "")[:128]
            new = request.form.get("new_password", "")
            confirm = request.form.get("confirm_password", "")
            if not check_password_hash(user["password_hash"], old):
                flash("Current password is incorrect.", "error")
            elif len(new) < 8 or len(new) > 128 or not PASSWORD_HAS_DIGIT.search(new):
                flash("New password needs 8 to 128 characters and a number.", "error")
            elif new != confirm:
                flash("New passwords do not match.", "error")
            else:
                db().execute(
                    "UPDATE users SET password_hash=? WHERE id=?",
                    (generate_password_hash(new), current_id()),
                )
                session["csrf"] = secrets.token_urlsafe(32)
                flash("Password updated.", "success")
        db().commit()
        return redirect(url_for("settings"))
    return render_template("settings.html")


@app.route("/search")
@login_required
def search():
    q = request.args.get("q", "").strip()[:120]
    scope = request.args.get("scope", "")
    allowed_scopes = (
        "dashboard",
        "progress",
        "radar",
        "planner",
        "goals",
        "reminders",
        "store",
        "collection",
        "settings",
    )
    if scope not in allowed_scopes:
        scope = "dashboard"
    uid = current_id()
    pattern = f"%{q}%"
    deadlines = []
    goals_found = []
    activities_found = []
    reminders_found = []
    items_found = []
    collection_found = []
    user_found = None
    if q and scope in ("dashboard", "progress", "radar", ""):
        deadlines = db().execute(
            "SELECT * FROM deadlines WHERE user_id=? AND (title LIKE ? OR course_code LIKE ? OR description LIKE ?) ORDER BY due_at",
            (uid, pattern, pattern, pattern),
        ).fetchall()
    if q and scope in ("dashboard", "progress", "goals", ""):
        goals_found = db().execute(
            "SELECT * FROM goals WHERE user_id=? AND title LIKE ? ORDER BY target_date",
            (uid, pattern),
        ).fetchall()
    if q and scope == "planner":
        activities_found = db().execute(
            "SELECT * FROM activities WHERE user_id=? AND (title LIKE ? OR description LIKE ? OR category LIKE ?) ORDER BY date,start_time",
            (uid, pattern, pattern, pattern),
        ).fetchall()
    if q and scope == "reminders":
        reminders_found = db().execute(
            "SELECT r.*,d.title AS deadline_title FROM reminders r LEFT JOIN deadlines d ON d.id=r.deadline_id "
            "WHERE r.user_id=? AND (r.title LIKE ? OR d.title LIKE ?) ORDER BY r.remind_at DESC",
            (uid, pattern, pattern),
        ).fetchall()
    if q and scope == "store":
        items_found = db().execute(
            "SELECT * FROM store_items WHERE name LIKE ? OR category LIKE ? OR description LIKE ? ORDER BY category,price_coins",
            (pattern, pattern, pattern),
        ).fetchall()
    if q and scope == "collection":
        collection_found = db().execute(
            "SELECT p.*,s.name,s.category,s.description FROM purchases p JOIN store_items s ON s.id=p.item_id "
            "WHERE p.user_id=? AND (s.name LIKE ? OR s.category LIKE ? OR s.description LIKE ?) ORDER BY p.purchased_at DESC",
            (uid, pattern, pattern, pattern),
        ).fetchall()
    if q and scope == "settings":
        user_found = db().execute(
            "SELECT name,email,course,semester FROM users WHERE id=? AND (name LIKE ? OR email LIKE ? OR course LIKE ? OR semester LIKE ?)",
            (uid, pattern, pattern, pattern, pattern),
        ).fetchone()
    return render_template(
        "search.html",
        q=q,
        scope=scope,
        deadlines=deadlines,
        goals_found=goals_found,
        activities_found=activities_found,
        reminders_found=reminders_found,
        items_found=items_found,
        collection_found=collection_found,
        user_found=user_found,
    )


@app.route("/store")
@login_required
def store():
    items = db().execute("SELECT * FROM store_items ORDER BY category,price_coins,name").fetchall()
    history = db().execute(
        "SELECT * FROM coin_transactions WHERE user_id=? ORDER BY created_at DESC LIMIT 20",
        (current_id(),),
    ).fetchall()
    collection_rows = db().execute(
        "SELECT p.*,s.name,s.category,s.image,s.description FROM purchases p "
        "JOIN store_items s ON s.id=p.item_id WHERE p.user_id=? ORDER BY p.purchased_at DESC",
        (current_id(),),
    ).fetchall()
    user = db().execute("SELECT created_at FROM users WHERE id=?", (current_id(),)).fetchone()
    opens = datetime.fromisoformat(user["created_at"]) + timedelta(days=30)
    remaining = max(0, (opens - now_local()).total_seconds())
    return render_template(
        "store.html",
        items=items,
        history=history,
        collection=collection_rows,
        opens_at=opens,
        remaining=int(remaining),
    )


@app.route("/collection")
@login_required
def collection():
    items = db().execute(
        "SELECT p.*,s.name,s.category,s.image,s.description "
        "FROM purchases p JOIN store_items s ON s.id=p.item_id "
        "WHERE p.user_id=? ORDER BY p.purchased_at DESC",
        (current_id(),),
    ).fetchall()
    return render_template("collection.html", items=items)


@app.route("/actions/<action>", methods=["POST"])
@login_required
def actions(action):
    uid = current_id()
    conn = db()
    now_iso = now_local().isoformat(timespec="seconds")
    redirect_default = {
        "deadline-save": "radar",
        "deadline-status": "radar",
        "deadline-delete": "radar",
        "activity-save": "planner",
        "activity-toggle": "planner",
        "activity-delete": "planner",
        "goal-save": "goals",
        "goal-delete": "goals",
        "milestone-add": "goals",
        "milestone-toggle": "goals",
        "goal-complete": "goals",
        "reminder-add": "reminders",
        "reminder-read": "reminders",
        "reminder-read-all": "reminders",
        "reminder-delete": "reminders",
        "buy": "store",
    }.get(action, "dashboard")
    planner_day = None

    if action == "deadline-save":
        raw_id = request.form.get("id", "")
        rid = form_id() if raw_id else None
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        course_code = request.form.get("course_code", "").strip()
        category = request.form.get("category")
        priority = request.form.get("priority")
        status = request.form.get("status", "Pending")
        if (
            not title
            or len(title) > 200
            or len(description) > 1000
            or len(course_code) > 40
            or category not in ALLOWED_DEADLINE_CATEGORIES
            or priority not in ALLOWED_PRIORITIES
            or status not in ALLOWED_STATUSES
        ):
            flash("Check the deadline details and try again.", "error")
            return redirect(url_for("radar"))
        try:
            due = parse_dt(request.form.get("due_at"))
        except ValueError:
            flash("Choose a valid due date and time.", "error")
            return redirect(url_for("radar"))
        reminder_at = None
        reminder = request.form.get("remind_at", "").strip()
        if reminder:
            try:
                reminder_at = parse_dt(reminder)
            except ValueError:
                flash("Choose a valid reminder date and time.", "error")
                return redirect(url_for("radar"))
        done_at = now_iso if status == "Completed" else None
        if rid:
            owned("deadlines", rid, uid)
            conn.execute(
                "UPDATE deadlines SET title=?,description=?,course_code=?,category=?,priority=?,due_at=?,status=?,completed_at=? WHERE id=? AND user_id=?",
                (title, description, course_code, category, priority, due.isoformat(timespec="minutes"), status, done_at, rid, uid),
            )
            deadline_id = rid
        else:
            cur = conn.execute(
                "INSERT INTO deadlines(user_id,title,description,course_code,category,priority,due_at,status,completed_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (uid, title, description, course_code, category, priority, due.isoformat(timespec="minutes"), status, done_at),
            )
            deadline_id = cur.lastrowid
        conn.execute(
            "DELETE FROM reminders WHERE deadline_id=? AND triggered_at IS NULL",
            (deadline_id,),
        )
        if status != "Completed":
            if reminder_at is None:
                lead = conn.execute(
                    "SELECT reminder_lead_minutes FROM users WHERE id=?", (uid,)
                ).fetchone()[0]
                reminder_at = due - timedelta(minutes=lead)
            conn.execute(
                "INSERT INTO reminders(user_id,deadline_id,title,remind_at) VALUES(?,?,?,?)",
                (uid, deadline_id, f"{title} is coming up", reminder_at.isoformat(timespec="minutes")),
            )
        flash("Deadline saved to your Radar.", "success")
    elif action == "deadline-status":
        record_id = form_id()
        row = owned("deadlines", record_id, uid)
        status = request.form.get("status")
        if status not in ALLOWED_STATUSES:
            abort(400)
        conn.execute(
            "UPDATE deadlines SET status=?,completed_at=? WHERE id=? AND user_id=?",
            (status, now_iso if status == "Completed" else None, row["id"], uid),
        )
        conn.execute(
            "DELETE FROM reminders WHERE deadline_id=? AND triggered_at IS NULL", (row["id"],)
        )
        if status != "Completed":
            due = datetime.fromisoformat(row["due_at"])
            lead = conn.execute(
                "SELECT reminder_lead_minutes FROM users WHERE id=?", (uid,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO reminders(user_id,deadline_id,title,remind_at) VALUES(?,?,?,?)",
                (uid, row["id"], f"{row['title']} is coming up", (due - timedelta(minutes=lead)).isoformat(timespec="minutes")),
            )
        flash("Deadline status updated.", "success")
    elif action == "deadline-delete":
        record_id = form_id()
        owned("deadlines", record_id, uid)
        conn.execute("DELETE FROM deadlines WHERE id=? AND user_id=?", (record_id, uid))
        flash("Deadline and linked reminders deleted.", "success")
    elif action == "activity-save":
        raw_id = request.form.get("id", "")
        rid = form_id() if raw_id else None
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        day = request.form.get("date", today_local().isoformat())
        start = request.form.get("start_time", "")
        end = request.form.get("end_time", "")
        category = request.form.get("category")
        try:
            date.fromisoformat(day)
            start_time = datetime.strptime(start, "%H:%M").time()
            end_time = datetime.strptime(end, "%H:%M").time()
        except ValueError:
            flash("Choose a valid date and time for this activity.", "error")
            return redirect(url_for("planner"))
        if (
            not title
            or len(title) > 200
            or len(description) > 1000
            or end_time <= start_time
            or category not in ALLOWED_ACTIVITY_CATEGORIES
        ):
            flash("Add a title (max 200 chars), valid category, and end time after start time.", "error")
            return redirect(url_for("planner", date=day))
        if rid:
            owned("activities", rid, uid)
            conn.execute(
                "UPDATE activities SET title=?,description=?,date=?,start_time=?,end_time=?,category=? WHERE id=? AND user_id=?",
                (title, description, day, start, end, category, rid, uid),
            )
        else:
            conn.execute(
                "INSERT INTO activities(user_id,title,description,date,start_time,end_time,category) VALUES(?,?,?,?,?,?,?)",
                (uid, title, description, day, start, end, category),
            )
        planner_day = day
        maybe_award_coin(uid, day)
        flash("Activity saved.", "success")
    elif action == "activity-toggle":
        record_id = form_id()
        row = owned("activities", record_id, uid)
        if request.form.get("is_done") not in ("0", "1"):
            abort(400)
        done = int(request.form["is_done"])
        conn.execute(
            "UPDATE activities SET is_done=? WHERE id=? AND user_id=?",
            (done, row["id"], uid),
        )
        planner_day = row["date"]
        maybe_award_coin(uid, row["date"])
        flash("Nice work — activity updated!" if done else "Activity marked as planned.", "success")
    elif action == "activity-delete":
        record_id = form_id()
        row = owned("activities", record_id, uid)
        planner_day = row["date"]
        conn.execute("DELETE FROM activities WHERE id=? AND user_id=?", (row["id"], uid))
        flash("Activity deleted.", "success")
    elif action == "goal-save":
        raw_id = request.form.get("id", "")
        rid = form_id() if raw_id else None
        title = request.form.get("title", "").strip()
        typ = request.form.get("type")
        target = request.form.get("target_date") or today_local().isoformat()
        try:
            date.fromisoformat(target)
        except ValueError:
            flash("Choose a valid target date.", "error")
            return redirect(url_for("goals"))
        if not title or len(title) > 200 or typ not in ALLOWED_GOAL_TYPES:
            flash("Enter a goal title (max 200 chars) and valid type.", "error")
            return redirect(url_for("goals"))
        if rid:
            owned("goals", rid, uid)
            conn.execute(
                "UPDATE goals SET title=?,type=?,target_date=? WHERE id=? AND user_id=?",
                (title, typ, target, rid, uid),
            )
        else:
            conn.execute(
                "INSERT INTO goals(user_id,title,type,target_date) VALUES(?,?,?,?)",
                (uid, title, typ, target),
            )
        flash("Goal saved.", "success")
    elif action == "goal-delete":
        record_id = form_id()
        owned("goals", record_id, uid)
        conn.execute("DELETE FROM goals WHERE id=? AND user_id=?", (record_id, uid))
        flash("Goal deleted.", "success")
    elif action == "milestone-add":
        goal = owned("goals", form_id("goal_id"), uid)
        title = request.form.get("title", "").strip()
        if not title or len(title) > 200:
            flash("Enter a milestone title up to 200 characters.", "error")
        else:
            conn.execute("INSERT INTO milestones(goal_id,title) VALUES(?,?)", (goal["id"], title))
            flash("Milestone added.", "success")
    elif action == "milestone-toggle":
        m = owned("milestones", form_id(), uid)
        if request.form.get("is_done") not in ("0", "1"):
            abort(400)
        conn.execute("UPDATE milestones SET is_done=? WHERE id=?", (int(request.form["is_done"]), m["id"]))
        goal = conn.execute("SELECT * FROM goals WHERE id=?", (m["goal_id"],)).fetchone()
        ms = conn.execute("SELECT is_done FROM milestones WHERE goal_id=?", (goal["id"],)).fetchall()
        if ms and all(x["is_done"] for x in ms):
            conn.execute("UPDATE goals SET status='Completed',completed_at=? WHERE id=?", (now_iso, goal["id"]))
        elif goal["status"] == "Completed":
            conn.execute("UPDATE goals SET status='Active',completed_at=NULL WHERE id=?", (goal["id"],))
        flash("Milestone updated.", "success")
        if has_request_context() and request.form.get("is_done") == "1":
            session["dance_teddy"] = True
    elif action == "goal-complete":
        goal = owned("goals", form_id(), uid)
        conn.execute("UPDATE goals SET status='Completed',completed_at=? WHERE id=?", (now_iso, goal["id"]))
        flash("Goal complete — look at you go!", "success")
    elif action == "reminder-add":
        title = request.form.get("title", "").strip()
        linked = request.form.get("deadline_id") or None
        at = request.form.get("remind_at", "")
        if not title or len(title) > 200 or not at:
            flash("Add a reminder title (max 200 chars) and date/time.", "error")
            return redirect(url_for("reminders"))
        try:
            remind_at = parse_dt(at)
        except ValueError:
            flash("Choose a valid reminder date and time.", "error")
            return redirect(url_for("reminders"))
        deadline_id = form_id("deadline_id") if linked else None
        if deadline_id:
            owned("deadlines", deadline_id, uid)
        conn.execute(
            "INSERT INTO reminders(user_id,deadline_id,title,remind_at) VALUES(?,?,?,?)",
            (uid, deadline_id, title, remind_at.isoformat(timespec="minutes")),
        )
        flash("Reminder scheduled.", "success")
    elif action == "reminder-read":
        record_id = form_id()
        owned("reminders", record_id, uid)
        conn.execute("UPDATE reminders SET is_read=1 WHERE id=? AND user_id=?", (record_id, uid))
        flash("Reminder marked as read.", "success")
    elif action == "reminder-read-all":
        conn.execute("UPDATE reminders SET is_read=1 WHERE user_id=?", (uid,))
        flash("All reminders marked as read.", "success")
    elif action == "reminder-delete":
        record_id = form_id()
        owned("reminders", record_id, uid)
        conn.execute("DELETE FROM reminders WHERE id=? AND user_id=?", (record_id, uid))
        flash("Reminder deleted.", "success")
    elif action == "buy":
        item = conn.execute("SELECT * FROM store_items WHERE id=?", (form_id("item_id"),)).fetchone()
        if not item:
            abort(404)
        user = conn.execute("SELECT created_at FROM users WHERE id=?", (uid,)).fetchone()
        if now_local() < datetime.fromisoformat(user["created_at"]) + timedelta(days=30):
            flash("The shop opens 30 days after you join. Your collection is waiting!", "error")
        else:
            if conn.in_transaction:
                conn.commit()
            try:
                conn.execute("BEGIN IMMEDIATE")
                balance = conn.execute(
                    "SELECT COALESCE(SUM(amount),0) FROM coin_transactions WHERE user_id=?",
                    (uid,),
                ).fetchone()[0]
                if balance < item["price_coins"]:
                    conn.rollback()
                    flash(f"You need {item['price_coins'] - balance} more coins.", "error")
                else:
                    conn.execute(
                        "INSERT INTO coin_transactions(user_id,amount,reason,earned_date,created_at) VALUES(?,?,?,?,?)",
                        (uid, -item["price_coins"], f"Bought {item['name']}", today_local().isoformat(), now_iso),
                    )
                    conn.execute(
                        "INSERT INTO purchases(user_id,item_id,price_paid,purchased_at) VALUES(?,?,?,?)",
                        (uid, item["id"], item["price_coins"], now_iso),
                    )
                    conn.commit()
                    flash(f"{item['name']} added to your collection!", "success")
                    session["purchase_confirmed"] = True
            except sqlite3.Error:
                conn.rollback()
                logger.exception("Purchase transaction failed for user %s", uid)
                flash("Could not complete purchase right now. Please try again.", "error")
    else:
        abort(404)

    conn.commit()
    if planner_day and not request.form.get("next"):
        return redirect(url_for("planner", date=planner_day))
    return redirect_back(redirect_default)


def maybe_award_coin(uid, day_str):
    if day_str != today_local().isoformat():
        return
    activities = db().execute(
        "SELECT is_done FROM activities WHERE user_id=? AND date=?",
        (uid, day_str),
    ).fetchall()
    if len(activities) >= 3 and all(a["is_done"] for a in activities):
        exists = db().execute(
            "SELECT 1 FROM coin_transactions WHERE user_id=? AND earned_date=? AND amount=1 AND reason='Daily planner streak'",
            (uid, day_str),
        ).fetchone()
        if not exists:
            now_iso = now_local().isoformat(timespec="seconds")
            cursor = db().execute(
                "INSERT OR IGNORE INTO coin_transactions(user_id,amount,reason,earned_date,created_at) "
                "VALUES(?,1,'Daily planner streak',?,?)",
                (uid, day_str, now_iso),
            )
            if cursor.rowcount and has_request_context():
                session["coin_earned"] = True
                if (
                    db().execute(
                        "SELECT COUNT(*) FROM coin_transactions WHERE user_id=? AND amount>0",
                        (uid,),
                    ).fetchone()[0]
                    == 1
                ):
                    session["first_coin"] = True


@app.route("/api/reminders/due", methods=["POST"])
@login_required
def api_due_reminders():
    uid = current_id()
    now = now_local().isoformat(timespec="minutes")
    stamp = now_local().isoformat(timespec="seconds")
    conn = db()
    due = conn.execute(
        "SELECT id,title FROM reminders WHERE user_id=? AND is_read=0 AND triggered_at IS NULL AND remind_at<=?",
        (uid, now),
    ).fetchall()
    claimed = []
    for item in due:
        cur = conn.execute(
            "UPDATE reminders SET triggered_at=? WHERE id=? AND user_id=? AND triggered_at IS NULL",
            (stamp, item["id"], uid),
        )
        if cur.rowcount == 1:
            claimed.append(item)
    if claimed:
        conn.commit()
    user_row = conn.execute("SELECT notifications FROM users WHERE id=?", (uid,)).fetchone()
    notifications_enabled = bool(user_row[0]) if user_row else False
    return jsonify(
        [
            {"id": r["id"], "title": r["title"], "notifications_enabled": notifications_enabled}
            for r in claimed
        ]
    )


def _error_response(code, message):
    if request.path.startswith("/api/"):
        return jsonify({"error": message}), code
    return render_template("error.html", code=code, message=message), code


@app.errorhandler(400)
def bad_request(_error):
    return _error_response(400, "That request could not be verified. Please refresh and try again.")


@app.errorhandler(403)
def forbidden(_error):
    return _error_response(403, "You do not have permission to view this page.")


@app.errorhandler(404)
def not_found(_error):
    return _error_response(404, "We could not find that page or record.")


@app.errorhandler(405)
def method_not_allowed(_error):
    return _error_response(405, "That action is not supported here.")


@app.errorhandler(413)
def payload_too_large(_error):
    return _error_response(413, "That submission was too large. Please shorten your text and try again.")


@app.errorhandler(429)
def too_many_requests(_error):
    return _error_response(429, "Too many attempts right now. Please wait a few minutes and try again.")


@app.errorhandler(500)
def server_error(error):
    logger.exception("Unhandled server error: %s", error)
    return _error_response(500, "Something went wrong on our side. Please try again in a moment.")


@app.errorhandler(Exception)
def unhandled_exception(error):
    if isinstance(error, HTTPException):
        return _error_response(error.code or 500, error.description or "Unexpected error.")
    logger.exception("Unhandled exception: %s", error)
    return _error_response(500, "Something went wrong on our side. Please try again in a moment.")


init_db()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
