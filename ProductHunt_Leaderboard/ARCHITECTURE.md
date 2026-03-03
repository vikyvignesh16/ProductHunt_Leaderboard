# Product Hunt Scraper — Architecture

## Project Goal

Scrape the Product Hunt daily leaderboard for a given date, enrich each product with Claude AI insights, store everything in a SQLite database, and expose the data via a FastAPI JSON API.

---

## High-Level Flow

```
python main.py --date 2024-01-15
        ↓
Check DB → does this date exist in scraping_runs?
   ├── YES → read products from DB → export {date}.json → done
   └── NO  → scrape PH leaderboard
                  ↓
             for each product:
               1. Scrape individual product page (PH data)
               2. Call Claude API for insights
               3. Merge into one dict
               4. Write single row to products table
                  ↓
             write scraping_run row (date, count, status)
                  ↓
             export {date}.json → done
```

---

## Folder Structure

```
ph-scraper/
│
├── main.py                  # Entry point — accepts --date, orchestrates the full flow
│
├── scraper/
│   ├── ph_linkbuilder.py    # Builds the PH leaderboard URL from a given date
│   ├── scrape_ph.py         # Scrapes leaderboard page + individual product pages
│   └── claude_insights.py   # Calls Claude API and returns insights as a dict
│
├── database/
│   ├── db.py                # SQLite connection, table creation, helper functions
│   ├── dates.py             # Checks if a date exists, writes scraping_run rows
│   └── products.py          # Reads and writes product rows
│
├── api/
│   └── endpoints.py         # FastAPI app and all API route definitions
│
├── outputs/
│   └── {date}.json          # JSON exports land here (e.g. 2024-01-15.json)
│
├── tests/
│   └── test_scraper.py      # pytest unit tests
│
├── requirements.txt         # Python dependencies (pinned versions)
├── README.md                # Project overview, setup, and run instructions
├── .env                     # API keys — never committed to git
├── .env.example             # Template showing required keys — committed to git
├── .cursorrules             # Project context for Cursor AI
├── ARCHITECTURE.md          # This file
└── .gitignore               # Excludes .env, *.db, outputs/
```

---

## File Responsibilities

### `main.py`
- Accepts `--date` argument from the terminal (format: `YYYY-MM-DD`)
- Validates the date format
- Calls `dates.py` to check if the date already exists in the DB
- If exists: calls `products.py` to fetch data and exports JSON
- If not exists: triggers the scraper, then exports JSON
- Acts as the orchestrator — it calls other modules but contains no business logic itself

### `scraper/ph_linkbuilder.py`
- Takes a date string as input
- Returns the correct Product Hunt leaderboard URL for that date
- Example output: `https://www.producthunt.com/leaderboard/daily/2024/1/15`

### `scraper/scrape_ph.py`
- Uses **Selenium** to load the leaderboard and product pages in a browser (headless), so JavaScript-rendered content is available. Then uses **BeautifulSoup** to parse the rendered HTML and extract fields.
- Fetches the leaderboard page and extracts the list of products
- For each product, visits the individual product page and scrapes:
  - Name, tagline, product_hunt_url, website_url, logo_url, launch_year, upvotes, tags
- Calls `claude_insights.py` for each product
- Returns a list of fully enriched product dicts

### `scraper/claude_insights.py`
- Accepts product data (name, tagline, website_url) as input
- Sends a structured prompt to the Claude API
- Returns a dict with exactly these fields:
  - `claude_description` — max 3 lines
  - `sector` — B2B / B2C / D2C / B2B2C / Other
  - `how_it_works` — what it does and what problem it solves
  - `industry` — target audience or ICP
  - `pricing` — pricing info or null if unavailable
  - `uniqueness_factor` — max 3 lines
  - `gtm_friendly` — true or false
  - `gtm_use_case` — explanation or null if gtm_friendly is false

### `database/db.py`
- Manages the SQLite connection
- Creates tables on first run if they don't exist
- Provides reusable helper functions (execute query, fetch rows, etc.)

