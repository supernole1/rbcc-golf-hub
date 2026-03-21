# RBCC Golf Hub

A Flask web application for Rocky Bayou Country Club members. Provides tournament dashboards, live score scraping from GolfGenius, and (coming soon) wheel bet calculators and league standings.

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. Run locally

**Windows:**
```
run.bat
```

**Mac/Linux or manual:**
```bash
flask run --host=0.0.0.0 --port=5000
```

Then open http://localhost:5000 in your browser.

### 3. Scrape a tournament

1. Navigate to http://localhost:5000/tournaments/df2026
2. Click **"Scrape Data from GolfGenius"**
3. Wait for the scrape to complete (30–60 seconds)
4. The dashboard will reload with the latest data

Or POST directly:
```bash
curl -X POST http://localhost:5000/tournaments/df2026/scrape
```

### 4. Check status via JSON API

```
GET /tournaments/df2026/status
```

Returns:
```json
{
  "status": "complete",
  "scraped_at": "2026-03-20T14:00:00+00:00",
  "team_count": 16,
  "tournament_name": "Rocky Bayou Deep Freeze 2026",
  "source_url": "https://..."
}
```

## Adding a New Tournament

Edit `TOURNAMENTS` dict in `app.py`:

```python
TOURNAMENTS = {
    "mytournament": {
        "name": "My Tournament 2026",
        "ggid": "MYGG123",           # GolfGenius short ID from the URL
        "slug": "mytournament",
        "data_dir": "data/tournaments/mytournament",
        "rounds": [
            {"label": "R1", "format": "best_ball", "description": "Two Man Best Ball"},
        ],
        "archive_url": None,
    }
}
```

Then create the data directory:
```bash
mkdir -p data/tournaments/mytournament
```

## Docker

```bash
docker build -t rbcc-golf-hub .
docker run -p 8080:8080 rbcc-golf-hub
```

## Project Structure

```
rbcc-golf-hub/
├── app.py                          # Flask routes, config, template filters
├── requirements.txt
├── Dockerfile
├── run.bat                         # Windows launcher
├── scrapers/
│   └── tournament_scraper.py       # Playwright-based GolfGenius scraper
├── data/
│   └── tournaments/
│       └── df2026/
│           └── tournament_data.json  (created after first scrape)
├── templates/
│   ├── base.html                   # Bootstrap 5 base layout
│   ├── index.html                  # Home page with feature cards
│   └── tournaments/
│       ├── list.html               # Tournament list
│       └── dashboard.html          # Full tournament dashboard with tabs
└── static/
    └── css/
        └── style.css
```

## Tech Stack

- **Backend**: Python 3.11+, Flask 3.x
- **Scraping**: Playwright (Chromium, headless, stealth mode)
- **Frontend**: Bootstrap 5, DataTables.js, Chart.js 4.x
- **Deployment**: Gunicorn + Docker (optional)
