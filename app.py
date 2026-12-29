import os
import re
import secrets
import sqlite3
from datetime import date, datetime, time, timedelta
from functools import wraps
from pathlib import Path

from flask import Flask, abort, flash, g, has_request_context, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("LIFESYNC_DB", BASE_DIR / "lifesync.db"))
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-change-this-secret-key")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

app.jinja_env.filters["tomorrow"] = lambda value, offset=1: (date.fromisoformat(value) + timedelta(days=int(offset))).isoformat()
app.jinja_env.globals["today_iso"] = lambda: date.today().isoformat()
app.jinja_env.globals["now_time"] = lambda: datetime.now().strftime("%H:%M")
app.jinja_env.globals["now_iso"] = lambda: datetime.now().isoformat(timespec="minutes")
app.jinja_env.globals["greeting"] = lambda: "morning" if datetime.now().hour < 12 else "afternoon" if datetime.now().hour < 17 else "evening"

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
CREATE INDEX IF NOT EXISTS idx_deadlines_user_due ON deadlines(user_id,due_at);
CREATE INDEX IF NOT EXISTS idx_activities_user_date ON activities(user_id,date);
CREATE INDEX IF NOT EXISTS idx_reminders_user_date ON reminders(user_id,remind_at);
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@app.teardown_appcontext
def close_db(_error):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    catalog = {
        "Snacks": [("Cookie break",5,"A virtual cookie and a tiny pause."),("Bubble tea treat",10,"A cheerful drink for your study break."),("Fruit bowl",8,"A fresh little pick-me-up."),("Choco brownie",12,"Rich, cozy and completely virtual."),("Fancy latte",18,"A warm cup for a focused hour."),("Snack box",25,"A mix of study-time favorites.")],
        "Books": [("Pocket poetry",8,"A few lovely lines for later."),("Creative journal",12,"A fresh page for your thoughts."),("Mystery novella",15,"A cozy story for your next break."),("Study skills guide",20,"Gentle ideas for focused learning."),("Fantasy adventure",25,"A new world to get lost in."),("Bookshop bundle",30,"A virtual stack of delightful reads.")],
        "Toys": [("Tiny plant buddy",5,"A low-maintenance virtual friend."),("Desk duck",8,"Your tiny desk cheerleader."),("Cloud plush",12,"Soft vibes for a busy week."),("Pixel pet",18,"A little digital companion."),("Pocket puzzle",22,"A brain break in miniature."),("Star plushie",30,"A soft star who believes in you.")],
    }
    if conn.execute("SELECT 1 FROM store_items LIMIT 1").fetchone() is None:
        for category, items in catalog.items():
            conn.executemany("INSERT INTO store_items(name,category,price_coins,description) VALUES(?,?,?,?)", [(name,category,price,description) for name,price,description in items])
    conn.commit()
    conn.close()


@app.before_request
def csrf_guard():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    if request.method == "POST":
        token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not token or not secrets.compare_digest(token, session.get("csrf", "")):
            abort(400, "Invalid or missing CSRF token")


@app.context_processor
def common_context():
    user = None
    unread = 0
    balance = 0
    semester = 0
    if session.get("user_id"):
        user = db().execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()
        if user:
            unread = db().execute("SELECT COUNT(*) FROM reminders WHERE user_id=? AND is_read=0", (user["id"],)).fetchone()[0]
            balance = db().execute("SELECT COALESCE(SUM(amount),0) FROM coin_transactions WHERE user_id=?", (user["id"],)).fetchone()[0]
            stats = get_deadline_stats(user["id"])
            semester = round((stats["completed"] + stats["upcoming"] + stats["safe"]) / stats["total"] * 100) if stats["total"] else 0
    return {"current_user": user, "unread_count": unread, "coin_balance": balance, "semester_progress": semester,
            "today_label": date.today().strftime("%a, %b %d"), "csrf_token": session["csrf"]}


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped


def current_id():
    return int(session["user_id"])


def parse_dt(value):
    if not value:
        raise ValueError("A date and time are required.")
    return datetime.fromisoformat(value)


