import tempfile
import unittest
from pathlib import Path

import app as lifesync

class LifeSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        lifesync.DB_PATH = Path(self.temp.name) / 'test.db'
        lifesync.app.config.update(TESTING=True, SECRET_KEY='test-secret')
        lifesync.init_db()
        self.client = lifesync.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def csrf(self):
        with self.client.session_transaction() as sess:
            return sess['csrf']

    def test_auth_csrf_and_private_routes(self):
        self.assertEqual(self.client.get('/login').status_code, 200)
        self.assertEqual(self.client.get('/register').status_code, 200)
        self.assertEqual(self.client.get('/dashboard').status_code, 302)
        self.client.get('/register')
        token = self.csrf()
        response = self.client.post('/register', data={'csrf_token':token,'name':'Test Student','email':'t@example.edu','password':'Strongpass1','confirm_password':'Strongpass1'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get('/dashboard').status_code, 200)
        self.assertEqual(self.client.post('/logout').status_code, 400)

    def test_deadline_creation_and_status_validation(self):
        self.client.get('/register')
        token=self.csrf()
        self.client.post('/register', data={'csrf_token':token,'name':'Test Student','email':'t@example.edu','password':'Strongpass1','confirm_password':'Strongpass1'})
        token=self.csrf()
        response=self.client.post('/actions/deadline-save',data={'csrf_token':token,'title':'Task','category':'Assignment','priority':'High','due_at':'2027-01-03T10:00','status':'Pending'})
        self.assertEqual(response.status_code,302)
        with lifesync.app.app_context():
            row=lifesync.db().execute('SELECT * FROM deadlines').fetchone()
            self.assertEqual(row['title'],'Task')
            self.assertEqual(lifesync.db().execute('SELECT COUNT(*) FROM reminders').fetchone()[0],1)

    def test_deadline_edit_replaces_its_default_reminder(self):
        self.client.get('/register')
        self.client.post('/register', data={
            'csrf_token': self.csrf(), 'name': 'Reminder Student',
            'email': 'reminder@example.edu', 'password': 'Strongpass1',
            'confirm_password': 'Strongpass1'
        })
        token = self.csrf()
        self.client.post('/actions/deadline-save', data={
            'csrf_token': token, 'title': 'First title', 'category': 'Exam',
            'priority': 'High', 'due_at': '2027-01-03T10:00', 'status': 'Pending'
        })
        with lifesync.app.app_context():
            deadline_id = lifesync.db().execute('SELECT id FROM deadlines').fetchone()['id']
        self.client.post('/actions/deadline-save', data={
            'csrf_token': token, 'id': str(deadline_id), 'title': 'Updated title',
            'category': 'Exam', 'priority': 'High', 'due_at': '2027-01-07T10:00',
            'status': 'Pending'
        })
        with lifesync.app.app_context():
            reminders = lifesync.db().execute(
                'SELECT title,remind_at FROM reminders WHERE deadline_id=?',
                (deadline_id,)
            ).fetchall()
            self.assertEqual(len(reminders), 1)
            self.assertEqual(reminders[0]['title'], 'Updated title is coming up')
            self.assertEqual(reminders[0]['remind_at'], '2027-01-07T08:00')

    def test_authenticated_screens_render(self):
        self.client.get('/register')
        self.client.post('/register', data={'csrf_token': self.csrf(), 'name':'Render Student', 'email':'render@example.edu', 'password':'Strongpass1', 'confirm_password':'Strongpass1'})
        for path in ['/dashboard', '/radar', '/planner', '/goals', '/progress', '/reminders', '/settings', '/store', '/collection', '/search?q=none']:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_collection_empty_state_and_search_scope(self):
        self.client.get('/register')
        self.client.post('/register', data={
            'csrf_token': self.csrf(), 'name': 'Search Student',
            'email': 'search@example.edu', 'password': 'Strongpass1',
            'confirm_password': 'Strongpass1'
        })
        response = self.client.get('/collection')
        self.assertIn(b'Your collection is waiting', response.data)
        with lifesync.app.app_context():
            uid = lifesync.db().execute(
                "SELECT id FROM users WHERE email=?",
                ("search@example.edu",)
            ).fetchone()['id']
            lifesync.db().execute(
                "INSERT INTO activities(user_id,title,date,start_time,end_time,category) VALUES(?,?,?,?,?,?)",
                (uid, 'Unique planner match', '2027-01-03', '10:00', '11:00', 'Academic')
            )
            lifesync.db().commit()
        response = self.client.get('/search?q=Unique&scope=planner')
        self.assertIn(b'Unique planner match', response.data)
        self.assertNotIn(b'Deadlines</h2>', response.data)

    def test_invalid_activity_date_does_not_create_record(self):
        self.client.get('/register')
        self.client.post('/register', data={
            'csrf_token': self.csrf(), 'name': 'Planner Student',
            'email': 'planner@example.edu', 'password': 'Strongpass1',
            'confirm_password': 'Strongpass1'
        })
        response = self.client.post('/actions/activity-save', data={
            'csrf_token': self.csrf(), 'title': 'Broken date', 'date': 'not-a-date',
            'start_time': '10:00', 'end_time': '11:00', 'category': 'Academic'
        })
        self.assertEqual(response.status_code, 302)
        with lifesync.app.app_context():
            self.assertEqual(lifesync.db().execute('SELECT COUNT(*) FROM activities').fetchone()[0], 0)

if __name__ == '__main__':
    unittest.main()
