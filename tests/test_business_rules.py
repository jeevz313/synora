import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
import app as lifesync

class RuleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        lifesync.DB_PATH=Path(self.temp.name)/'rules.db'
        lifesync.app.config.update(TESTING=True,SECRET_KEY='test')
        lifesync.init_db()
    def tearDown(self): self.temp.cleanup()
    def test_deadline_urgency_boundaries(self):
        with lifesync.app.app_context():
            self.assertEqual(lifesync.db().execute('SELECT COUNT(*) FROM store_items').fetchone()[0], 18)
        now=datetime(2026,12,28,12)
        for offset,expected in [(-1,'overdue'),(timedelta(hours=1),'critical'),(timedelta(days=2),'upcoming'),(timedelta(days=8),'safe')]:
            due=now+offset if isinstance(offset,timedelta) else now+timedelta(hours=offset)
            self.assertEqual(lifesync.deadline_urgency({'status':'Pending','due_at':due.isoformat()},now),expected)
        self.assertEqual(lifesync.deadline_urgency({'status':'Completed','due_at':now.isoformat()},now),'completed')
    def test_coin_award_once_after_three_done(self):
        with lifesync.app.app_context():
            conn=lifesync.db()
            cur=conn.execute("INSERT INTO users(name,email,password_hash,created_at) VALUES('A','a@example.edu','x',?)",(datetime.now().isoformat(),))
            uid=cur.lastrowid; today=datetime.now().date().isoformat()
            for i in range(3): conn.execute("INSERT INTO activities(user_id,title,date,start_time,end_time,category,is_done) VALUES(?,?,?,?,?,?,1)",(uid,str(i),today,'08:00','09:00','Academic'))
            lifesync.maybe_award_coin(uid,today); lifesync.maybe_award_coin(uid,today); conn.commit()
            self.assertEqual(conn.execute('SELECT COALESCE(SUM(amount),0) FROM coin_transactions WHERE user_id=?',(uid,)).fetchone()[0],1)
    def test_daily_progress_includes_overdue_and_due_today_deadlines(self):
        day=date(2027,1,10)
        with lifesync.app.app_context():
            conn=lifesync.db()
            cur=conn.execute(
                "INSERT INTO users(name,email,password_hash,created_at) VALUES('B','b@example.edu','x',?)",
                (datetime.now().isoformat(),)
            )
            uid=cur.lastrowid
            for title,done in [('Done activity',1),('Open activity',0)]:
                conn.execute(
                    "INSERT INTO activities(user_id,title,date,start_time,end_time,category,is_done) VALUES(?,?,?,?,?,?,?)",
                    (uid,title,day.isoformat(),'08:00','09:00','Academic',done)
                )
            for title,due,status in [
                ('Overdue task',day-timedelta(days=1),'Pending'),
                ('Due today task',day,'Completed'),
                ('Future task',day+timedelta(days=1),'Pending'),
            ]:
                conn.execute(
                    "INSERT INTO deadlines(user_id,title,category,priority,due_at,status) VALUES(?,?,?,?,?,?)",
                    (uid,title,'Assignment','Medium',due.isoformat()+'T12:00',status)
                )
            conn.commit()
            result=lifesync.daily_progress(uid,day)
            self.assertEqual(result,{'total':4,'completed':2,'percent':50})

if __name__=='__main__': unittest.main()
