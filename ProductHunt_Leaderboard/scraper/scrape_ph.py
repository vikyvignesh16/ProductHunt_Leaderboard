"""
scraper/scrape_ph.py

The main scraping module. Orchestrates the full scraping flow:
  1. Load the Product Hunt leaderboard page (Selenium — JS-rendered)
  2. Extract the list of product URLs
  3. For each product: load its page, extract PH fields, call Claude
  4. Return a list of fully enriched product dicts

Two-tool approach:
  - Selenium  → drives a headless Chrome browser to load pages (handles JavaScript)
  - BeautifulSoup → parses the rendered HTML and extracts the data we need

Why both? Product Hunt's pages are rendered by JavaScript in the browser.
If we used requests.get() directly, we'd get an almost-empty HTML shell with
no product data. Selenium lets the browser run the JavaScript first, then
we hand the fully-rendered HTML to BeautifulSoup for parsing.
"""

import logging
import time
from typing import Callable, TypeVar

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager

from scraper.claude_insights import get_insights
from scraper.ph_linkbuilder import build_leaderboard_url

logger = logging.getLogger(__name__)

# How long (seconds) to wait between loading each product page.
# This is our "politeness delay" — we don't hammer PH with rapid requests.
DELAY_BETWEEN_REQUESTS: float = 1.5

# Page load timeout in seconds. If a page hasn't loaded in this time,
# Selenium raises a TimeoutException and we treat it as a failure.
PAGE_LOAD_TIMEOUT: int = 20

# A User-Agent string that identifies us politely.
# Including a project name helps PH understand what's accessing their site.
USER_AGENT = (
    "ProductHuntScraper/1.0 (educational project; "
    "github.com/your-username/ph-scraper)"
)

# TypeVar is needed for the _retry() type hint — explained in that function.
T = TypeVar("T")


# ---------------------------------------------------------------------------
# Section 2 — Retry helper
# ---------------------------------------------------------------------------

def _retry(fn: Callable[[], T], retries: int = 3, backoff: float = 3.0) -> T:
    """
    Calls fn() and retries up to `retries` times if it raises an exception.
    Waits `backoff` seconds between each attempt.

    Args:
        fn      — a zero-argument callable (a function that takes no arguments)
        retries — max number of attempts (default 3)
        backoff — seconds to wait between attempts (default 3)

    Returns:
        Whatever fn() returns on success.

    Raises:
        The last exception if all attempts fail.

    Why a separate retry helper?
    Without this, we'd have to copy-paste the retry loop everywhere we make
    a network call. With this, we just wrap the call: _retry(lambda: driver.get(url))

    What is a lambda?
    lambda: driver.get(url)  is a shorthand for:
        def _temp():
            driver.get(url)
    It creates a nameless function we can pass as an argument.

    What is TypeVar?
    It's a way to tell the type checker "T is whatever type fn() returns".
    This means _retry() is generic — it returns the same type as fn().
    """
    last_exception: Exception | None = None

    for attempt in range(1, retries + 1):
        try:
            return fn()  # call the function; if it succeeds, return immediately
        except Exception as e:
            last_exception = e
            logger.warning(
                "Attempt %d/%d failed: %s. Retrying in %.0fs...",
                attempt, retries, e, backoff,
            )
            if attempt < retries:
                time.sleep(backoff)  # wait before retrying

    # If we reach here, all attempts failed. Raise the last error.
    raise last_exception  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Section 3 — WebDriver setup
# ---------------------------------------------------------------------------

def get_driver() -> webdriver.Chrome:
    """
    Creates and returns a configured headless Chrome WebDriver.

    'Headless' means Chrome runs in the background with no visible window —
    perfect for automated scripts that don't need a GUI.

    webdriver-manager (ChromeDriverManager) automatically downloads the
    correct ChromeDriver version that matches the Chrome installation on this
    machine. No manual ChromeDriver setup needed.

    Returns:
        A Selenium Chrome WebDriver instance, ready to use.

    Important: the caller is responsible for calling driver.quit() when done.
    Not calling quit() leaves Chrome processes running in the background.
    """
    options = Options()

    # --headless=new runs Chrome without a visible window
    options.add_argument("--headless=new")

    # These flags prevent common issues when running Chrome in a sandboxed
    # or containerised environment (e.g. CI servers, Docker)
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")

    # Set our polite User-Agent so Product Hunt sees who is making requests
    options.add_argument(f"--user-agent={USER_AGENT}")

    # ChromeDriverManager().install() downloads the right ChromeDriver binary
    # if it isn't already cached, then returns the path to it.
    # Service wraps that path so Selenium knows where to find the driver.
    service = Service(ChromeDriverManager().install())

    driver = webdriver.Chrome(service=service, options=options)

    # Set how long Selenium waits for a page to finish loading before giving up.
    # Without this, a hung page could block the scraper indefinitely.
    driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)

    return driver