### `database/dates.py`
- `check_date_exists(date)` → returns True/False
- `insert_scraping_run(date, count, status)` → writes a new run row

### `database/products.py`
- `insert_product(product_dict)` → writes one product row to the DB
- `get_products_by_date(date)` → returns all products for a given date

### `api/endpoints.py`
- FastAPI app with the following endpoints:
  - `GET /products?date=YYYY-MM-DD` — all products for a date as JSON
  - `GET /tags` — all unique tags across all products
  - `GET /products?tag=AI&limit=10` — top 10 products by upvotes for a tag
  - `GET /products/gtm` — all products where gtm_friendly is true

---

## Database Schema

### `scraping_runs`
| Column | Type | Description |
|---|---|---|
| id | INTEGER PK | Auto-increment |
| date_scraped | TEXT | Date in YYYY-MM-DD format |
| nb_products_scraped | INTEGER | Number of products successfully scraped |
| status | TEXT | "success" or "failed" |
| created_at | DATETIME | Timestamp of the run |

### `products`
| Column | Type | Description |
|---|---|---|
| id | INTEGER PK | Auto-increment |
| run_id | INTEGER FK | References scraping_runs.id |
| name | TEXT | Product name |
| tagline | TEXT | Short tagline from PH |
| product_hunt_url | TEXT | Link to the PH product page |
| website_url | TEXT | Link to the product's own website |
| logo_url | TEXT | URL of the product logo image |
| launch_year | INTEGER | Year the product launched on PH |
| upvotes | INTEGER | Number of upvotes on PH |
| tags | TEXT | Comma-separated tag list |
| scraped_at | DATETIME | When this row was written |
| claude_description | TEXT | Claude-generated description (max 3 lines) |
| sector | TEXT | B2B / B2C / D2C / B2B2C / Other |
| how_it_works | TEXT | Functionality and problem it solves |
| industry | TEXT | Target audience or ICP |
| pricing | TEXT | Pricing info (nullable) |
| uniqueness_factor | TEXT | What makes it stand out (max 3 lines) |
| gtm_friendly | BOOLEAN | True if GTM engineering relevant |
| gtm_use_case | TEXT | GTM use case explanation (nullable) |

---

## API contract and runtime

The API serves data that is already in the database. It does **not** trigger a scrape; scraping is done only via the CLI (`main.py --date`). This keeps the API fast and simple.

**How to run the server**

- From the project root (with dependencies and `.env` set up):  
  `uvicorn api.endpoints:app --reload --host 0.0.0.0 --port 8000`  
  Or: `python -m uvicorn api.endpoints:app --reload`
- `--reload` restarts the server when code changes (optional, for development). Omit for production.
- Default URL: `http://localhost:8000`. Docs (Swagger UI): `http://localhost:8000/docs`.

**Error responses**

- **400 Bad Request** — Invalid or missing query parameter (e.g. `date` not in `YYYY-MM-DD` format, or missing when required). Response body: JSON with a `detail` field describing the error (FastAPI default).
- **404 Not Found** — No data for the given date (e.g. `GET /products?date=2024-01-15` and that date has never been scraped). Response body: JSON with `detail` explaining that no products were found for that date.
- **500 Internal Server Error** — Unexpected server error (e.g. DB unavailable). Response body: JSON with `detail`; do not expose stack traces or secrets to the client.

Clients can rely on these status codes and on `detail` for human-readable messages.

**Read-only from DB**

- All endpoints read from the SQLite database only. To get data for a new date, the user must run `main.py --date YYYY-MM-DD` first; the API then returns that data when queried for the same date.

---

## Tech Stack

| Layer | Tool |
|---|---|
| Language | Python 3.11+ |
| Scraping | BeautifulSoup4 + requests + Selenium (browser automation for JS-rendered pages) |
| AI Insights | Anthropic Claude API |
| Database | SQLite via SQLAlchemy |
| API | FastAPI + Uvicorn |
| Testing | pytest |
| Code quality (optional) | Ruff (lint + format), mypy (type checking) |
| Env Management | python-dotenv |
| CLI | argparse |

