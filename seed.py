import sys
from datetime import timedelta
from werkzeug.security import generate_password_hash
from app import IS_PROD, STORE_CATALOG, app, db, init_db, now_local, today_local

if IS_PROD and "--allow-prod-demo" not in sys.argv:
    raise SystemExit(
        "Refusing to seed demo account in production (LIFESYNC_ENV/FLASK_ENV=production). "
        "Pass --allow-prod-demo only if you truly intend to create a demo user."
    )

with app.app_context():
    init_db()
    conn = db()
    email = "demo@lifesync.test"
    row = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
    if row:
        conn.execute("DELETE FROM users WHERE id=?", (row["id"],))
    now = now_local()
    today_d = today_local()
    today = today_d.isoformat()
    created = (now - timedelta(days=45)).isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO users(name,email,password_hash,course,semester,reminder_lead_minutes,created_at,welcomed_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        ("Jeevasri B.", email, generate_password_hash("LifeSync2026"), "B.Tech Computer Science", "Semester 5", 120, created, created),
    )
    uid = cur.lastrowid
    samples = [
        ("Computer Networks Packet Analysis", "Wireshark TCP trace", "CS304", "Assignment", "High", now - timedelta(hours=6), "Pending"),
        ("DBMS Normalization Lab", "Upload ER diagram and 3NF SQL scripts.", "CS302", "Assignment", "High", now + timedelta(hours=14), "In Progress"),
        ("Operating Systems Midterm", "Hall 2B", "CS301", "Exam", "High", now + timedelta(days=3, hours=8), "In Progress"),
        ("AI Mini-Project Proposal", "Abstract and dataset", "AI205", "Project", "Medium", now + timedelta(days=11), "Pending"),
        ("Semester 5 Library Book Return", "Central Library", "", "Other", "Low", now - timedelta(days=1), "Completed"),
    ]
    for title, desc, code, cat, pri, due, status in samples:
        cur = conn.execute(
            "INSERT INTO deadlines(user_id,title,description,course_code,category,priority,due_at,status,completed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (uid, title, desc, code, cat, pri, due.isoformat(timespec="minutes"), status, (now - timedelta(days=1)).isoformat(timespec="seconds") if status == "Completed" else None),
        )
        if status != "Completed":
            conn.execute(
                "INSERT INTO reminders(user_id,deadline_id,title,remind_at,is_read) VALUES(?,?,?,?,0)",
                (uid, cur.lastrowid, title + " reminder", (due - timedelta(hours=2)).isoformat(timespec="minutes")),
            )
    plans = [
        ("Morning DSA Warmup (Graphs)", "Solved two BFS/DFS problems.", "08:00", "09:00", "Academic", 1),
        ("DBMS Lab & ER Schema Review", "Finalize 3NF normalization tables.", "10:00", "11:30", "Academic", 0),
        ("Lunch & Library Printouts", "Print lab record sheets.", "13:00", "14:00", "Personal", 0),
        ("Campus Track Run (4 km)", "Evening cardio session.", "17:30", "18:15", "Health", 0),
    ]
    for title, desc, start, end, category, done in plans:
        conn.execute(
            "INSERT INTO activities(user_id,title,description,date,start_time,end_time,category,is_done) VALUES(?,?,?,?,?,?,?,?)",
            (uid, title, desc, today, start, end, category, done),
        )
    goals = [
        ("Flask + SQLite Mini-Project", "Academic", today_d + timedelta(days=18), ["Design SQLite schema & auth routes", "Build Deadline Radar urgency logic", "Connect progress charts", "Prepare demo"]),
        ("5K Campus Run Training", "Personal", today_d + timedelta(days=35), ["Run 2 km without stopping", "Complete 3 morning runs weekly", "Reach 4 km pace", "Complete 5K loop"]),
    ]
    for title, typ, target, milestones in goals:
        cur = conn.execute("INSERT INTO goals(user_id,title,type,target_date) VALUES(?,?,?,?)", (uid, title, typ, target.isoformat()))
        for i, m in enumerate(milestones):
            conn.execute("INSERT INTO milestones(goal_id,title,is_done) VALUES(?,?,?)", (cur.lastrowid, m, 1 if i < 2 else 0))
    conn.execute(
        "INSERT INTO coin_transactions(user_id,amount,reason,earned_date,created_at) VALUES(?,30,'Demo starter balance',?,?)",
        (uid, today, now.isoformat(timespec="seconds")),
    )
    for category, items in STORE_CATALOG.items():
        for name, price, description in items:
            conn.execute(
                "INSERT OR IGNORE INTO store_items(name,category,price_coins,image,description) VALUES(?,?,?,?,?)",
                (name, category, price, "", description),
            )
    conn.commit()
    print("Demo account seeded: demo@lifesync.test / LifeSync2026")
