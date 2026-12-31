# LifeSync

LifeSync is a student-life organizer built with Flask, SQLite, Jinja templates, Tailwind, Chart.js (`4.4.1`), Lucide icons (`0.468.0`), `canvas-confetti` (`1.9.3`), and vanilla JavaScript.

## Local Setup

1. Use Python 3.10 or later.
2. Create and activate a virtual environment:
   ```bash
   python -m venv .venv
   # Windows PowerShell: .venv\Scripts\Activate.ps1
   # macOS/Linux: source .venv/bin/activate
   ```
3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   # For running pytest locally:
   pip install -r requirements-dev.txt
   ```
4. (Optional, local dev only) Seed the demo account and virtual store:
   ```bash
   python seed.py
   ```
   - Demo email: `demo@lifesync.test`
   - Demo password: `LifeSync2026`
   - The demo account is older than 30 days and starts with 30 virtual coins.
   - `seed.py` refuses to run when `LIFESYNC_ENV=production` or `FLASK_ENV=production`.
5. Start the development server:
   ```bash
   python app.py
   ```
   Open http://127.0.0.1:5000.

## Production Deployment

1. **Environment variables** — copy `.env.example` to `.env` (never commit `.env`) or set these in your hosting platform:
   - `LIFESYNC_ENV=production`
   - `FLASK_DEBUG=0`
   - `SECRET_KEY=<64-char random hex>` (`python -c "import secrets; print(secrets.token_hex(32))"`)
   - `LIFESYNC_DB=/data/lifesync.db` (must point to **persistent storage**, not ephemeral container disk)
   - `LIFESYNC_TZ=Asia/Kolkata` (defaults to IST so day rollovers match India)
   - `SESSION_COOKIE_SECURE=1` (HTTPS required)
   - `TRUST_PROXY=1` (when behind Render, Railway, Fly, Nginx, or Caddy)
2. **WSGI server** — do **not** use `python app.py` in production. Run with Gunicorn:
   ```bash
   gunicorn -c gunicorn.conf.py app:app
   ```
   (`Procfile` is included for platforms that auto-detect it.)
3. **HTTPS & Health Check** — terminate TLS at your reverse proxy / host (HSTS is enabled automatically when `SESSION_COOKIE_SECURE=1`). Point uptime/health checks at `GET /health`.
4. **Database backups** — schedule a daily cron job using the online backup script (safe while Gunicorn is running):
   ```bash
   LIFESYNC_DB=/data/lifesync.db BACKUP_DIR=/data/backups BACKUP_KEEP=14 python backup_db.py
   ```
5. **No demo accounts on live sites** — do not run `seed.py` in production. Store catalog items seed automatically and idempotently on startup.
6. **Before scaling to high traffic** — consider replacing the Tailwind Play CDN in `templates/base.html` with a prebuilt CSS bundle (`tailwindcss -i input.css -o static/css/app.css --minify`) and migrating from SQLite to PostgreSQL if you need multi-instance horizontal scaling.

## Running Tests

```bash
# With stdlib unittest:
python -m unittest discover -s tests -v
# Or with pytest (after installing requirements-dev.txt):
pytest -v
```

All store items are virtual rewards. There is no real money, payment, or delivery.