def deadline_urgency(row, now=None):
    if row["status"] == "Completed":
        return "completed"
    due = datetime.fromisoformat(row["due_at"])
    delta = due - (now or datetime.now())
    if delta.total_seconds() < 0: return "overdue"
    if delta <= timedelta(hours=24): return "critical"
    if delta <= timedelta(days=7): return "upcoming"
    return "safe"


app.jinja_env.globals["urgency"] = deadline_urgency
app.jinja_env.globals["deadline_urgency"] = deadline_urgency


def get_deadline_stats(uid):
    rows = db().execute("SELECT * FROM deadlines WHERE user_id=?", (uid,)).fetchall()
    counts = {key: 0 for key in ("completed", "overdue", "critical", "upcoming", "safe")}
    for row in rows: counts[deadline_urgency(row)] += 1
    counts["total"] = len(rows)
    counts["pending"] = counts["critical"] + counts["upcoming"] + counts["safe"]
    return counts


def owned(table, record_id, uid=None):
    uid = uid or current_id()
    if table == "milestones":
        row = db().execute("SELECT m.*,g.user_id FROM milestones m JOIN goals g ON g.id=m.goal_id WHERE m.id=? AND g.user_id=?", (record_id, uid)).fetchone()
    else:
        row = db().execute(f"SELECT * FROM {table} WHERE id=? AND user_id=?", (record_id, uid)).fetchone()
    if row is None: abort(404)
    return row


def redirect_back(default="dashboard"):
    dest = request.form.get("next")
    if dest and dest.startswith("/") and not dest.startswith("//"):
        return redirect(dest)
    return redirect(url_for(default))


@app.route("/")
def index():
    return redirect(url_for("dashboard" if session.get("user_id") else "login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"): return redirect(url_for("dashboard"))
    if request.method == "POST":
        name, email, password = request.form.get("name", "").strip(), request.form.get("email", "").strip().lower(), request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        errors = {}
        if len(name) < 2: errors["name"] = "Please enter your full name."
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email): errors["email"] = "Enter a valid college email address."
        if len(password) < 8 or not re.search(r"\d", password): errors["password"] = "Use at least 8 characters with a number."
        if password != confirm: errors["confirm"] = "Passwords do not match. Check and try again."
        if db().execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone(): errors["email"] = "An account with this email already exists."
        if errors: return render_template("auth.html", mode="register", errors=errors, values=request.form)
        cur = db().execute("INSERT INTO users(name,email,password_hash,created_at) VALUES(?,?,?,?)", (name,email,generate_password_hash(password),datetime.now().isoformat(timespec="seconds")))
        db().commit()
        session.clear(); session["user_id"] = cur.lastrowid; session["csrf"] = secrets.token_urlsafe(32)
        return redirect(url_for("celebration"))
    return render_template("auth.html", mode="register", errors={}, values={})


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"): return redirect(url_for("dashboard"))
    error = False
    if request.method == "POST":
        user = db().execute("SELECT * FROM users WHERE email=?", (request.form.get("email", "").strip().lower(),)).fetchone()
        if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            session.clear(); session["user_id"] = user["id"]; session["csrf"] = secrets.token_urlsafe(32)
            return redirect(url_for("dashboard"))
        error = True
    return render_template("auth.html", mode="login", error=error, errors={}, values=request.form)


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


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
 "Welcome, {name}! The future is lucky to have you."
]

@app.route("/welcome")
@login_required
def celebration():
    user = db().execute("SELECT * FROM users WHERE id=?", (current_id(),)).fetchone()
    if user["welcomed_at"]: return redirect(url_for("dashboard"))
    import random
    return render_template("welcome.html", first_name=user["name"].split()[0], compliment=random.choice(COMPLIMENTS).format(name=user["name"].split()[0]))

@app.route("/welcome/start", methods=["POST"])
@login_required
def welcome_done():
    db().execute("UPDATE users SET welcomed_at=? WHERE id=? AND welcomed_at IS NULL", (datetime.now().isoformat(timespec="seconds"), current_id())); db().commit()
    return redirect(url_for("dashboard"))