---

## Testing

Tests give us confidence that each piece behaves as designed and that changes don’t break existing behaviour. The following is decided up front so the project has a clear testing strategy.

**Scope**

- **`ph_linkbuilder.py`** — unit tests: given a date string, assert the correct leaderboard URL is returned.
- **`database/dates.py` and `database/products.py`** — unit tests: check date existence, insert/fetch runs and products (using a test DB).
- **`api/endpoints.py`** — tests for each route: correct status codes and response shape for valid and invalid inputs.
- **`scraper/scrape_ph.py` and `scraper/claude_insights.py`** — tests use **mocks**: we fake HTTP requests and Claude API calls so tests never hit the real network or use API keys. We do not start a real browser for tests; scraping logic is tested with pre-saved HTML fixtures. This keeps tests fast and reliable.

**Mocks**

- HTTP (e.g. `requests.get`) and Selenium browser usage are not run against live Product Hunt; tests use saved HTML or mocked responses so no browser driver or network is needed.
- The Claude API call is mocked so tests return a fixed insights dict without calling Anthropic.
- This way we test our parsing and orchestration logic in isolation.

**Fixtures**

- Shared test data live in the test module or a small fixtures helper: sample HTML snippets, sample product dicts, and sample Claude API response shapes. Reusing these keeps tests consistent and readable.

**Test database**

- Tests use a separate database (e.g. in-memory SQLite or a file like `test_ph.db`) so the real scraper database is never modified. The test suite creates and tears down this DB (or uses a fresh one per run).

**How to run**

- From the project root: `pytest` or `pytest tests/`.
- Optional: `pytest --cov=. --cov-report=term-missing` to see which code is covered by tests.

---

## Environment Variables

See `.env.example` for the full list. Required:
- `ANTHROPIC_API_KEY` — for Claude insights
- `DB_PATH` — path to the SQLite file
- `OUTPUT_DIR` — where JSON exports are saved

---

## Configuration and startup

Config is loaded from the environment (e.g. via `python-dotenv` in `main.py` or a small `config.py`) before any scraping, DB access, or API calls. Invalid config causes an immediate exit with a clear message so the user can fix `.env` without waiting for a mid-run failure.

**Validation at startup**

- **When**: As soon as the app starts (e.g. at the top of `main.py` after loading `.env`, or in a dedicated `load_config()` that runs before orchestration).
- **What to check**:
  - `ANTHROPIC_API_KEY`: Present and non-empty (required for scraping; API can run without it if it only reads from DB).
  - `DB_PATH`: Non-empty; optionally check that the parent directory exists and is writable (or that we can create the file).
  - `OUTPUT_DIR`: Non-empty; optionally check that the path is writable or that we can create it (see Export format and output).
- **On failure**: Log or print a single, clear message listing which variable(s) are missing or invalid, and exit with a non-zero code. Do not proceed to scrape or open the DB.

**Defaults**

- If a variable is optional, document its default (e.g. `DB_PATH` defaulting to `./ph_scraper.db` if unset). For this project, all three (`ANTHROPIC_API_KEY`, `DB_PATH`, `OUTPUT_DIR`) are required and have no default; the app must not start without them. If we later add optional settings (e.g. log level, timeout seconds), document their defaults here.

---

## Dependencies and project setup

All Python dependencies are listed in `requirements.txt` at the project root. This allows anyone (or CI) to install the same versions with `pip install -r requirements.txt` and reproduce the environment.

**What goes in `requirements.txt`**

- **Runtime dependencies**: Everything the app needs to run: `requests`, `beautifulsoup4`, `selenium`, `anthropic`, `sqlalchemy`, `fastapi`, `uvicorn`, `python-dotenv`. No need to list standard-library modules (e.g. `argparse`, `logging`). A browser driver (e.g. ChromeDriver for Chrome, or GeckoDriver for Firefox) is required for Selenium; it can be installed via system package manager or a helper like `webdriver-manager`.
- **Version pinning**: Pin at least the major (and ideally minor) version for key libraries so updates don’t break the project unexpectedly. Example: `requests>=2.28,<3` or `requests==2.31.0`. Pin stricter for production, looser for local dev if preferred.
- **Dev dependencies**: Testing and quality tools (e.g. `pytest`, optionally `pytest-cov`) can live in the same `requirements.txt` with a comment, or in a separate `requirements-dev.txt` that includes the main file (e.g. `-r requirements.txt` plus `pytest`, `pytest-cov`). Document in the README how to install for development (e.g. `pip install -r requirements-dev.txt`).

