# LifeSync

LifeSync is a student-life organizer built with Flask, SQLite, Jinja templates, Tailwind CDN, Chart.js, and vanilla JavaScript.

## Setup

1. Use Python 3.10 or later.
2. In the project folder, create and activate a virtual environment.
3. Install dependencies with `pip install -r requirements.txt`.
4. (Optional) Seed the demo account and virtual store: `python seed.py`.
5. Start the server: `python app.py` and open http://127.0.0.1:5000.

For production, set a unique `SECRET_KEY`, set `FLASK_DEBUG=0`, use HTTPS, and back up the SQLite database. The default development key is not suitable for deployment.

## Demo account

- Email: `demo@lifesync.test`
- Password: `LifeSync2026`
- The demo profile is older than 30 days and begins with 30 virtual coins.

The seed command recreates the demo user and related records. Store catalog seeding is idempotent and provides six virtual items for each store category.

## Features

- Private, session-authenticated student accounts with hashed passwords and CSRF-checked forms.
- Deadline urgency, planner, goals and milestones, analytics, reminders, profile settings, coin rewards and virtual store/collection.
- Daily planner coin reward requires at least three activities and all of today's activities completed; duplicate daily awards are prevented.
- Browsing the store is immediate; purchases open 30 days after account creation. Purchases are checked and debited atomically on the server.

All store items are virtual. There is no real money, payment, or delivery.