@app.route("/dashboard")
@login_required
def dashboard():
    uid=current_id(); stats=get_deadline_stats(uid)
    rows=db().execute("SELECT * FROM deadlines WHERE user_id=? AND status!='Completed' ORDER BY due_at",(uid,)).fetchall()
    ranked=sorted(rows,key=lambda r:( {"overdue":0,"critical":1,"upcoming":2,"safe":3}[deadline_urgency(r)], {"High":0,"Medium":1,"Low":2}[r["priority"]],r["due_at"]))
    for r in rows: pass
    today=date.today().isoformat()
    activities=db().execute("SELECT * FROM activities WHERE user_id=? AND date=? ORDER BY start_time",(uid,today)).fetchall()
    goals=goal_rows(uid, active=True)
    weekly=weekly_activity_data(uid)
    return render_template("dashboard.html",stats=stats,deadlines=ranked[:3],activities=activities,goals=goals,weekly=weekly)


def goal_rows(uid, active=None):
    query="SELECT * FROM goals WHERE user_id=?"; args=[uid]
    if active is True: query += " AND status='Active'"
    if active is False: query += " AND status='Completed'"
    result=[]
    for goal in db().execute(query+" ORDER BY target_date",args).fetchall():
        milestones=db().execute("SELECT * FROM milestones WHERE goal_id=? ORDER BY id",(goal["id"],)).fetchall()
        pct=round(sum(m["is_done"] for m in milestones)/len(milestones)*100) if milestones else 0
        result.append({"row":dict(goal),"milestones":[dict(m) for m in milestones],"progress":100 if goal["status"]=="Completed" else pct})
    return result


def weekly_activity_data(uid):
    today=date.today(); monday=today-timedelta(days=today.weekday()); labels=[]; values=[]
    for offset in range(7):
        day=monday+timedelta(days=offset); labels.append(day.strftime("%a"))
        values.append(db().execute("SELECT COUNT(*) FROM deadlines WHERE user_id=? AND status='Completed' AND date(completed_at)=?",(uid,day.isoformat())).fetchone()[0])
    return {"labels":labels,"values":values}


@app.route("/radar")
@login_required
def radar():
    uid=current_id(); all_rows=db().execute("SELECT * FROM deadlines WHERE user_id=?",(uid,)).fetchall()
    rows=sorted(all_rows,key=lambda r:(0 if deadline_urgency(r)=="overdue" else 1, {"critical":0,"upcoming":1,"safe":2,"overdue":3,"completed":4}[deadline_urgency(r)], {"High":0,"Medium":1,"Low":2}[r["priority"]],r["due_at"]))
    stats=get_deadline_stats(uid)
    open_not_overdue=[r for r in all_rows if deadline_urgency(r) in ("critical","upcoming","safe")]
    nxt=sorted(open_not_overdue,key=lambda r:({"critical":0,"upcoming":1,"safe":2}[deadline_urgency(r)],{"High":0,"Medium":1,"Low":2}[r["priority"]],r["due_at"]))
    grouped={key:[r for r in rows if deadline_urgency(r)==key] for key in ("overdue","critical","upcoming","safe")}
    filter_value=request.args.get("filter","")
    status_filter=request.args.get("status","")
    return render_template("radar.html",rows=[dict(r) for r in rows],stats=stats,next_deadline=dict(nxt[0]) if nxt else None,groups={k:[dict(r) for r in v] for k,v in grouped.items()},filter_value=filter_value,status_filter=status_filter)


@app.route("/planner")
@login_required
def planner():
    selected=request.args.get("date",date.today().isoformat())
    try: date.fromisoformat(selected)
    except ValueError: selected=date.today().isoformat()
    activities=db().execute("SELECT * FROM activities WHERE user_id=? AND date=? ORDER BY start_time",(current_id(),selected)).fetchall()
    return render_template("planner.html",activities=[dict(a) for a in activities],selected=selected,day_label=date.fromisoformat(selected).strftime("%A, %B %d"))


@app.route("/goals")
@login_required
def goals(): return render_template("goals.html",active_goals=goal_rows(current_id(),True),completed_goals=goal_rows(current_id(),False))