# ---------------------------------------------------------------------------
# Section 4 — Single product page scraper
# ---------------------------------------------------------------------------

def _scrape_product_page(html: str, url: str) -> dict:
    """
    Parses the rendered HTML of a single Product Hunt product page and
    extracts the fields we need.

    Args:
        html — the fully-rendered HTML source of the product page
               (already loaded by Selenium; we just parse it here)
        url  — the product's Product Hunt URL (we already know this from
               the leaderboard, so we pass it in rather than re-extracting it)

    Returns:
        A dict with these keys (any missing fields are None):
        name, tagline, product_hunt_url, website_url, logo_url,
        launch_year, upvotes, tags

    Why does this function receive html as a string instead of a driver?
    Keeping BeautifulSoup parsing separate from Selenium page-loading
    makes this function easy to test: we can pass in a saved HTML fixture
    without needing a real browser.

    How BeautifulSoup works:
    BeautifulSoup(html, "html.parser") builds a tree from the HTML.
    .find() searches that tree for the first matching tag.
    .find_all() returns all matching tags as a list.
    .get("attr") reads an HTML attribute (like href, src, class).
    .get_text() extracts the visible text content of a tag.
    """
    # "html.parser" is Python's built-in HTML parser — no extra install needed.
    soup = BeautifulSoup(html, "html.parser")

    # --- Name ---
    # Product name is typically in an <h1> tag on the product page.
    name_tag = soup.find("h1")
    name = name_tag.get_text(strip=True) if name_tag else None

    # --- Tagline ---
    # The tagline usually lives in a <meta name="description"> tag in the <head>.
    # .get("content") reads the content= attribute of the meta tag.
    tagline_tag = soup.find("meta", {"name": "description"})
    tagline = tagline_tag.get("content") if tagline_tag else None

    # --- Website URL ---
    # PH product pages have a link to the product's own website.
    # We look for an <a> tag whose data-test attribute is "visit-website-button".
    website_tag = soup.find("a", {"data-test": "visit-website-button"})
    website_url = website_tag.get("href") if website_tag else None

    # --- Logo URL ---
    # The product logo is typically an <img> inside a container with a specific class.
    # We look for an og:image meta tag which reliably holds the logo/preview image.
    logo_tag = soup.find("meta", {"property": "og:image"})
    logo_url = logo_tag.get("content") if logo_tag else None

    # --- Upvotes ---
    # Upvote count is rendered dynamically. We look for a button or element
    # with data-test="vote-button" and read its aria-label or text content.
    upvotes_tag = soup.find(attrs={"data-test": "vote-count"})
    upvotes = None
    if upvotes_tag:
        try:
            # The text might be "512" or "512 upvotes" — we take the first word
            # and convert it to an integer.
            upvotes = int(upvotes_tag.get_text(strip=True).split()[0])
        except (ValueError, IndexError):
            upvotes = None

    # --- Launch year ---
    # Look for a meta tag with the publication date, or a time element.
    year = None
    date_tag = soup.find("meta", {"property": "article:published_time"})
    if date_tag:
        try:
            # published_time looks like "2024-01-15T..." — take the first 4 chars
            year = int(date_tag.get("content", "")[:4])
        except (ValueError, TypeError):
            year = None

    # --- Tags ---
    # Tags are rendered as links or chips. We look for elements with
    # data-test="topic-tag" and collect their text, joined as a comma-separated string.
    tag_elements = soup.find_all(attrs={"data-test": "topic-tag"})
    tags = ", ".join(t.get_text(strip=True) for t in tag_elements) if tag_elements else None

    return {
        "name": name,
        "tagline": tagline,
        "product_hunt_url": url,   # we already know this from the leaderboard
        "website_url": website_url,
        "logo_url": logo_url,
        "launch_year": year,
        "upvotes": upvotes,
        "tags": tags,
    }


# ---------------------------------------------------------------------------
# Section 5 — Main scraping orchestrator
# ---------------------------------------------------------------------------

