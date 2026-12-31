import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import app as lifesync


class LifeSyncAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "audit_test.db"
        lifesync.DB_PATH = self.db_path
        lifesync.app.config.update(
            TESTING=True,
            SECRET_KEY="test-audit-secret-key-0123456789abcdef",
            SESSION_COOKIE_SECURE=False,
        )
        lifesync.init_db()
        self.client = lifesync.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def csrf(self, client=None):
        c = client or self.client
        with c.session_transaction() as sess:
            return sess["csrf"]

    def register_user(self, email="student@college.edu", name="Ananya Rao", password="Password1", client=None):
        c = client or self.client
        c.get("/register")
        token = self.csrf(c)
        return c.post(
            "/register",
            data={
                "csrf_token": token,
                "name": name,
                "email": email,
                "password": password,
                "confirm_password": password,
            },
        )

    def test_security_headers_and_health_and_errors(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"status": "ok"})
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(r.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")
        self.assertIn("geolocation=()", r.headers.get("Permissions-Policy", ""))

        r404 = self.client.get("/does-not-exist-xyz")
        self.assertEqual(r404.status_code, 404)
        self.assertIn(b"One little hiccup", r404.data)

        r405 = self.client.get("/api/reminders/due")
        self.assertEqual(r405.status_code, 405)

        r_unauth_api = self.client.post("/api/reminders/due", headers={"X-CSRF-Token": self.csrf()})
        self.assertEqual(r_unauth_api.status_code, 401)

    def test_register_validation_celebration_once_and_back_redirect(self):
        self.client.get("/register")
        token = self.csrf()

        # Empty / invalid / weak / mismatch
        bad = self.client.post(
            "/register",
            data={"csrf_token": token, "name": "A", "email": "not-an-email", "password": "short", "confirm_password": "diff"},
        )
        self.assertEqual(bad.status_code, 200)
        self.assertIn(b"Enter a full name", bad.data)
        self.assertIn(b"Enter a valid college email", bad.data)
        self.assertIn(b"8 to 128 characters", bad.data)
        self.assertIn(b"Passwords do not match", bad.data)

        # Very long name
        long_res = self.client.post(
            "/register",
            data={"csrf_token": token, "name": "X" * 150, "email": "long@college.edu", "password": "Password1", "confirm_password": "Password1"},
        )
        self.assertIn(b"Enter a full name", long_res.data)

        # Valid registration -> welcome celebration
        ok = self.register_user(email="maya@college.edu", name="Maya Nair")
        self.assertEqual(ok.status_code, 302)
        self.assertTrue(ok.headers["Location"].endswith("/welcome"))
        welcome = self.client.get("/welcome")
        self.assertEqual(welcome.status_code, 200)
        self.assertIn(b"Welcome, Maya!", welcome.data)
        self.assertIn(b"canvas-confetti@1.9.3", welcome.data)
        self.assertIn("no-store", welcome.headers.get("Cache-Control", ""))

        # Complete celebration -> dashboard; revisiting /welcome redirects
        start = self.client.post("/welcome/start", data={"csrf_token": self.csrf()})
        self.assertTrue(start.headers["Location"].endswith("/dashboard"))
        revisit = self.client.get("/welcome")
        self.assertEqual(revisit.status_code, 302)
        self.assertTrue(revisit.headers["Location"].endswith("/dashboard"))

        # Back button to /register while logged in redirects to /dashboard
        back = self.client.get("/register")
        self.assertEqual(back.status_code, 302)
        self.assertTrue(back.headers["Location"].endswith("/dashboard"))

    def test_login_rate_limiting_and_logout_cache_guard(self):
        self.register_user(email="rate@college.edu")
        self.client.post("/logout", data={"csrf_token": self.csrf()})
        self.client.get("/login")
        token = self.csrf()

        # 5 wrong attempts trigger 429 on the 6th
        for _ in range(5):
            resp = self.client.post(
                "/login",
                data={"csrf_token": token, "email": "rate@college.edu", "password": "WrongPassword9"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Incorrect email or password", resp.data)
        blocked = self.client.post(
            "/login",
            data={"csrf_token": token, "email": "rate@college.edu", "password": "Password1"},
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertIn(b"Too many attempts", blocked.data)
        self.assertIn("Retry-After", blocked.headers)

    def test_user_isolation_and_xss_and_sqli(self):
        # User A creates records including XSS/SQLi strings
        client_a = lifesync.app.test_client()
        self.register_user(email="a@college.edu", name="User <script>alert(1)</script>", client=client_a)
        ta = self.csrf(client_a)
        xss_title = "Lab '<script>alert(2)</script> OR 1=1--"
        due = (lifesync.now_local() + timedelta(days=2)).isoformat(timespec="minutes")
        client_a.post(
            "/actions/deadline-save",
            data={"csrf_token": ta, "title": xss_title, "category": "Assignment", "priority": "High", "due_at": due, "status": "Pending"},
        )
        client_a.post(
            "/actions/activity-save",
            data={"csrf_token": ta, "title": "A activity", "date": lifesync.today_local().isoformat(), "start_time": "09:00", "end_time": "10:00", "category": "Academic"},
        )
        client_a.post(
            "/actions/goal-save",
            data={"csrf_token": ta, "title": "A goal", "type": "Academic", "target_date": lifesync.today_local().isoformat()},
        )
        with lifesync.app.app_context():
            aid_dl = lifesync.db().execute("SELECT id FROM deadlines").fetchone()["id"]
            aid_act = lifesync.db().execute("SELECT id FROM activities").fetchone()["id"]
            aid_goal = lifesync.db().execute("SELECT id FROM goals").fetchone()["id"]
            aid_rem = lifesync.db().execute("SELECT id FROM reminders").fetchone()["id"]
        client_a.post("/actions/milestone-add", data={"csrf_token": ta, "goal_id": str(aid_goal), "title": "A ms"})
        with lifesync.app.app_context():
            aid_ms = lifesync.db().execute("SELECT id FROM milestones").fetchone()["id"]

        # Verify XSS escaped on radar
        radar_html = client_a.get("/radar").data.decode("utf-8")
        self.assertNotIn("<script>alert(2)</script>", radar_html)
        self.assertIn("&lt;script&gt;alert(2)&lt;/script&gt;", radar_html)
        self.assertNotIn("<script>alert(1)</script>", radar_html)

        # User B tries to access/mutate every User A record -> 404
        client_b = lifesync.app.test_client()
        self.register_user(email="b@college.edu", name="User B", client=client_b)
        tb = self.csrf(client_b)
        for action, payload in [
            ("deadline-status", {"id": str(aid_dl), "status": "Completed"}),
            ("deadline-delete", {"id": str(aid_dl)}),
            ("activity-toggle", {"id": str(aid_act), "is_done": "1"}),
            ("activity-delete", {"id": str(aid_act)}),
            ("goal-complete", {"id": str(aid_goal)}),
            ("goal-delete", {"id": str(aid_goal)}),
            ("milestone-add", {"goal_id": str(aid_goal), "title": "hijack"}),
            ("milestone-toggle", {"id": str(aid_ms), "is_done": "1"}),
            ("reminder-read", {"id": str(aid_rem)}),
            ("reminder-delete", {"id": str(aid_rem)}),
            ("reminder-add", {"title": "link hijack", "remind_at": due, "deadline_id": str(aid_dl)}),
        ]:
            with self.subTest(action=action):
                resp = client_b.post(f"/actions/{action}", data={"csrf_token": tb, **payload})
                self.assertEqual(resp.status_code, 404)

    def test_open_redirect_blocked_and_payload_limit(self):
        self.register_user(email="redir@college.edu")
        t = self.csrf()
        r = self.client.post(
            "/actions/reminder-read-all",
            data={"csrf_token": t, "next": "/\\evil.com"},
        )
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("evil.com", r.headers.get("Location", ""))

        big = self.client.post(
            "/actions/goal-save",
            data={"csrf_token": t, "title": "A" * (1024 * 1024 + 50), "type": "Academic", "target_date": lifesync.today_local().isoformat()},
        )
        self.assertEqual(big.status_code, 413)

    def test_planner_preserves_date_and_award_coin_once(self):
        self.register_user(email="plan@college.edu")
        t = self.csrf()
        other_day = (lifesync.today_local() + timedelta(days=2)).isoformat()
        resp = self.client.post(
            "/actions/activity-save",
            data={"csrf_token": t, "title": "Future plan", "date": other_day, "start_time": "10:00", "end_time": "11:00", "category": "Academic"},
        )
        self.assertIn(f"date={other_day}", resp.headers["Location"])

        # Add 3 activities today & mark all done -> exactly 1 coin
        today = lifesync.today_local().isoformat()
        for i in range(3):
            self.client.post(
                "/actions/activity-save",
                data={"csrf_token": t, "title": f"Task {i}", "date": today, "start_time": f"{i+7:02d}:00", "end_time": f"{i+8:02d}:00", "category": "Academic"},
            )
        with lifesync.app.app_context():
            ids = [r["id"] for r in lifesync.db().execute("SELECT id FROM activities WHERE date=?", (today,)).fetchall()]
        for aid in ids:
            self.client.post("/actions/activity-toggle", data={"csrf_token": t, "id": str(aid), "is_done": "1"})
        # Double-toggle off and back on must never award a 2nd coin
        self.client.post("/actions/activity-toggle", data={"csrf_token": t, "id": str(ids[0]), "is_done": "0"})
        self.client.post("/actions/activity-toggle", data={"csrf_token": t, "id": str(ids[0]), "is_done": "1"})
        with lifesync.app.app_context():
            bal = lifesync.db().execute("SELECT COALESCE(SUM(amount),0) FROM coin_transactions").fetchone()[0]
        self.assertEqual(bal, 1)

        # Progress page now at 100% -> teddy shown, no popup
        prog = self.client.get("/progress").data.decode("utf-8")
        self.assertIn('data-state="complete"', prog)
        self.assertIn('id="progressTeddy"', prog)
        self.assertNotIn("Complete this so I can smile!", prog)

    def test_store_lock_and_server_price_enforcement_and_no_negative_balance(self):
        self.register_user(email="shop@college.edu")
        t = self.csrf()
        with lifesync.app.app_context():
            item = lifesync.db().execute("SELECT * FROM store_items WHERE price_coins=5 LIMIT 1").fetchone()
            uid = lifesync.db().execute("SELECT id FROM users WHERE email='shop@college.edu'").fetchone()["id"]
            item_id = item["id"]

        # New user (<30 days) blocked even if POSTing directly
        r_locked = self.client.post("/actions/buy", data={"csrf_token": t, "item_id": str(item_id), "price_coins": "0"}, follow_redirects=True)
        self.assertIn(b"30 days", r_locked.data)

        # Age account 31 days with 3 coins -> "You need 2 more coins."
        with lifesync.app.app_context():
            old_dt = (lifesync.now_local() - timedelta(days=31)).isoformat(timespec="seconds")
            lifesync.db().execute("UPDATE users SET created_at=? WHERE id=?", (old_dt, uid))
            lifesync.db().execute(
                "INSERT INTO coin_transactions(user_id,amount,reason,earned_date,created_at) VALUES(?,3,'Bonus',?,?)",
                (uid, lifesync.today_local().isoformat(), old_dt),
            )
            lifesync.db().commit()
        r_short = self.client.post("/actions/buy", data={"csrf_token": t, "item_id": str(item_id), "price_coins": "1"}, follow_redirects=True)
        self.assertIn(b"You need 2 more coins", r_short.data)

        # Add 2 coins (total 5) and buy twice -> first succeeds, second fails, balance is 0
        with lifesync.app.app_context():
            lifesync.db().execute(
                "INSERT INTO coin_transactions(user_id,amount,reason,earned_date,created_at) VALUES(?,2,'Bonus2',?,?)",
                (uid, lifesync.today_local().isoformat(), lifesync.now_local().isoformat(timespec="seconds")),
            )
            lifesync.db().commit()
        r_ok = self.client.post("/actions/buy", data={"csrf_token": t, "item_id": str(item_id), "price_coins": "0"}, follow_redirects=True)
        self.assertIn(b"added to your collection", r_ok.data)
        r_dup = self.client.post("/actions/buy", data={"csrf_token": t, "item_id": str(item_id)}, follow_redirects=True)
        self.assertIn(b"You need 5 more coins", r_dup.data)
        with lifesync.app.app_context():
            bal = lifesync.db().execute("SELECT COALESCE(SUM(amount),0) FROM coin_transactions WHERE user_id=?", (uid,)).fetchone()[0]
        self.assertEqual(bal, 0)

    def test_reminders_api_post_claims_once_and_deadline_cascade(self):
        self.register_user(email="rem@college.edu")
        t = self.csrf()
        past = (lifesync.now_local() - timedelta(hours=1)).isoformat(timespec="minutes")
        self.client.post(
            "/actions/deadline-save",
            data={"csrf_token": t, "title": "Past due", "category": "Exam", "priority": "High", "due_at": past, "status": "Pending"},
        )
        # First POST claims reminder, second returns empty list (no double toast)
        r1 = self.client.post("/api/reminders/due", headers={"X-CSRF-Token": t})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(len(r1.get_json()), 1)
        r2 = self.client.post("/api/reminders/due", headers={"X-CSRF-Token": t})
        self.assertEqual(r2.get_json(), [])

        # Deleting deadline cascades linked reminders
        with lifesync.app.app_context():
            dl_id = lifesync.db().execute("SELECT id FROM deadlines").fetchone()["id"]
        self.client.post("/actions/deadline-delete", data={"csrf_token": t, "id": str(dl_id)})
        with lifesync.app.app_context():
            rem_count = lifesync.db().execute("SELECT COUNT(*) FROM reminders").fetchone()[0]
        self.assertEqual(rem_count, 0)

    def test_settings_password_change_rotates_csrf(self):
        self.register_user(email="pw@college.edu", password="OldPassword1")
        t_old = self.csrf()
        self.client.post(
            "/settings",
            data={"csrf_token": t_old, "action": "password", "current_password": "OldPassword1", "new_password": "NewPassword2", "confirm_password": "NewPassword2"},
        )
        t_new = self.csrf()
        self.assertNotEqual(t_old, t_new)
        self.client.post("/logout", data={"csrf_token": t_new})
        self.client.get("/login")
        ok = self.client.post("/login", data={"csrf_token": self.csrf(), "email": "pw@college.edu", "password": "NewPassword2"})
        self.assertEqual(ok.status_code, 302)

    def test_goal_milestone_autocompletes_and_midnight_ist_helper(self):
        self.register_user(email="goal@college.edu")
        t = self.csrf()
        self.client.post("/actions/goal-save", data={"csrf_token": t, "title": "Read 2 books", "type": "Personal", "target_date": lifesync.today_local().isoformat()})
        with lifesync.app.app_context():
            gid = lifesync.db().execute("SELECT id FROM goals").fetchone()["id"]
        self.client.post("/actions/milestone-add", data={"csrf_token": t, "goal_id": str(gid), "title": "Book 1"})
        with lifesync.app.app_context():
            mid = lifesync.db().execute("SELECT id FROM milestones").fetchone()["id"]
        self.client.post("/actions/milestone-toggle", data={"csrf_token": t, "id": str(mid), "is_done": "1"})
        with lifesync.app.app_context():
            status = lifesync.db().execute("SELECT status FROM goals WHERE id=?", (gid,)).fetchone()["status"]
        self.assertEqual(status, "Completed")
        # Untoggle reopens
        self.client.post("/actions/milestone-toggle", data={"csrf_token": t, "id": str(mid), "is_done": "0"})
        with lifesync.app.app_context():
            status = lifesync.db().execute("SELECT status FROM goals WHERE id=?", (gid,)).fetchone()["status"]
        self.assertEqual(status, "Active")

        # Verify IST timezone offset (+05:30)
        offset = lifesync.datetime.now(lifesync.APP_TZ).utcoffset()
        self.assertEqual(offset, timedelta(hours=5, minutes=30))

    def test_production_env_guards_and_backup_script(self):
        # Prod without SECRET_KEY must fail fast
        env = {**os.environ, "LIFESYNC_ENV": "production", "SECRET_KEY": ""}
        res = subprocess.run([sys.executable, "-c", "import app"], cwd=str(lifesync.BASE_DIR), env=env, capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("SECRET_KEY", res.stderr)

        # seed.py in production must refuse
        env_seed = {**os.environ, "LIFESYNC_ENV": "production", "SECRET_KEY": "a" * 40, "LIFESYNC_DB": str(self.db_path)}
        res_seed = subprocess.run([sys.executable, "seed.py"], cwd=str(lifesync.BASE_DIR), env=env_seed, capture_output=True, text=True)
        self.assertNotEqual(res_seed.returncode, 0)
        self.assertIn("Refusing to seed", res_seed.stderr)

        # backup_db.py creates a valid SQLite backup
        backup_dir = Path(self.temp.name) / "backups"
        env_bk = {**os.environ, "LIFESYNC_DB": str(self.db_path), "BACKUP_DIR": str(backup_dir)}
        res_bk = subprocess.run([sys.executable, "backup_db.py"], cwd=str(lifesync.BASE_DIR), env=env_bk, capture_output=True, text=True)
        self.assertEqual(res_bk.returncode, 0, res_bk.stderr)
        files = list(backup_dir.glob("lifesync-*.db"))
        self.assertEqual(len(files), 1)
        conn = sqlite3.connect(files[0])
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM store_items").fetchone()[0], 18)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