@app.route("/progress")
@login_required
def progress():
    uid=current_id(); stats=get_deadline_stats(uid); active=goal_rows(uid,True)
    all_goals=goal_rows(uid); goal_pct=round(sum(x["progress"] for x in active)/len(active)) if active else 0
    weekly=weekly_activity_data(uid)
    categories={x:db().execute("SELECT COUNT(*) FROM deadlines WHERE user_id=? AND category=?",(uid,x)).fetchone()[0] for x in ("Assignment","Exam","Project","Other")}
    priority={p:{s:db().execute("SELECT COUNT(*) FROM deadlines WHERE user_id=? AND priority=? AND status=?",(uid,p,s)).fetchone()[0] for s in ("Completed","Pending","In Progress")} for p in ("High","Medium","Low")}
    activities=db().execute("SELECT * FROM activities WHERE user_id=? AND date=?",(uid,date.today().isoformat())).fetchall()
    happy=bool(activities) and all(a["is_done"] for a in activities) and not stats["overdue"]
    daily_count=db().execute("SELECT COUNT(*) FROM activities WHERE user_id=? AND date=?",(uid,date.today().isoformat())).fetchone()[0]
    done_count=sum(a["is_done"] for a in activities)
    # The Progress star reflects today's activities and deadline workload together.
    due_today=db().execute("SELECT status FROM deadlines WHERE user_id=? AND date(due_at)=?",(uid,date.today().isoformat())).fetchall()
    star_total=len(activities)+len(due_today)
    star_done=done_count+sum(d["status"]=="Completed" for d in due_today)
    star_progress=round(star_done/star_total*100) if star_total else 0
    star_mood="dim" if star_progress==0 else "yellow" if star_progress<=33 else "orange" if star_progress<=66 else "pink" if star_progress<100 else "blue"
    happy=star_progress==100
    return render_template("progress.html",stats=stats,goal_pct=goal_pct,active_count=len(active),weekly=weekly,categories=categories,priority=priority,happy=happy,today_count=len(activities),daily_count=daily_count,star_progress=star_progress,star_mood=star_mood)


@app.route("/reminders")
@login_required
def reminders():
    items=db().execute("SELECT r.*,d.title AS deadline_title,d.course_code FROM reminders r LEFT JOIN deadlines d ON d.id=r.deadline_id WHERE r.user_id=? ORDER BY r.remind_at DESC",(current_id(),)).fetchall()
    deadlines=db().execute("SELECT id,title FROM deadlines WHERE user_id=? AND status!='Completed' ORDER BY due_at",(current_id(),)).fetchall()
    return render_template("reminders.html",reminders=items,deadlines=deadlines)


@app.route("/settings",methods=["GET","POST"])
@login_required
def settings():
    if request.method=="POST":
        action=request.form.get("action")
        user=db().execute("SELECT * FROM users WHERE id=?",(current_id(),)).fetchone()
        if action=="profile":
            name=request.form.get("name","").strip(); course=request.form.get("course","").strip(); semester=request.form.get("semester","").strip()
            if not name: flash("Please enter a display name.","error")
            else:
                db().execute("UPDATE users SET name=?,course=?,semester=?,reminder_lead_minutes=?,notifications=? WHERE id=?",(name,course,semester,int(request.form.get("lead_minutes",120)),int(request.form.get("notifications",0)),current_id())); flash("Profile saved.","success")
        elif action=="password":
            old=request.form.get("current_password",""); new=request.form.get("new_password","")
            if not check_password_hash(user["password_hash"],old): flash("Current password is incorrect.","error")
            elif len(new)<8 or not re.search(r"\d",new): flash("New password needs 8 characters and a number.","error")
            else: db().execute("UPDATE users SET password_hash=? WHERE id=?",(generate_password_hash(new),current_id())); flash("Password updated.","success")
        db().commit(); return redirect(url_for("settings"))
    return render_template("settings.html")


@app.route("/search")
@login_required
def search():
    q=request.args.get("q","").strip()
    uid=current_id()
    deadlines=db().execute("SELECT * FROM deadlines WHERE user_id=? AND (title LIKE ? OR course_code LIKE ? OR description LIKE ?) ORDER BY due_at",(uid,f"%{q}%",f"%{q}%",f"%{q}%")).fetchall() if q else []
    goals_found=db().execute("SELECT * FROM goals WHERE user_id=? AND title LIKE ? ORDER BY target_date",(uid,f"%{q}%")).fetchall() if q else []
    return render_template("search.html",q=q,deadlines=deadlines,goals_found=goals_found)


