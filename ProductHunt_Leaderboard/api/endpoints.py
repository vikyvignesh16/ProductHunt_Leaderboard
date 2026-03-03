"""
api/endpoints.py

The FastAPI application and all route definitions.

This file's only job is HTTP concerns:
  - Parse and validate incoming query parameters
  - Call the right database functions
  - Return the correct response shape
  - Raise the correct HTTP error when something is wrong

There is NO scraping logic and NO SQL here. All database access
goes through the functions in database/products.py.

How to run:
    uvicorn api.endpoints:app --reload --host 0.0.0.0 --port 8000

Interactive docs (Swagger UI):
    http://localhost:8000/docs
"""

import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException

from database.db import init_db
from database.products import (
    get_all_tags,
    get_gtm_products,
    get_products_by_date,
    get_products_by_tag,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Section 1 — App setup and startup
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Runs setup code BEFORE the server starts accepting requests,
    and teardown code AFTER it shuts down.

    The 'yield' splits the function in two:
      - Everything before yield → runs at startup
      - Everything after yield  → runs at shutdown (we have nothing here)

    Why asynccontextmanager?
    FastAPI's lifespan hook expects an async context manager. The
    @asynccontextmanager decorator turns this generator function into one.

    Why do we need this?
    When the API server starts, it needs:
      1. load_dotenv() → so DB_PATH is available for the database connection
      2. init_db()     → so the tables exist before the first request hits the DB
    Without this, the first request to any endpoint would fail because
    the DB path isn't configured yet.
    """
    # --- Startup ---
    load_dotenv()       # load .env so os.getenv("DB_PATH") works
    init_db()           # create tables if they don't exist yet
    logger.info("API startup: database initialised.")

    yield  # server is now running and accepting requests

    # --- Shutdown (nothing to clean up) ---
    logger.info("API shutdown.")


# Create the FastAPI app instance.
# title and description appear in the Swagger UI at /docs.
# lifespan= wires up our startup/shutdown hook above.
app = FastAPI(
    title="Product Hunt Scraper API",
    description=(
        "Read-only API for Product Hunt leaderboard data. "
        "Run `python main.py --date YYYY-MM-DD` to populate the database first."
    ),
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Section 2 — Helper: date format validation
# ---------------------------------------------------------------------------

def _validate_date_format(date: str) -> None:
    """
    Validates that a date string is in YYYY-MM-DD format.
    Raises HTTPException(400) immediately if it's not.

    Why a helper instead of inline code?
    The /products endpoint needs this check. Extracting it into a function
    keeps the route handler readable and makes it easy to reuse if we add
    more date-based endpoints later.

    Args:
        date — the raw string from the query parameter

    Raises:
        HTTPException(400) if the format is invalid
    """
    try:
        # strptime raises ValueError if the string doesn't match the format.
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid date format: '{date}'. Use YYYY-MM-DD (e.g. 2024-01-15).",
        )


# ---------------------------------------------------------------------------
# Section 3 — GET /products
# ---------------------------------------------------------------------------

@app.get("/products")
def get_products(
    date: Optional[str] = None,
    tag: Optional[str] = None,
    limit: int = 10,
):
    """
    Returns products filtered by either date or tag.

    This single endpoint handles two different use cases depending on
    which query parameters are provided:

    Case 1 — by date:
        GET /products?date=2024-01-15
        Returns all products scraped on that date.
        → 400 if date format is invalid
        → 404 if no products found for that date

    Case 2 — by tag:
        GET /products?tag=AI&limit=10
        Returns the top N products (by upvotes) that have the given tag.
        limit defaults to 10 if not provided.

    Case 3 — neither provided:
        → 400 with an explanation of what's required

    Args:
        date  — optional date string in YYYY-MM-DD format
        tag   — optional tag string to filter by (case-insensitive)
        limit — optional max number of results for tag search (default 10)

    Why Optional[str] = None?
    FastAPI reads query parameters from the URL. Making them Optional with
    a default of None means they are not required — the endpoint still works
    if they're absent. FastAPI won't raise an error if 'date' is missing;
    instead our code below checks and raises our own 400.
    """

    # --- Case 1: filter by date ---
    if date is not None:
        _validate_date_format(date)

        try:
            products = get_products_by_date(date)
        except Exception as e:
            logger.error("DB error in GET /products?date=%s: %s", date, e)
            raise HTTPException(status_code=500, detail="Internal server error.")

        if not products:
            raise HTTPException(
                status_code=404,
                detail=f"No products found for date {date}. "
                       f"Run `python main.py --date {date}` to scrape it first.",
            )

        return {"date": date, "products": products}

    # --- Case 2: filter by tag ---
    if tag is not None:
        if limit < 1:
            raise HTTPException(
                status_code=400,
                detail="limit must be a positive integer.",
            )

        try:
            products = get_products_by_tag(tag, limit)
        except Exception as e:
            logger.error("DB error in GET /products?tag=%s: %s", tag, e)
            raise HTTPException(status_code=500, detail="Internal server error.")

        # Returning an empty list for a tag search is valid — not a 404.
        # The tag might exist but match nothing; the client can handle an empty list.
        return {"tag": tag, "limit": limit, "products": products}

    # --- Case 3: neither date nor tag provided ---
    raise HTTPException(
        status_code=400,
        detail=(
            "Provide either 'date' (e.g. ?date=2024-01-15) "
            "or 'tag' (e.g. ?tag=AI&limit=10) as a query parameter."
        ),
    )


# ---------------------------------------------------------------------------
# Section 4 — GET /tags
# ---------------------------------------------------------------------------

@app.get("/tags")
def get_tags():
    """
    Returns a sorted list of all unique tags across every product in the DB.

    Tags are extracted from the comma-separated 'tags' field on each product.
    Example: a product tagged "AI, Productivity" contributes both "AI" and
    "Productivity" to the list.

    Response shape:
        {"tags": ["AI", "DevTools", "Productivity", ...]}

    An empty list is a valid 200 response — it just means the DB has no
    products yet. We don't return 404 here because "no tags" is not an error.
    """
    try:
        tags = get_all_tags()
    except Exception as e:
        logger.error("DB error in GET /tags: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error.")

    return {"tags": tags}


# ---------------------------------------------------------------------------
# Section 5 — GET /products/gtm
# ---------------------------------------------------------------------------

@app.get("/products/gtm")
def get_gtm():
    """
    Returns all products where gtm_friendly is True.

    'GTM friendly' products are ones Claude identified as useful in a
    go-to-market engineering workflow during the scraping phase.

    Response shape:
        {"products": [...]}

    An empty list is a valid 200 response — it just means no GTM-friendly
    products have been scraped yet.

    Why /products/gtm and not /gtm-products?
    This keeps the URL structure consistent — all product-related routes
    live under /products. FastAPI resolves /products/gtm as a fixed path
    before it tries to match /products as a parameterised route.
    """
    try:
        products = get_gtm_products()
    except Exception as e:
        logger.error("DB error in GET /products/gtm: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error.")

    return {"products": products}
