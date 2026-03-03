"""
main.py

The entry point and orchestrator for the Product Hunt Scraper.

This file's only job is to:
  1. Set up logging and validate config/date (fail fast if anything is wrong)
  2. Decide which path to take based on whether the date exists in the DB
  3. Call the right modules to do the actual work (scraping, DB writes)
  4. Export the result to JSON

There is NO scraping logic, NO SQL, and NO HTML parsing here.
Each of those concerns lives in its own module.

Usage:
    python main.py --date 2024-01-15
"""

# ---------------------------------------------------------------------------
# Section 1 — Imports and logging setup
# ---------------------------------------------------------------------------

import argparse          # standard library: parses command-line arguments (--date)
import json              # standard library: reads and writes JSON files
import logging           # standard library: structured log messages (replaces print)
import os                # standard library: reads env vars, file paths, makes directories
import sys               # standard library: sys.exit() to terminate with an error code
from datetime import datetime  # standard library: parse and compare dates

from dotenv import load_dotenv  # third-party: loads .env file into os.environ

# Our own modules — each handles one layer of the application
from database.db import init_db
from database.dates import (
    delete_run_and_products,
    get_run_status,
    insert_scraping_run,
    update_scraping_run_status,
)
from database.products import get_products_by_date, insert_product
from scraper.scrape_ph import scrape_leaderboard

# ---------------------------------------------------------------------------
# Logging configuration — done ONCE here, never in other modules.
#
# Why only here?
# Every other module calls logging.getLogger(__name__) to get its own logger,
# but none of them configure how logging works. That's this file's job.
# basicConfig sets the format and minimum level for the entire application.
#
# Format explanation:
#   %(asctime)s   → timestamp, e.g. "2024-01-15 10:30:45,123"
#   %(levelname)s → INFO / WARNING / ERROR / DEBUG
#   %(message)s   → the actual log message
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Section 2 — Config validation
# ---------------------------------------------------------------------------

def load_config() -> None:
    """
    Loads environment variables from .env and validates that all three
    required variables are present and non-empty.

    Exits immediately (sys.exit(1)) if anything is missing — we never
    proceed to scrape or touch the DB with an incomplete config.

    Why call load_dotenv() here?
    Without it, os.getenv() would only see variables already set in the
    shell. load_dotenv() reads the .env file and injects each KEY=value
    pair into the process environment, making them available to os.getenv().

    This must be called before any module reads DB_PATH, OUTPUT_DIR, or
    ANTHROPIC_API_KEY.
    """
    load_dotenv()  # inject .env variables into os.environ

    required_vars = ["ANTHROPIC_API_KEY", "DB_PATH", "OUTPUT_DIR"]

    # List comprehension: build a list of only the variable names that are missing.
    # os.getenv(v) returns None if the variable isn't set, or "" if it's set to empty.
    # `not os.getenv(v)` is True for both None and "" — so we catch both cases.
    missing = [v for v in required_vars if not os.getenv(v)]

    if missing:
        # Tell the user exactly which variables are missing, then stop.
        logger.error(
            "Missing required environment variables: %s. "
            "Copy .env.example to .env and fill in the values.",
            ", ".join(missing),
        )
        sys.exit(1)

    logger.info("Config loaded successfully.")


# ---------------------------------------------------------------------------
# Section 3 — Date validation
# ---------------------------------------------------------------------------

def validate_date(date: str) -> None:
    """
    Validates the --date argument before touching the DB or network.

    Two checks:
      1. Format must be YYYY-MM-DD (e.g. "2024-01-15")
      2. Date must not be in the future (can't scrape a leaderboard that
         doesn't exist yet)

    Exits immediately on failure — no DB connection, no network call.

    Args:
        date: The raw string passed as --date from the command line.
    """
    # --- Check 1: format ---
    try:
        # datetime.strptime parses a string using a format pattern.
        # %Y = 4-digit year, %m = 2-digit month, %d = 2-digit day
        # Raises ValueError if the string doesn't match the pattern.
        parsed = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        logger.error(
            "Invalid date format: '%s'. Please use YYYY-MM-DD (e.g. 2024-01-15).",
            date,
        )
        sys.exit(1)

    # --- Check 2: not in the future ---
    # .date() strips the time component so we compare dates only (not times).
    # datetime.now().date() is today's date.
    if parsed.date() > datetime.now().date():
        logger.error(
            "Date '%s' is in the future. Cannot scrape a leaderboard that doesn't exist yet.",
            date,
        )
        sys.exit(1)

    logger.info("Date validated: %s", date)