**Creating the file**

- Run from a working env: `pip freeze > requirements.txt` for full pinning, or hand-maintain a short list with version ranges. Keep the file under version control so the team (and future you) use the same stack.

---

## Documentation (README)

The project root includes a `README.md` so anyone cloning the repo can get running quickly. It should cover:

- **Overview**: One or two sentences on what the project does (scrape Product Hunt daily leaderboard by date, enrich with Claude, store in SQLite, export JSON and serve via API).
- **One-time setup**: Create a virtual environment (e.g. `python -m venv venv`), activate it, install dependencies (`pip install -r requirements.txt`), copy `.env.example` to `.env`, fill in `ANTHROPIC_API_KEY`, `DB_PATH`, and `OUTPUT_DIR`. Mention the browser driver requirement for Selenium (e.g. ChromeDriver) if applicable.
- **Run the CLI**: `python main.py --date YYYY-MM-DD` — explain that the date is validated and that data is read from the DB if the date exists, or scraped and stored if not.
- **Run the API**: Command to start the server (e.g. `uvicorn api.endpoints:app --reload`), default URL, and link to interactive docs (`/docs`).
- **Run tests**: `pytest` or `pytest tests/` from the project root; optionally how to install dev dependencies and run with coverage.

Keeping the README up to date with these steps ensures the architecture is usable without reading this document first.

---

## Code quality and CI (optional)

To keep the codebase consistent and catch issues before they reach production, the project can use the following. All are optional; add them when the team is ready.

**Linting and formatting**

- **Ruff**: Linter and formatter in one tool; fast and opinionated. Use for style (e.g. line length, quotes) and common bugs (unused imports, undefined names). Run: `ruff check .` and `ruff format .`. Can be added to `requirements-dev.txt`.
- **Black**: Alternative formatter only; many teams use it for a single, consistent style. Run: `black .`. If using Ruff for formatting, Black is redundant; pick one.
- **Recommendation**: Use Ruff for both lint and format; document the commands in the README (e.g. “Before committing, run `ruff check .` and `ruff format .`”).

**Type checking**

- **mypy**: Checks that type hints are correct and finds type-related bugs. Run: `mypy .` or `mypy main.py scraper/ database/ api/`. Add `mypy` to dev dependencies. Start with a loose config (e.g. ignore missing imports); tighten over time.

**CI (continuous integration)**

- If the repo is on GitHub (or similar), add a workflow that runs on every push (and optionally on PRs): run tests (`pytest`), then optionally lint and format (`ruff check .`, `ruff format --check .`) and type-check (`mypy .`). Example: GitHub Actions with a single job that sets up Python, installs deps (including dev), and runs these commands. This keeps the main branch green and prevents broken or unformatted code from being merged.
- If the project is solo or not yet on CI, this can be skipped; the README can still mention running lint/format/type-check locally before pushing.

---

## Error Handling Strategy

Errors are handled in layers: invalid input and config first (fail fast), then per-step failures (log and continue or abort), and finally re-run behaviour so the system stays predictable.

**CLI input (`--date`)**

- **Format**: Must be `YYYY-MM-DD`. If not, print a clear message (e.g. "Date must be YYYY-MM-DD") and exit with a non-zero code.
- **Valid range**: Reject future dates (no scraping for dates that haven’t happened). Optionally reject dates before Product Hunt’s launch or a chosen cutoff (e.g. before 2020) to avoid meaningless runs.
- **Behaviour**: On validation failure, do not connect to the DB or network; exit immediately so the user can fix the argument.