@app.route("/store")
@login_required
def store():
    items=db().execute("SELECT * FROM store_items ORDER BY category,price_coins,name").fetchall()
    history=db().execute("SELECT * FROM coin_transactions WHERE user_id=? ORDER BY created_at DESC LIMIT 20",(current_id(),)).fetchall()
    collection=db().execute("SELECT p.*,s.name,s.category,s.image,s.description FROM purchases p JOIN store_items s ON s.id=p.item_id WHERE p.user_id=? ORDER BY p.purchased_at DESC",(current_id(),)).fetchall()
    user=db().execute("SELECT created_at FROM users WHERE id=?",(current_id(),)).fetchone()
    opens=datetime.fromisoformat(user["created_at"])+timedelta(days=30)
    remaining=max(0,(opens-datetime.now()).total_seconds())
    return render_template("store.html",items=items,history=history,collection=collection,opens_at=opens,remaining=int(remaining))


@app.route("/actions/<action>",methods=["POST"])
@login_required
def actions(action):
    uid=current_id(); conn=db(); now=datetime.now().isoformat(timespec="seconds")
    if action=="deadline-save":
        rid=request.form.get("id",""); title=request.form.get("title","").strip(); category=request.form.get("category"); priority=request.form.get("priority"); status=request.form.get("status","Pending")
        if not title or category not in ("Assignment","Exam","Project","Other") or priority not in ("High","Medium","Low") or status not in ("Pending","In Progress","Completed"):
            flash("Check the deadline details and try again.","error"); return redirect(url_for("radar"))
        try: due=parse_dt(request.form.get("due_at"))
        except ValueError: flash("Choose a valid due date and time.","error"); return redirect(url_for("radar"))
        done_at=now if status=="Completed" else None
        if rid:
            owned("deadlines",int(rid),uid)
            conn.execute("UPDATE deadlines SET title=?,description=?,course_code=?,category=?,priority=?,due_at=?,status=?,completed_at=? WHERE id=? AND user_id=?",(title,request.form.get("description",""),request.form.get("course_code",""),category,priority,due.isoformat(timespec="minutes"),status,done_at,int(rid),uid))
            deadline_id=int(rid)
        else:
            cur=conn.execute("INSERT INTO deadlines(user_id,title,description,course_code,category,priority,due_at,status,completed_at) VALUES(?,?,?,?,?,?,?,?,?)",(uid,title,request.form.get("description",""),request.form.get("course_code",""),category,priority,due.isoformat(timespec="minutes"),status,done_at)); deadline_id=cur.lastrowid
        reminder=request.form.get("remind_at","")
        if reminder:
            conn.execute("INSERT INTO reminders(user_id,deadline_id,title,remind_at) VALUES(?,?,?,?)",(uid,deadline_id,f"{title} is coming up",datetime.fromisoformat(reminder).isoformat(timespec="minutes")))
        elif not rid:
            lead=conn.execute("SELECT reminder_lead_minutes FROM users WHERE id=?",(uid,)).fetchone()[0]
            conn.execute("INSERT INTO reminders(user_id,deadline_id,title,remind_at) VALUES(?,?,?,?)",(uid,deadline_id,f"{title} is coming up",(due-timedelta(minutes=lead)).isoformat(timespec="minutes")))
        flash("Deadline saved to your Radar.","success")
    elif action=="deadline-status":
        row=owned("deadlines",int(request.form["id"]),uid); status=request.form.get("status")
        if status not in ("Pending","In Progress","Completed"): abort(400)
        conn.execute("UPDATE deadlines SET status=?,completed_at=? WHERE id=? AND user_id=?",(status,now if status=="Completed" else None,row["id"],uid)); flash("Deadline status updated.","success")
    elif action=="deadline-delete":
        owned("deadlines",int(request.form["id"]),uid); conn.execute("DELETE FROM deadlines WHERE id=? AND user_id=?",(int(request.form["id"]),uid)); flash("Deadline and linked reminders deleted.","success")
    elif action=="activity-save":
        rid=request.form.get("id",""); title=request.form.get("title","").strip(); day=request.form.get("date",date.today().isoformat()); start=request.form.get("start_time",""); end=request.form.get("end_time",""); category=request.form.get("category")
        if not title or not start or not end or end<=start or category not in ("Academic","Personal","Health","Other"):
            flash("Add a title, valid category, and end time after start time.","error"); return redirect(url_for("planner",date=day))
        if rid:
            owned("activities",int(rid),uid); conn.execute("UPDATE activities SET title=?,description=?,date=?,start_time=?,end_time=?,category=? WHERE id=? AND user_id=?",(title,request.form.get("description",""),day,start,end,category,int(rid),uid))
        else: conn.execute("INSERT INTO activities(user_id,title,description,date,start_time,end_time,category) VALUES(?,?,?,?,?,?,?)",(uid,title,request.form.get("description",""),day,start,end,category))
        maybe_award_coin(uid,day); flash("Activity saved.","success")
    elif action=="activity-toggle":
        row=owned("activities",int(request.form["id"]),uid); done=int(request.form.get("is_done","0"))
        conn.execute("UPDATE activities SET is_done=? WHERE id=? AND user_id=?",(done,row["id"],uid)); maybe_award_coin(uid,row["date"]); flash("Nice work — activity updated!" if done else "Activity marked as planned.","success")
    elif action=="activity-delete":
        row=owned("activities",int(request.form["id"]),uid); conn.execute("DELETE FROM activities WHERE id=? AND user_id=?",(row["id"],uid)); flash("Activity deleted.","success")
    elif action=="goal-save":
        rid=request.form.get("id",""); title=request.form.get("title","").strip(); typ=request.form.get("type"); target=request.form.get("target_date") or date.today().isoformat()
        if not title or typ not in ("Academic","Personal"): flash("Enter a goal title and type.","error"); return redirect(url_for("goals"))
        if rid:
            owned("goals",int(rid),uid); conn.execute("UPDATE goals SET title=?,type=?,target_date=? WHERE id=? AND user_id=?",(title,typ,target,int(rid),uid))
        else: conn.execute("INSERT INTO goals(user_id,title,type,target_date) VALUES(?,?,?,?)",(uid,title,typ,target))
        flash("Goal saved.","success")
    elif action=="goal-delete":
        owned("goals",int(request.form["id"]),uid); conn.execute("DELETE FROM goals WHERE id=? AND user_id=?",(int(request.form["id"]),uid)); flash("Goal deleted.","success")
    elif action=="milestone-add":
        goal=owned("goals",int(request.form["goal_id"]),uid); title=request.form.get("title","").strip()
        if title: conn.execute("INSERT INTO milestones(goal_id,title) VALUES(?,?)",(goal["id"],title))
        flash("Milestone added.","success")
    elif action=="milestone-toggle":
        m=owned("milestones",int(request.form["id"]),uid); conn.execute("UPDATE milestones SET is_done=? WHERE id=?",(int(request.form.get("is_done","0")),m["id"]))
        goal=conn.execute("SELECT * FROM goals WHERE id=?",(m["goal_id"],)).fetchone(); ms=conn.execute("SELECT * FROM milestones WHERE goal_id=?",(goal["id"],)).fetchall()
        if ms and all(x["is_done"] for x in ms): conn.execute("UPDATE goals SET status='Completed',completed_at=? WHERE id=?",(now,goal["id"]))
        elif goal["status"]=="Completed": conn.execute("UPDATE goals SET status='Active',completed_at=NULL WHERE id=?",(goal["id"],))
        flash("Milestone updated.","success")
        if has_request_context() and request.form.get("is_done") == "1": session["dance_teddy"] = True
    elif action=="goal-complete":
        goal=owned("goals",int(request.form["id"]),uid); conn.execute("UPDATE goals SET status='Completed',completed_at=? WHERE id=?",(now,goal["id"]))
        flash("Goal complete — look at you go!","success")
    elif action=="reminder-add":
        title=request.form.get("title","").strip(); linked=request.form.get("deadline_id") or None
        at=request.form.get("remind_at","")
        if not title or not at: flash("Add a reminder title and date/time.","error"); return redirect(url_for("reminders"))
        if linked: owned("deadlines",int(linked),uid)
        conn.execute("INSERT INTO reminders(user_id,deadline_id,title,remind_at) VALUES(?,?,?,?)",(uid,linked,title,datetime.fromisoformat(at).isoformat(timespec="minutes"))); flash("Reminder scheduled.","success")
    elif action=="reminder-read":
        owned("reminders",int(request.form["id"]),uid); conn.execute("UPDATE reminders SET is_read=1 WHERE id=? AND user_id=?",(int(request.form["id"]),uid)); flash("Reminder marked as read.","success")
    elif action=="reminder-read-all": conn.execute("UPDATE reminders SET is_read=1 WHERE user_id=?",(uid,)); flash("All reminders marked as read.","success")
    elif action=="reminder-delete":
        owned("reminders",int(request.form["id"]),uid); conn.execute("DELETE FROM reminders WHERE id=? AND user_id=?",(int(request.form["id"]),uid)); flash("Reminder deleted.","success")
    elif action=="buy":
        item=conn.execute("SELECT * FROM store_items WHERE id=?",(int(request.form["item_id"]),)).fetchone()
        if not item: abort(404)
        user=conn.execute("SELECT created_at FROM users WHERE id=?",(uid,)).fetchone()
        if datetime.now()<datetime.fromisoformat(user["created_at"])+timedelta(days=30): flash("The shop opens 30 days after you join. Your collection is waiting!","error")
        else:
            conn.execute("BEGIN IMMEDIATE")
            balance=conn.execute("SELECT COALESCE(SUM(amount),0) FROM coin_transactions WHERE user_id=?",(uid,)).fetchone()[0]
            if balance<item["price_coins"]: flash(f"You need {item['price_coins']-balance} more coins.","error")
            else:
                conn.execute("INSERT INTO coin_transactions(user_id,amount,reason,earned_date,created_at) VALUES(?,?,?,?,?)",(uid,-item["price_coins"],f"Bought {item['name']}",date.today().isoformat(),now))
                conn.execute("INSERT INTO purchases(user_id,item_id,price_paid,purchased_at) VALUES(?,?,?,?)",(uid,item["id"],item["price_coins"],now)); flash(f"{item['name']} added to your collection!","success")
                session["purchase_confirmed"] = True
    else: abort(404)
    conn.commit()
    return redirect_back({"deadline-save":"radar","deadline-status":"radar","deadline-delete":"radar","activity-save":"planner","activity-toggle":"planner","activity-delete":"planner","goal-save":"goals","goal-delete":"goals","milestone-add":"goals","milestone-toggle":"goals","goal-complete":"goals","reminder-add":"reminders","reminder-read":"reminders","reminder-read-all":"reminders","reminder-delete":"reminders","buy":"store"}.get(action,"dashboard"))