# ---------------------------------------------------------------------------
# Section 4 — JSON export
# ---------------------------------------------------------------------------

def export_json(date: str, products: list[dict]) -> str:
    """
    Writes the products for a given date to a JSON file under OUTPUT_DIR.

    Output file: {OUTPUT_DIR}/{date}.json
    JSON structure:
        {
            "date": "2024-01-15",
            "products": [ { ...product fields... }, ... ]
        }

    Args:
        date     — the date string in YYYY-MM-DD format
        products — list of product dicts (from DB or from scraper)

    Returns:
        The full path to the written file (so main() can log it).

    Why os.makedirs with exist_ok=True?
    If OUTPUT_DIR doesn't exist yet, we create it automatically.
    exist_ok=True means "don't raise an error if it already exists".
    Without this flag, re-running the script would crash on the second run
    because the directory is already there.
    """
    output_dir = os.getenv("OUTPUT_DIR")

    # Create the output directory if it doesn't exist yet.
    # exist_ok=True means this is safe to call even if it already exists.
    os.makedirs(output_dir, exist_ok=True)

    # Build the output file path: e.g. "./outputs/2024-01-15.json"
    # os.path.join handles OS-specific path separators (/ on Mac/Linux, \ on Windows)
    output_path = os.path.join(output_dir, f"{date}.json")

    data = {
        "date": date,
        "products": products,
    }

    # Open the file for writing. The 'with' statement ensures the file is
    # properly closed even if an exception occurs during writing.
    # encoding="utf-8" handles non-English characters in product names.
    with open(output_path, "w", encoding="utf-8") as f:
        # json.dump writes the Python dict to the file as JSON.
        # indent=2   → pretty-prints with 2-space indentation (readable)
        # ensure_ascii=False → writes non-ASCII chars as-is (e.g. "café" not "\u00e9")
        json.dump(data, f, indent=2, ensure_ascii=False)

    logger.info("Exported %d products → %s", len(products), output_path)
    return output_path


# ---------------------------------------------------------------------------
# Section 5 — Scrape and save
# ---------------------------------------------------------------------------

def run_scrape(date: str) -> list[dict]:
    """
    Runs the full scraping pipeline for a given date and saves the results
    to the database.

    Flow:
        1. Scrape the leaderboard (all browser + Claude work happens here)
        2. Insert a scraping_run row with status="pending"
        3. Insert each product row linked to that run
        4. Update the run status to "success"

        On any failure in steps 2–4:
        5. Update the run status to "failed"
        6. Re-raise the exception so main() can exit cleanly

    Why "pending" first, then update to "success"?
    If the program crashes between step 2 and step 4, the run stays as
    "pending" (or we update it to "failed" in the except block). The next
    time the user runs the same date, get_run_status() won't return "success",
    so it won't serve incomplete data. It's a safety net.

    Why scrape BEFORE inserting the run row?
    Because we want the run row to reflect reality. If the scrape itself
    fails completely (e.g. leaderboard unreachable), we don't create a run
    row at all — that's cleaner than creating a "failed" row for a run that
    never really started.

    Args:
        date: date string in YYYY-MM-DD format

    Returns:
        The list of product dicts that were successfully scraped and saved.

    Raises:
        Exception if scrape_leaderboard() fails (leaderboard unreachable),
        or if the DB writes fail after the scrape. main() catches this.
    """
    logger.info("Starting scraping pipeline for date=%s", date)

    # --- Step 1: Scrape ---
    # This does all the heavy lifting: loads PH pages with Selenium,
    # parses HTML with BeautifulSoup, and calls Claude for each product.
    # If the leaderboard page itself is unreachable, this raises an exception
    # which propagates up to main() — we don't insert any DB rows.
    products = scrape_leaderboard(date)

    logger.info("Scrape complete. %d products found. Saving to DB...", len(products))

    # --- Steps 2–4: Save to DB ---
    # We need run_id before inserting products (products FK → scraping_runs).
    # We start with status="pending" and count=0, then update at the end.
    run_id = insert_scraping_run(date, count=0, status="pending")

    try:
        # Insert each product row. insert_product() links it to this run via run_id.
        for product in products:
            insert_product(product, run_id)

        # All products saved successfully — mark the run as done.
        update_scraping_run_status(run_id, status="success", count=len(products))
        logger.info("All %d products saved. Run id=%d marked as success.", len(products), run_id)

    except Exception as e:
        # Something went wrong during DB writes.
        # Mark the run as failed so the next invocation knows to retry.
        logger.error("DB write failed for run id=%d: %s — marking run as failed.", run_id, e)
        update_scraping_run_status(run_id, status="failed")
        raise  # re-raise so main() can exit with code 1

    return products


