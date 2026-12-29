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

    def test_authenticated_screens_render(self):
        self.client.get('/register')
        self.client.post('/register', data={'csrf_token': self.csrf(), 'name':'Render Student', 'email':'render@example.edu', 'password':'Strongpass1', 'confirm_password':'Strongpass1'})
        for path in ['/dashboard', '/radar', '/planner', '/goals', '/progress', '/reminders', '/settings', '/store', '/search?q=none']:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

if __name__ == '__main__':
    unittest.main()