def maybe_award_coin(uid, day_str):
    if day_str != date.today().isoformat(): return
    activities=db().execute("SELECT is_done FROM activities WHERE user_id=? AND date=?",(uid,day_str)).fetchall()
    if len(activities)>=3 and all(a["is_done"] for a in activities):
        exists=db().execute("SELECT 1 FROM coin_transactions WHERE user_id=? AND earned_date=? AND amount=1",(uid,day_str)).fetchone()
        if not exists:
            now=datetime.now().isoformat(timespec="seconds")
            db().execute("INSERT INTO coin_transactions(user_id,amount,reason,earned_date,created_at) VALUES(?,1,'Daily planner streak',?,?)",(uid,day_str,now))
            if has_request_context():
                session["coin_earned"] = True
                if db().execute("SELECT COUNT(*) FROM coin_transactions WHERE user_id=? AND amount>0",(uid,)).fetchone()[0] == 1:
                    session["first_coin"] = True


@app.route("/api/reminders/due")
@login_required
def api_due_reminders():
    uid=current_id(); now=datetime.now().isoformat(timespec="minutes")
    due=db().execute("SELECT * FROM reminders WHERE user_id=? AND is_read=0 AND triggered_at IS NULL AND remind_at<=?",(uid,now)).fetchall()
    if due:
        for item in due: db().execute("UPDATE reminders SET triggered_at=? WHERE id=? AND user_id=?",(datetime.now().isoformat(timespec="seconds"),item["id"],uid))
        db().commit()
    notifications_enabled = bool(db().execute("SELECT notifications FROM users WHERE id=?", (uid,)).fetchone()[0])
    return jsonify([{"id":r["id"],"title":r["title"],"notifications_enabled":notifications_enabled} for r in due])


@app.errorhandler(400)
def bad_request(error): return render_template("error.html",code=400,message="That request could not be verified. Please refresh and try again."),400


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")


init_db()