**Environment and configuration (startup)**

- Before doing any work, check that required env vars are set and usable: `ANTHROPIC_API_KEY` (non-empty), `DB_PATH`, `OUTPUT_DIR`.
- If any are missing or invalid (e.g. empty string, or `OUTPUT_DIR` is a path we cannot write to), print a clear message listing what’s wrong and exit. This avoids failing halfway through a scrape because the API key was missing.

**Database**

- If the DB file cannot be created or opened (e.g. path is read-only, disk full, permission denied), log the error and exit. Do not retry indefinitely; fail fast so the user can fix the path or permissions.
- If a query fails during a run (e.g. disk full while inserting), treat it as a run failure: update the scraping_run row with status "failed" if possible, then exit.

**Export (writing `outputs/{date}.json`)**

- If `OUTPUT_DIR` does not exist, create it (e.g. `os.makedirs(OUTPUT_DIR, exist_ok=True)`). If creation fails (e.g. permission denied), log and exit.
- If the file write fails (e.g. disk full), log the error and exit; the run may have succeeded in the DB but the user will see the failure when the export step fails.

**Scraping (HTTP and Product Hunt)**

- **Timeouts**: Set a timeout on every HTTP request (e.g. 15–30 seconds) so a hung request doesn’t block the process forever.
- **Retries**: On transient failures (e.g. 5xx, connection error, timeout), retry a small number of times (e.g. 2–3) with a short backoff (e.g. 2–5 seconds). After that, treat the product as failed: log, skip, continue.
- **Client errors**: On 403/429 (rate limit), log and either back off and retry once or skip that product and continue, depending on how strict we want to be. Do not retry 4xx indefinitely.
- **User-Agent**: Use a polite, identifiable User-Agent so Product Hunt can contact us if needed; avoid looking like a bot.

**Per-product and run-level (existing behaviour)**

- If an individual product page fails to scrape (after retries) → log the error, skip the product, continue with the rest.
- If Claude API fails for a product → store the PH data with null Claude fields, log the failure, continue.
- If the entire scraping run fails (e.g. leaderboard page unreachable, or too many consecutive failures) → update the scraping_run row with status "failed".
- All errors are logged with context (which product, which step, and the exception or message).

**Re-run and idempotency (same date twice)**

- If the user runs `main.py --date 2024-01-15` and the date **already exists** in `scraping_runs` with status "success", we do not re-scrape; we read from the DB and export JSON (current behaviour).
- If the previous run for that date **failed** (status "failed") or was partial: document the chosen behaviour in code and here — e.g. "Re-run overwrites: we delete any existing run and products for that date and scrape again" or "Re-run skips: we do not overwrite; user must delete the failed run manually first." Pick one and stick to it so re-runs are predictable.

---

## Scraping robustness

We scrape in a polite, predictable way so we don’t overload Product Hunt and we handle failures and rate limits without crashing. The details below apply to both the leaderboard page and each product page (Selenium or requests).

**Rate limiting and politeness**

- **Delay between requests**: After each page load (leaderboard, then each product page), wait a fixed delay (e.g. 1–2 seconds) before the next request. This reduces the chance of hitting rate limits and avoids looking like an aggressive bot.
- **One page at a time**: Do not open many tabs or parallel requests to Product Hunt; process products sequentially (or with a very small concurrency if we introduce it later, with proportional delays).

**User-Agent**

- Set a **polite, identifiable User-Agent** on all requests (and on the Selenium browser if applicable). Include a project or app name and a way to be contacted (e.g. a URL or email) so Product Hunt can reach us if needed. Avoid default library User-Agents that look like bots.

**Timeouts**

- **Page load**: For Selenium, set a page load timeout (e.g. 15–30 seconds) so a stuck page doesn’t block the run. For `requests`, set a timeout on every HTTP call. When the timeout is hit, treat it as a failure and apply the retry/backoff behaviour described in Error Handling Strategy.

**Handling 403 and 429**

