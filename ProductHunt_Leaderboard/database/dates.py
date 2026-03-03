"""
database/dates.py

All reads and writes against the 'scraping_runs' table.

main.py uses these functions to:
  - Check whether a date has already been scraped (and whether it succeeded)
  - Record the result of a scraping run
  - Mark a run as failed if something goes wrong mid-scrape
  - Delete a failed run (and its products) so we can retry cleanly
"""

import logging
from datetime import datetime, timezone

from database.db import ScrapingRun, get_session

# Get a logger for this module. The name __name__ will be "database.dates",
# which helps identify where a log message came from when debugging.
logger = logging.getLogger(__name__)


def get_run_status(date: str) -> str | None:
    """
    Looks up the scraping_runs table for the given date and returns its status.

    Returns:
        "success"  — the date was scraped and everything worked
        "failed"   — the date was scraped but something went wrong
        None       — no record exists for this date at all

    Why return the raw status instead of a bool?
    Because main.py needs to distinguish between three cases, not just two:
    success → read from DB, failed → re-scrape, None → scrape for first time.
    """
    with get_session() as session:
        # Query the scraping_runs table for a row where date_scraped matches.
        # .first() returns the first matching row, or None if no row is found.
        run = session.query(ScrapingRun).filter_by(date_scraped=date).first()

        # We read run.status inside the 'with' block (while the session is still open).
        # If we returned 'run' itself and accessed .status outside, SQLAlchemy would
        # raise a DetachedInstanceError because the session is already closed.
        return run.status if run else None


def check_date_success(date: str) -> bool:
    """
    Returns True only if the given date has a completed, successful scraping run.

    This is the main check in main.py — if True, we skip scraping entirely
    and just read the products from the database.
    """
    return get_run_status(date) == "success"


def insert_scraping_run(date: str, count: int, status: str) -> int:
    """
    Inserts a new row into scraping_runs and returns the new row's id.

    Args:
        date   — the date being scraped, e.g. "2024-01-15"
        count  — number of products successfully scraped
        status — "success" or "failed"

    Returns:
        The auto-generated integer id of the new row.
        main.py passes this id to insert_product() so each product
        knows which run it belongs to.

    Why return the id?
    Because we need to link products to this run via the run_id foreign key.
    Without the id we can't create that link.
    """
    with get_session() as session:
        run = ScrapingRun(
            date_scraped=date,
            nb_products_scraped=count,
            status=status,
            created_at=datetime.now(timezone.utc),
        )
        session.add(run)  # stage the new row — not written to DB yet

        # flush() sends the INSERT to the database within this transaction,
        # which triggers the auto-increment and populates run.id —
        # but it does NOT commit (finalise) yet. This lets us read run.id
        # before the session closes.
        session.flush()

        logger.info("Inserted scraping_run for date=%s with status=%s (id=%s)", date, status, run.id)
        return run.id  # safe to read because we flushed above


def update_scraping_run_status(run_id: int, status: str, count: int | None = None) -> None:
    """
    Updates the status (and optionally the product count) of an existing run row.

    Used in two situations:
      1. A scrape fails mid-way — we call this to mark the run as "failed"
         so future runs know to retry rather than skip.
      2. A scrape succeeds — we update with the final product count and "success".

    Args:
        run_id — the id of the scraping_run row to update
        status — "success" or "failed"
        count  — optional; update nb_products_scraped if provided
    """
    with get_session() as session:
        # .get() fetches a row by its primary key — the most direct way to find one row.
        run = session.get(ScrapingRun, run_id)

        if run is None:
            # This would be a programming error — we should only update runs we just created.
            logger.warning("update_scraping_run_status: no run found with id=%s", run_id)
            return

        run.status = status
        if count is not None:
            run.nb_products_scraped = count

        # No explicit commit needed — get_session() commits automatically on clean exit.
        logger.info("Updated scraping_run id=%s → status=%s", run_id, status)


def delete_run_and_products(date: str) -> None:
    """
    Deletes the scraping_run row for the given date AND all its linked products.

    This is used when a previous run for a date has status "failed" and the user
    runs main.py again for the same date. We wipe the old partial data first,
    then scrape fresh.

    Why does deleting the run also delete the products?
    Because we defined cascade="all, delete-orphan" on the relationship in db.py.
    SQLAlchemy automatically issues DELETE statements for all Product rows whose
    run_id matches the run being deleted — we don't have to do it manually.
    """
    with get_session() as session:
        run = session.query(ScrapingRun).filter_by(date_scraped=date).first()

        if run is None:
            logger.warning("delete_run_and_products: no run found for date=%s", date)
            return

        session.delete(run)  # cascade will also delete all products for this run
        logger.info("Deleted scraping_run and all products for date=%s", date)
