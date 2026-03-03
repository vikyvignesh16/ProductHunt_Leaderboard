# Product Hunt Scraper

Scrapes the Product Hunt daily leaderboard for a given date, enriches each product with Claude AI insights, stores everything in a SQLite database, and exposes the data via a FastAPI JSON API.

---

## One-time setup

**1. Create and activate a virtual environment**

```bash
python -m venv .venv
source .venv/bin/activate   # macOS / Linux
# .venv\Scripts\activate    # Windows
```

**2. Install dependencies**

```bash
# Runtime only
pip install -r requirements.txt

# Runtime + dev tools (pytest, ruff, mypy)
pip install -r requirements-dev.txt
```

**3. Configure environment variables**

```bash
cp .env.example .env
```

Open `.env` and fill in your real values:

| Variable | Description |
|---|---|
| `ANTHROPIC_API_KEY` | Your Anthropic API key — get one at [console.anthropic.com](https://console.anthropic.com) |
| `DB_PATH` | Path to the SQLite file, e.g. `./database/ph_scraper.db` |
| `OUTPUT_DIR` | Where JSON exports are saved, e.g. `./outputs` |

**4. ChromeDriver (required for Selenium)**

Selenium drives a headless Chrome browser to load Product Hunt pages (which are JavaScript-rendered). The `webdriver-manager` package handles downloading the correct ChromeDriver automatically — no manual setup needed as long as Chrome is installed on your machine.

---

## Run the CLI

Scrape the Product Hunt leaderboard for a specific date:

```bash
python main.py --date 2024-01-15
```

- The date must be in `YYYY-MM-DD` format and cannot be in the future.
- If the date has already been scraped successfully, the data is read from the database and exported — no re-scrape occurs.
- If a previous scrape for that date failed, it will be retried from scratch.
- Output is saved to `outputs/2024-01-15.json`.

---

## Run the API

Start the local API server:

```bash
uvicorn api.endpoints:app --reload --host 0.0.0.0 --port 8000
```

The API is **read-only** — it serves data already in the database. To get data for a new date, run the CLI first.

**Available endpoints**

| Method | Endpoint | Description |
|---|---|---|
| GET | `/products?date=YYYY-MM-DD` | All products for a given date |
| GET | `/tags` | All unique tags across all products |
| GET | `/products?tag=AI&limit=10` | Top N products by upvotes for a tag |
| GET | `/products/gtm` | All products where `gtm_friendly` is true |

Interactive docs (Swagger UI): [http://localhost:8000/docs](http://localhost:8000/docs)

---

## Run tests

```bash
# Run all tests
pytest

# Run with coverage report
pytest --cov=. --cov-report=term-missing
```

Tests never hit the real Product Hunt website or the Anthropic API — all network calls are mocked.

---

## Code quality

Run these before committing:

```bash
ruff check .        # lint — catches unused imports, undefined names, etc.
ruff format .       # format — enforces consistent style
mypy main.py scraper/ database/ api/   # type checking
```

---

## Project structure

```
ph-scraper/
├── main.py                  # Entry point — CLI, orchestrates full flow
├── scraper/
│   ├── ph_linkbuilder.py    # Builds PH leaderboard URL from a date
│   ├── scrape_ph.py         # Scrapes PH pages (Selenium + BeautifulSoup)
│   └── claude_insights.py   # Calls Claude API, returns insights dict
├── database/
│   ├── db.py                # SQLite connection + table creation
│   ├── dates.py             # Checks date existence, writes scraping_runs
│   └── products.py          # Reads/writes product rows
├── api/
│   └── endpoints.py         # FastAPI routes (read-only)
├── outputs/                 # JSON exports land here
├── tests/
│   └── test_scraper.py      # pytest tests
├── requirements.txt
├── requirements-dev.txt
├── .env.example             # Copy to .env and fill in your keys
└── ARCHITECTURE.md          # Full architecture reference
```