def scrape_leaderboard(date: str) -> list[dict]:
    """
    Scrapes the Product Hunt daily leaderboard for a given date and returns
    a list of fully enriched product dicts (PH data + Claude insights merged).

    This is the only function main.py calls from this module.

    Args:
        date — date string in YYYY-MM-DD format, e.g. "2024-01-15"

    Returns:
        A list of dicts, one per product. Each dict has all the PH fields
        plus all 8 Claude insight fields. Any field that failed to scrape
        or that Claude couldn't fill will be None.

    Raises:
        WebDriverException or TimeoutException if the leaderboard page itself
        cannot be loaded after retries. main.py catches this and marks the
        scraping_run as "failed".

    Flow:
        1. Build the leaderboard URL
        2. Load it with Selenium, parse with BeautifulSoup
        3. Extract all product page URLs from the leaderboard
        4. For each product URL:
             - Wait (politeness delay)
             - Load the product page with Selenium
             - Parse it with BeautifulSoup → PH dict
             - Call Claude → insights dict
             - Merge both dicts
             - Append to results (on failure: log, skip, continue)
        5. Quit the browser
        6. Return the results list
    """
    leaderboard_url = build_leaderboard_url(date)
    logger.info("Starting scrape for date=%s — URL: %s", date, leaderboard_url)

    driver = get_driver()
    results: list[dict] = []

    try:
        # --- Step 1: Load the leaderboard page ---
        # We use _retry here because the very first page load is the most
        # critical — if it fails completely, the whole run fails.
        logger.info("Loading leaderboard page...")
        _retry(lambda: driver.get(leaderboard_url))

        # Give the page a moment to finish rendering JavaScript content.
        # Selenium's page load event fires when the initial HTML is ready,
        # but JavaScript may still be building the DOM for a second or two.
        time.sleep(2)

        # --- Step 2: Extract product URLs from the leaderboard ---
        leaderboard_html = driver.page_source  # get the fully-rendered HTML
        soup = BeautifulSoup(leaderboard_html, "html.parser")

        # Product links on the leaderboard point to /posts/... paths.
        # We collect all <a> tags whose href starts with "/posts/".
        product_links = soup.find_all(
            "a", href=lambda href: href and href.startswith("/posts/")
        )

        # Build full URLs and deduplicate — the same link might appear
        # multiple times on the page (e.g. product name + thumbnail both link to it).
        seen: set[str] = set()
        product_urls: list[str] = []
        for link in product_links:
            full_url = "https://www.producthunt.com" + link["href"]
            if full_url not in seen:
                seen.add(full_url)
                product_urls.append(full_url)

        logger.info("Found %d products on leaderboard", len(product_urls))

        if not product_urls:
            logger.warning("No product URLs found on leaderboard page for date=%s", date)
            return results

        # --- Step 3: Scrape each product page ---
        for i, url in enumerate(product_urls, start=1):
            logger.info("Scraping product %d/%d: %s", i, len(product_urls), url)

            # Politeness delay — wait before loading each product page.
            # We do this first so we also pause before the very first product page,
            # giving a gap after the leaderboard load above.
            time.sleep(DELAY_BETWEEN_REQUESTS)

            try:
                # Load the product page (with retry for transient failures)
                _retry(lambda u=url: driver.get(u))

                # Small extra wait for JS to finish rendering product page details.
                time.sleep(1)

                # Parse the rendered HTML and extract PH fields
                ph_data = _scrape_product_page(driver.page_source, url)

                # Call Claude for AI insights (never raises — returns nulls on failure)
                insights = get_insights(
                    name=ph_data.get("name") or "",
                    tagline=ph_data.get("tagline") or "",
                    website_url=ph_data.get("website_url") or "",
                )

                # Merge both dicts into one.
                # {**ph_data, **insights} creates a new dict with all keys from both.
                # If both dicts had the same key, insights would win — but they don't.
                merged = {**ph_data, **insights}
                results.append(merged)

                logger.info(
                    "  Scraped: %s (%d upvotes)",
                    ph_data.get("name", "unknown"),
                    ph_data.get("upvotes") or 0,
                )

            except (WebDriverException, TimeoutException) as e:
                # This product page failed to load after retries.
                # Log it and continue with the next product — don't crash the run.
                logger.error(
                    "Failed to scrape product %d/%d (%s): %s — skipping.",
                    i, len(product_urls), url, e,
                )
                continue

            except Exception as e:
                # Catch-all for unexpected errors on a single product.
                logger.error(
                    "Unexpected error on product %d/%d (%s): %s — skipping.",
                    i, len(product_urls), url, e,
                )
                continue

    finally:
        # Always quit the browser, even if an exception propagated out of the try block.
        # Not calling quit() leaves Chrome processes running in the background.
        driver.quit()
        logger.info("Browser closed.")

    logger.info("Scraping complete. %d/%d products scraped.", len(results), len(product_urls))
    return results
