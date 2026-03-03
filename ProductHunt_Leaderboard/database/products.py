"""
database/products.py

All reads and writes against the 'products' table.

Responsibilities:
  - insert_product()        — called by main.py for each scraped product
  - get_products_by_date()  — called by main.py (for JSON export) and api/endpoints.py
  - get_all_tags()          — called by GET /tags
  - get_products_by_tag()   — called by GET /products?tag=X&limit=N
  - get_gtm_products()      — called by GET /products/gtm
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import func

from database.db import Product, ScrapingRun, get_session

logger = logging.getLogger(__name__)


def insert_product(product_dict: dict, run_id: int) -> None:
    """
    Inserts one product row into the 'products' table.

    Args:
        product_dict — a dict with all the product fields (name, tagline,
                       upvotes, claude_description, etc.). Keys must match
                       the column names on the Product ORM model.
        run_id       — the id of the ScrapingRun this product belongs to.
                       Links this product row to its parent run via the
                       run_id foreign key.

    Why accept a dict and a run_id separately?
    The scraper builds the product dict (PH data + Claude insights merged),
    but it doesn't know the run_id — main.py gets that from insert_scraping_run()
    and passes it in here. Keeping them separate makes each piece do one job.
    """
    with get_session() as session:
        product = Product(
            run_id=run_id,
            scraped_at=datetime.now(timezone.utc),
            # **product_dict unpacks the dictionary as keyword arguments.
            # e.g. {"name": "Acme", "upvotes": 120} becomes name="Acme", upvotes=120
            # This works because the dict keys match the Product column names exactly.
            **product_dict,
        )
        session.add(product)  # stage the new row; committed when the 'with' block exits cleanly

    logger.info("Inserted product: %s (run_id=%s)", product_dict.get("name"), run_id)


def get_products_by_date(date: str) -> list[dict]:
    """
    Returns all products for a given date as a list of plain Python dicts.

    Steps:
      1. Look up the scraping_run for the date to get its id.
      2. Fetch all products whose run_id matches.
      3. Convert each ORM object to a dict *inside* the session block.
      4. Return the list of dicts.

    Why return dicts instead of ORM objects?
    SQLAlchemy ORM objects are tied to the session that loaded them. Once the
    session closes (end of the 'with' block), the objects become "detached" and
    accessing their attributes raises a DetachedInstanceError. Returning plain
    dicts is safe — they're just Python objects with no database connection.

    Returns an empty list if no run exists for the given date.
    """
    with get_session() as session:
        # Step 1: find the run for this date
        run = session.query(ScrapingRun).filter_by(date_scraped=date).first()

        if run is None:
            logger.warning("get_products_by_date: no run found for date=%s", date)
            return []

        # Step 2: fetch all products belonging to this run
        products = session.query(Product).filter_by(run_id=run.id).all()

        # Step 3: convert ORM objects → dicts while the session is still open.
        # We list every field explicitly so the caller gets a predictable,
        # consistent shape regardless of which columns are null.
        return [
            {
                "name": p.name,
                "tagline": p.tagline,
                "product_hunt_url": p.product_hunt_url,
                "website_url": p.website_url,
                "logo_url": p.logo_url,
                "launch_year": p.launch_year,
                "upvotes": p.upvotes,
                "tags": p.tags,
                "scraped_at": p.scraped_at.isoformat() if p.scraped_at else None,
                "claude_description": p.claude_description,
                "sector": p.sector,
                "how_it_works": p.how_it_works,
                "industry": p.industry,
                "pricing": p.pricing,
                "uniqueness_factor": p.uniqueness_factor,
                "gtm_friendly": p.gtm_friendly,
                "gtm_use_case": p.gtm_use_case,
            }
            for p in products  # this is a list comprehension — a compact Python loop that builds a list
        ]


# ---------------------------------------------------------------------------
# New query functions used by the API layer
# ---------------------------------------------------------------------------

def _product_to_dict(p: Product) -> dict:
    """
    Converts a single Product ORM object into a plain Python dict.

    Why a helper function?
    Three different query functions (get_products_by_date, get_products_by_tag,
    get_gtm_products) all need to convert Product objects to dicts in exactly
    the same way. Extracting this into a helper avoids repeating the same
    20-line dict literal in every function — a principle called DRY
    (Don't Repeat Yourself).

    IMPORTANT: must be called while the SQLAlchemy session is still open.
    Once the session closes, accessing p.name (or any attribute) raises
    DetachedInstanceError.
    """
    return {
        "name": p.name,
        "tagline": p.tagline,
        "product_hunt_url": p.product_hunt_url,
        "website_url": p.website_url,
        "logo_url": p.logo_url,
        "launch_year": p.launch_year,
        "upvotes": p.upvotes,
        "tags": p.tags,
        "scraped_at": p.scraped_at.isoformat() if p.scraped_at else None,
        "claude_description": p.claude_description,
        "sector": p.sector,
        "how_it_works": p.how_it_works,
        "industry": p.industry,
        "pricing": p.pricing,
        "uniqueness_factor": p.uniqueness_factor,
        "gtm_friendly": p.gtm_friendly,
        "gtm_use_case": p.gtm_use_case,
    }


def get_all_tags() -> list[str]:
    """
    Returns a sorted list of all unique tags across every product in the DB.

    Each product's `tags` column is a comma-separated string like:
        "AI, Productivity, DevTools"

    To get all unique tags we:
      1. Fetch the tags column for every product row
      2. Split each string by comma → individual tag strings
      3. Strip whitespace from each tag
      4. Collect them all in a set (sets automatically remove duplicates)
      5. Return sorted alphabetically

    Returns an empty list if no products exist yet.
    """
    with get_session() as session:
        # Fetch only the tags column — no need to load all 18 fields per row.
        # .scalars() unwraps the result so we get plain strings, not Row objects.
        rows = session.query(Product.tags).filter(Product.tags.isnot(None)).all()

    # rows is a list of 1-tuples like [("AI, Productivity",), ("DevTools",), ...]
    # We unpack and split each one.
    all_tags: set[str] = set()
    for (tags_str,) in rows:          # unpack the 1-tuple to get the string
        for tag in tags_str.split(","):
            stripped = tag.strip()
            if stripped:              # skip empty strings from trailing commas
                all_tags.add(stripped)

    return sorted(all_tags)  # sort alphabetically for consistent output


def get_products_by_tag(tag: str, limit: int = 10) -> list[dict]:
    """
    Returns the top N products (by upvotes) whose tags include the given tag.

    The search is case-insensitive: searching for "ai" will match products
    tagged "AI", "Ai", or "ai".

    Args:
        tag   — the tag to filter by, e.g. "AI"
        limit — max number of products to return (default 10)

    Returns:
        A list of product dicts sorted by upvotes descending.
        Empty list if no matching products are found.

    How does the tag filter work?
    Tags are stored as comma-separated strings: "AI, Productivity, DevTools"
    We use SQLAlchemy's .ilike() (case-insensitive LIKE) to search for the
    tag anywhere in the string. The % wildcards mean "anything before or after".
    e.g. ilike("%AI%") matches "AI, Productivity" and "DevTools, AI"
    """
    with get_session() as session:
        products = (
            session.query(Product)
            # ilike is case-insensitive LIKE. The % wildcards match anything around the tag.
            .filter(Product.tags.ilike(f"%{tag}%"))
            # Order by upvotes descending — highest upvotes first.
            # desc() reverses the default ascending order.
            .order_by(Product.upvotes.desc())
            # Limit the number of results returned.
            .limit(limit)
            .all()
        )
        # Convert to dicts inside the session block (session still open here)
        return [_product_to_dict(p) for p in products]


def get_gtm_products() -> list[dict]:
    """
    Returns all products where gtm_friendly is True.

    'GTM friendly' means the product is useful in a go-to-market engineering
    workflow. This is determined by Claude during the scraping phase.

    Returns:
        A list of product dicts. Empty list if no GTM-friendly products exist.
    """
    with get_session() as session:
        products = (
            session.query(Product)
            # Filter to only rows where gtm_friendly column is True.
            # We use == True explicitly (not `is True`) because SQLAlchemy
            # translates == True into the correct SQL: WHERE gtm_friendly = 1
            .filter(Product.gtm_friendly == True)  # noqa: E712
            .all()
        )
        return [_product_to_dict(p) for p in products]