# ---------------------------------------------------------------------------
# Section 6 — Argument parser
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    """
    Defines and parses the command-line arguments for this script.

    Returns an argparse.Namespace object. Access arguments as attributes:
        args = parse_args()
        args.date  →  the string passed as --date

    Why argparse?
    argparse is Python's standard library for CLI argument parsing. It
    automatically generates a --help message and handles missing required
    arguments with a clear error. We don't need to parse sys.argv manually.
    """
    parser = argparse.ArgumentParser(
        description="Scrape the Product Hunt daily leaderboard for a given date."
    )
    # add_argument defines one CLI flag.
    # "--date"       → the flag name (user types --date 2024-01-15)
    # required=True  → the script exits with an error if --date is omitted
    # help           → shown when the user runs: python main.py --help
    parser.add_argument(
        "--date",
        required=True,
        help="Date to scrape in YYYY-MM-DD format, e.g. 2024-01-15",
    )
    return parser.parse_args()


# ---------------------------------------------------------------------------
# Section 7 — Main function
# ---------------------------------------------------------------------------

def main() -> None:
    """
    The main orchestrator. Calls every other function in the right order.

    Decision logic after setup:
        status == "success" → products already in DB → read + export (no scrape)
        status == "failed"  → previous run broke → clean up + re-scrape + export
        status == None      → first time for this date → scrape + export
    """

    # 1. Parse the --date argument from the command line
    args = parse_args()
    date = args.date

    # 2. Validate the date BEFORE loading config or touching the DB.
    #    If the date is wrong, we exit immediately — no wasted work.
    validate_date(date)

    # 3. Load and validate environment variables from .env.
    #    sys.exit(1) inside load_config() if any are missing.
    load_config()

    # 4. Create the DB tables if they don't exist yet.
    #    Safe to call on every startup — it's a no-op if tables already exist.
    init_db()
    logger.info("Database initialised.")

    # 5. Check whether we've scraped this date before (and how it went).
    #    Returns "success", "failed", or None.
    status = get_run_status(date)

    if status == "success":
        # This date was scraped successfully before.
        # Read the existing data from the DB — no need to scrape again.
        logger.info("Date %s already scraped successfully. Reading from DB...", date)
        products = get_products_by_date(date)

    elif status == "failed":
        # A previous scrape for this date started but broke partway through.
        # Delete the incomplete data and start fresh.
        logger.info(
            "Previous run for %s failed. Cleaning up and re-scraping...", date
        )
        delete_run_and_products(date)  # wipe the broken run and its partial products
        products = run_scrape(date)    # scrape again from scratch

    else:
        # status is None — this date has never been scraped.
        logger.info("No data found for %s. Starting fresh scrape...", date)
        products = run_scrape(date)

    # 6. Export to JSON regardless of which path we took above.
    output_path = export_json(date, products)

    logger.info(
        "Done. %d products exported to %s",
        len(products),
        output_path,
    )


# ---------------------------------------------------------------------------
# Section 8 — Entry point guard
# ---------------------------------------------------------------------------

# Why if __name__ == "__main__"?
#
# Python sets __name__ to "__main__" when a file is *run directly*
# (e.g. python main.py --date 2024-01-15).
# When a file is *imported* by another file (e.g. a test importing main.py),
# __name__ is set to the module name ("main") instead.
#
# This guard means: only call main() when the file is run directly.
# Without it, importing main.py from a test would immediately start scraping.
if __name__ == "__main__":
    main()