- **403 Forbidden**: Often means the server is blocking the request (e.g. bot detection). Log, optionally wait longer (e.g. 30–60 seconds) and retry once; if it fails again, skip that product and continue.
- **429 Too Many Requests**: Rate limit. Wait for the time suggested in the response headers (e.g. `Retry-After`) or a sensible backoff (e.g. 30–60 seconds), then retry once. If we still get 429, skip that product and continue. Do not retry 4xx repeatedly without backoff.

**JS-rendered content**

- Product Hunt’s leaderboard and product pages are assumed to rely on JavaScript for content. We use **Selenium** (headless browser) to load the page and let JS run, then parse the rendered HTML with BeautifulSoup. If a page structure changes or requires more interaction (e.g. scroll, click), the scraper may need to be updated; the architecture stays the same (Selenium for loading, BeautifulSoup for parsing).

---

## Export format and output

After a successful run (or when reading from the DB for an existing date), the pipeline writes one JSON file per date under `OUTPUT_DIR` (e.g. `outputs/2024-01-15.json`). This section defines the file shape and directory behaviour.

**JSON structure of `{date}.json`**

- **Top-level**: A single JSON object with two keys:
  - `date` (string): The run date in `YYYY-MM-DD` format.
  - `products` (array): List of product objects for that date, in the same order as returned from the DB (e.g. by upvotes or insertion order).
- **Product objects**: Each element in `products` is an object whose keys match the product fields we store and expose. Include at least: `name`, `tagline`, `product_hunt_url`, `website_url`, `logo_url`, `launch_year`, `upvotes`, `tags`, `claude_description`, `sector`, `how_it_works`, `industry`, `pricing`, `uniqueness_factor`, `gtm_friendly`, `gtm_use_case`. Use the same key names as in the database schema (snake_case). Omit or set to `null` any missing or null values so that API and CLI consumers see a consistent shape.
- **Encoding**: UTF-8. Optionally pretty-print (indented) for readability during development; minified is fine for production.

**Directory**

- If `OUTPUT_DIR` does not exist when we are about to write the file, create it (e.g. `os.makedirs(OUTPUT_DIR, exist_ok=True)`). If creation fails (e.g. permission denied), log and exit; see Error Handling Strategy.

---

## Logging

We use Python’s `logging` module instead of `print` so that messages have a level, a consistent format, and can be sent to the console and optionally to a file. This makes it easier to filter noise (e.g. only errors) and to debug later.

**Mechanism**

- Use the standard `logging` module. Configure it once (e.g. in `main.py` or a small `config.py`) and use `logger.info()`, `logger.warning()`, `logger.error()` (and optionally `logger.debug()`) throughout the codebase.
- Do not use `print()` for operational messages or errors; use the logger so all output is level-based and consistent.

**Levels**

- **DEBUG**: Detailed information for development (e.g. “Fetching product page X”, “Claude response received”). Typically disabled or only enabled when troubleshooting.
- **INFO**: Normal progress (e.g. “Date found in DB, exporting”, “Scraped 5/20 products”, “Export saved to outputs/2024-01-15.json”).
- **WARNING**: Recoverable issues (e.g. “Product page returned 429, skipping after retries”, “Claude API timeout for product X, storing with null insights”).
- **ERROR**: Failures that affect the run or a product (e.g. “Failed to connect to DB”, “Leaderboard page unreachable”). Include exception type and message where relevant.

**Format and content**

- Use a simple format that includes at least: timestamp, level, and message (e.g. `%(asctime)s - %(levelname)s - %(message)s`). Optionally include module name (`%(name)s`) for clarity.
- When logging product-related failures, include enough context to reproduce: product name or URL, step (e.g. “scrape page”, “Claude insights”), and the error or status code. Do not log API keys or secrets.

**Destinations**

- **Console**: By default, log to stderr (or stdout) so the user sees progress and errors when running the CLI.
- **File** (optional): If desired, also write logs to a file (e.g. `outputs/ph_scraper.log` or `logs/ph_scraper.log`). Rotate or truncate as needed to avoid unbounded growth. If not needed for this project, console-only is fine.
