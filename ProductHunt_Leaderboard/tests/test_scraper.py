"""
tests/test_scraper.py

Unit tests for the Product Hunt Scraper project.

Key principles:
  - Tests NEVER hit the real Product Hunt website
  - Tests NEVER call the real Anthropic API
  - Tests NEVER touch the real ph_scraper.db file
  - Network calls and the Claude API are replaced with mocks
  - Database tests use an in-memory SQLite database

Run with:
    pytest
    pytest tests/
    pytest --cov=. --cov-report=term-missing   # with coverage
"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

# Our modules under test
from api.endpoints import app
from database.dates import (
    check_date_success,
    delete_run_and_products,
    get_run_status,
    insert_scraping_run,
    update_scraping_run_status,
)
from database.db import Base
from database.products import (
    get_all_tags,
    get_gtm_products,
    get_products_by_date,
    get_products_by_tag,
    insert_product,
)
from scraper.claude_insights import NULL_INSIGHTS, get_insights
from scraper.ph_linkbuilder import build_leaderboard_url


# ---------------------------------------------------------------------------
# Shared sample data
# ---------------------------------------------------------------------------
# A single function that returns a realistic product dict.
# Tests that need a product call this instead of copy-pasting the same dict.
# If the product schema changes, we update it here and all tests stay correct.

def sample_product() -> dict:
    """Returns a realistic product dict matching the DB schema."""
    return {
        "name": "Acme AI",
        "tagline": "The smartest AI assistant",
        "product_hunt_url": "https://www.producthunt.com/posts/acme-ai",
        "website_url": "https://acme.ai",
        "logo_url": "https://ph-files.imgix.net/acme.png",
        "launch_year": 2024,
        "upvotes": 512,
        "tags": "AI, Productivity",
        "claude_description": "Acme AI automates repetitive tasks.",
        "sector": "B2B",
        "how_it_works": "Uses LLMs to automate workflows.",
        "industry": "SaaS / SMBs",
        "pricing": "$29/month",
        "uniqueness_factor": "Fastest inference time in its class.",
        "gtm_friendly": True,
        "gtm_use_case": "Automate outreach sequences.",
    }


# ---------------------------------------------------------------------------
# Section 2 — ph_linkbuilder tests
# ---------------------------------------------------------------------------
# These are pure unit tests. No fixtures, no mocks.
# We just call the function and assert the result.

class TestBuildLeaderboardUrl:
    """Tests for scraper/ph_linkbuilder.py"""

    def test_standard_date(self):
        """A normal date should produce the correct URL with no leading zeros."""
        # 2024-01-15 → year=2024, month=1 (not 01), day=15
        result = build_leaderboard_url("2024-01-15")
        assert result == "https://www.producthunt.com/leaderboard/daily/2024/1/15"

    def test_single_digit_month_and_day(self):
        """Month and day with single digits must NOT have leading zeros."""
        # PH URLs use /2024/3/5 NOT /2024/03/05
        result = build_leaderboard_url("2024-03-05")
        assert result == "https://www.producthunt.com/leaderboard/daily/2024/3/5"

    def test_december_31(self):
        """End-of-year date should work correctly."""
        result = build_leaderboard_url("2023-12-31")
        assert result == "https://www.producthunt.com/leaderboard/daily/2023/12/31"

    def test_url_starts_with_base(self):
        """All leaderboard URLs must start with the PH base URL."""
        result = build_leaderboard_url("2024-06-01")
        assert result.startswith("https://www.producthunt.com/leaderboard/daily/")


# ---------------------------------------------------------------------------
# Section 3 — Database fixtures
# ---------------------------------------------------------------------------
# Why monkeypatch get_engine?
#
# Our database functions call get_session() → get_engine() → reads DB_PATH from env.
# For tests we:
#   1. Create an in-memory SQLite engine (no file on disk, destroyed when test ends)
#   2. Patch get_engine() to always return this engine
#   3. This means every get_session() call in a test uses the same in-memory DB,
#      so data written in one call is visible in the next call.
#
# sqlite:///:memory: is a special SQLite URL meaning "an in-memory database".
# It's empty at the start, created fresh, and disappears when the engine is gone.

@pytest.fixture
def in_memory_engine():
    """
    Creates a fresh in-memory SQLite engine with all tables created.
    Dropped and destroyed at the end of each test.
    """
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)   # create scraping_runs and products tables
    yield engine
    Base.metadata.drop_all(engine)     # clean up after the test


@pytest.fixture
def db(in_memory_engine, monkeypatch):
    """
    Patches get_engine() so all database calls in this test use the
    in-memory engine instead of the real DB_PATH file.

    monkeypatch is a built-in pytest fixture that temporarily replaces
    attributes or environment variables for the duration of a test,
    then automatically restores them when the test ends.
    """
    # Replace database.db.get_engine with a lambda that always returns
    # our in-memory engine. "lambda:" means a function with no arguments.
    monkeypatch.setattr("database.db.get_engine", lambda: in_memory_engine)
    return in_memory_engine


# ---------------------------------------------------------------------------
# Section 4 — Database: dates.py tests
# ---------------------------------------------------------------------------

class TestDatesModule:
    """Tests for database/dates.py — all use the in-memory DB via the 'db' fixture."""

    def test_get_run_status_returns_none_for_unknown_date(self, db):
        """A date that has never been scraped should return None."""
        result = get_run_status("2024-01-15")
        assert result is None

    def test_check_date_success_false_for_unknown_date(self, db):
        """check_date_success should be False if no run exists."""
        assert check_date_success("2024-01-15") is False

    def test_insert_scraping_run_returns_an_id(self, db):
        """insert_scraping_run should return a positive integer id."""
        run_id = insert_scraping_run("2024-01-15", count=5, status="success")
        # The id is auto-generated by the database; it should be a positive int
        assert isinstance(run_id, int)
        assert run_id > 0

    def test_check_date_success_true_after_successful_insert(self, db):
        """After inserting a successful run, check_date_success should be True."""
        insert_scraping_run("2024-01-15", count=10, status="success")
        assert check_date_success("2024-01-15") is True

    def test_check_date_success_false_for_failed_run(self, db):
        """A run with status='failed' should NOT count as success."""
        insert_scraping_run("2024-02-20", count=0, status="failed")
        assert check_date_success("2024-02-20") is False

    def test_get_run_status_returns_correct_status(self, db):
        """get_run_status should return the exact status string stored."""
        insert_scraping_run("2024-03-10", count=0, status="failed")
        assert get_run_status("2024-03-10") == "failed"

    def test_update_scraping_run_status(self, db):
        """Updating a run's status should be reflected when we read it back."""
        run_id = insert_scraping_run("2024-04-01", count=0, status="pending")
        update_scraping_run_status(run_id, status="success", count=15)
        assert get_run_status("2024-04-01") == "success"

    def test_delete_run_and_products_removes_run(self, db):
        """After deletion, the date should return None from get_run_status."""
        insert_scraping_run("2024-05-05", count=3, status="failed")
        delete_run_and_products("2024-05-05")
        assert get_run_status("2024-05-05") is None

    def test_delete_run_also_deletes_products(self, db):
        """Cascade delete: deleting a run should also delete its products."""
        run_id = insert_scraping_run("2024-06-06", count=1, status="success")
        insert_product(sample_product(), run_id)

        # Before deletion: products exist
        assert len(get_products_by_date("2024-06-06")) == 1

        # Delete the run — cascade should wipe the products too
        delete_run_and_products("2024-06-06")
        assert len(get_products_by_date("2024-06-06")) == 0


# ---------------------------------------------------------------------------
# Section 5 — Database: products.py tests
# ---------------------------------------------------------------------------

class TestProductsModule:
    """Tests for database/products.py — all use the in-memory DB via the 'db' fixture."""

    def test_get_products_by_date_empty_for_unknown_date(self, db):
        """A date with no products should return an empty list, not an error."""
        result = get_products_by_date("2099-01-01")
        assert result == []

    def test_insert_and_retrieve_product(self, db):
        """A product inserted into the DB should be retrievable by date."""
        run_id = insert_scraping_run("2024-01-15", count=1, status="success")
        insert_product(sample_product(), run_id)

        products = get_products_by_date("2024-01-15")

        assert len(products) == 1
        assert products[0]["name"] == "Acme AI"
        assert products[0]["upvotes"] == 512
        assert products[0]["sector"] == "B2B"

    def test_multiple_products_for_same_date(self, db):
        """Multiple products for one date should all be retrievable."""
        run_id = insert_scraping_run("2024-01-15", count=2, status="success")
        insert_product(sample_product(), run_id)

        # Second product with a different name
        second = sample_product()
        second["name"] = "DevTool Pro"
        second["upvotes"] = 300
        insert_product(second, run_id)

        products = get_products_by_date("2024-01-15")
        assert len(products) == 2
        names = {p["name"] for p in products}
        assert names == {"Acme AI", "DevTool Pro"}

    def test_get_all_tags_returns_unique_sorted_tags(self, db):
        """get_all_tags should deduplicate and sort tags from all products."""
        run_id = insert_scraping_run("2024-01-15", count=2, status="success")

        product_a = sample_product()
        product_a["tags"] = "AI, Productivity"
        insert_product(product_a, run_id)

        product_b = sample_product()
        product_b["name"] = "DevTool"
        product_b["tags"] = "DevTools, AI"   # "AI" appears in both products
        insert_product(product_b, run_id)

        tags = get_all_tags()

        # "AI" appeared twice but should only appear once in the result
        assert tags.count("AI") == 1
        assert "Productivity" in tags
        assert "DevTools" in tags
        # Should be sorted alphabetically
        assert tags == sorted(tags)

    def test_get_products_by_tag_returns_matching_products(self, db):
        """Products with a matching tag should be returned."""
        run_id = insert_scraping_run("2024-01-15", count=1, status="success")
        insert_product(sample_product(), run_id)  # has tags "AI, Productivity"

        results = get_products_by_tag("AI", limit=10)
        assert len(results) == 1
        assert results[0]["name"] == "Acme AI"

    def test_get_products_by_tag_is_case_insensitive(self, db):
        """Tag search should be case-insensitive: 'ai' should match 'AI'."""
        run_id = insert_scraping_run("2024-01-15", count=1, status="success")
        insert_product(sample_product(), run_id)

        results = get_products_by_tag("ai", limit=10)  # lowercase
        assert len(results) == 1

    def test_get_products_by_tag_returns_empty_for_unknown_tag(self, db):
        """A tag that doesn't exist should return an empty list."""
        run_id = insert_scraping_run("2024-01-15", count=1, status="success")
        insert_product(sample_product(), run_id)

        results = get_products_by_tag("Blockchain", limit=10)
        assert results == []

    def test_get_gtm_products_returns_gtm_friendly_only(self, db):
        """Only products with gtm_friendly=True should be returned."""
        run_id = insert_scraping_run("2024-01-15", count=2, status="success")

        gtm_product = sample_product()
        gtm_product["gtm_friendly"] = True
        insert_product(gtm_product, run_id)

        non_gtm = sample_product()
        non_gtm["name"] = "Simple App"
        non_gtm["gtm_friendly"] = False
        non_gtm["gtm_use_case"] = None
        insert_product(non_gtm, run_id)

        results = get_gtm_products()

        assert len(results) == 1
        assert results[0]["name"] == "Acme AI"
        assert results[0]["gtm_friendly"] is True


# ---------------------------------------------------------------------------
# Section 6 — Claude insights tests (mocked)
# ---------------------------------------------------------------------------
# We NEVER call the real Anthropic API in tests.
# patch() replaces anthropic.Anthropic with a MagicMock — a fake object
# that accepts any method call and returns whatever we configure it to.
#
# What is MagicMock?
# It's an object that pretends to be anything. mock.return_value.messages.create
# means: when you call mock().messages.create(...), return what we set next.

class TestClaudeInsights:
    """Tests for scraper/claude_insights.py"""

    def _make_mock_response(self, payload: dict) -> MagicMock:
        """
        Builds a fake Anthropic API response object that returns the given dict as JSON.
        This mimics what client.messages.create() returns in real usage.
        """
        mock_response = MagicMock()
        # response.content[0].text is where Claude's text lives
        mock_response.content[0].text = json.dumps(payload)
        return mock_response

    def test_success_returns_correct_fields(self, monkeypatch):
        """When Claude responds with valid JSON, all 8 fields should be returned."""
        expected = {
            "claude_description": "A great tool.",
            "sector": "B2B",
            "how_it_works": "Automates workflows.",
            "industry": "SMBs",
            "pricing": "$29/month",
            "uniqueness_factor": "Fastest in class.",
            "gtm_friendly": True,
            "gtm_use_case": "Automate outreach.",
        }

        mock_client = MagicMock()
        mock_client.return_value.messages.create.return_value = self._make_mock_response(expected)

        # patch replaces anthropic.Anthropic for the duration of this test only.
        # The real Anthropic class is restored automatically after the 'with' block.
        with patch("scraper.claude_insights.anthropic.Anthropic", mock_client):
            # Also set the API key env var so the function doesn't fail on missing key
            monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-abc")
            result = get_insights("Acme AI", "The best tool", "https://acme.ai")

        assert result["sector"] == "B2B"
        assert result["gtm_friendly"] is True
        assert result["pricing"] == "$29/month"

    def test_api_error_returns_null_insights(self, monkeypatch):
        """When the Anthropic API raises an error, we should get NULL_INSIGHTS back."""
        import anthropic as anthropic_lib

        mock_client = MagicMock()
        # Configure the mock to raise an APIError when messages.create() is called
        mock_client.return_value.messages.create.side_effect = anthropic_lib.APIError(
            message="Service unavailable", request=MagicMock(), body=None
        )

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-abc")
        with patch("scraper.claude_insights.anthropic.Anthropic", mock_client):
            result = get_insights("Acme AI", "Tagline", "https://acme.ai")

        # All 8 Claude fields should be None — not a crash
        assert result == NULL_INSIGHTS

    def test_invalid_json_response_returns_null_insights(self, monkeypatch):
        """If Claude returns non-JSON text, we should get NULL_INSIGHTS back."""
        mock_response = MagicMock()
        mock_response.content[0].text = "Sorry, I cannot help with that."  # not JSON

        mock_client = MagicMock()
        mock_client.return_value.messages.create.return_value = mock_response

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-abc")
        with patch("scraper.claude_insights.anthropic.Anthropic", mock_client):
            result = get_insights("Acme AI", "Tagline", "https://acme.ai")

        assert result == NULL_INSIGHTS

    def test_missing_field_in_response_filled_with_none(self, monkeypatch):
        """If Claude omits a field, it should be filled with None (not raise KeyError)."""
        # Response is missing 'pricing' and 'gtm_use_case'
        partial_response = {
            "claude_description": "A tool.",
            "sector": "B2B",
            "how_it_works": "Does stuff.",
            "industry": "SMBs",
            "uniqueness_factor": "Fast.",
            "gtm_friendly": False,
            # 'pricing' and 'gtm_use_case' intentionally missing
        }

        mock_client = MagicMock()
        mock_client.return_value.messages.create.return_value = self._make_mock_response(
            partial_response
        )

        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-abc")
        with patch("scraper.claude_insights.anthropic.Anthropic", mock_client):
            result = get_insights("Acme AI", "Tagline", "https://acme.ai")

        # Missing fields should be None, not a KeyError
        assert result["pricing"] is None
        assert result["gtm_use_case"] is None
        assert result["sector"] == "B2B"  # present fields still work


# ---------------------------------------------------------------------------
# Section 7 — API endpoint tests (FastAPI TestClient + mocked DB)
# ---------------------------------------------------------------------------
# TestClient simulates HTTP requests without starting a real server.
# We mock the DB functions directly so tests don't need a real database.
#
# monkeypatch.setenv sets an environment variable for the duration of a test,
# then restores the original value automatically when the test ends.

@pytest.fixture
def api_client(monkeypatch, tmp_path):
    """
    Creates a FastAPI TestClient with env vars set so the lifespan
    (load_dotenv + init_db) can run without errors.

    tmp_path is a built-in pytest fixture that gives each test a unique
    temporary directory that is automatically deleted after the test.
    We use it for a throwaway DB file.
    """
    db_path = str(tmp_path / "test_api.db")
    monkeypatch.setenv("DB_PATH", db_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))

    # TestClient runs the FastAPI lifespan (startup/shutdown) automatically
    # when used as a context manager.
    with TestClient(app) as client:
        yield client


class TestApiEndpoints:
    """Tests for api/endpoints.py"""

    # --- GET /products ---

    def test_products_no_params_returns_400(self, api_client):
        """Calling /products with no query params should return 400."""
        response = api_client.get("/products")
        assert response.status_code == 400
        # FastAPI error responses always have a 'detail' key
        assert "detail" in response.json()

    def test_products_bad_date_format_returns_400(self, api_client):
        """A date that isn't YYYY-MM-DD should return 400."""
        response = api_client.get("/products?date=15-01-2024")
        assert response.status_code == 400

    def test_products_by_date_not_found_returns_404(self, api_client):
        """A date with no scraped data should return 404."""
        # The DB is empty — no products exist for any date
        response = api_client.get("/products?date=2024-01-15")
        assert response.status_code == 404
        assert "2024-01-15" in response.json()["detail"]

    def test_products_by_date_success(self, api_client):
        """A date with scraped data should return 200 with the products."""
        mock_products = [sample_product()]

        # Patch get_products_by_date at the api.endpoints import level.
        # Why 'api.endpoints.get_products_by_date' and not 'database.products...'?
        # Because api/endpoints.py imports the function with:
        #   from database.products import get_products_by_date
        # After that import, api.endpoints has its own reference to the function.
        # We must patch THAT reference, not the original source.
        with patch("api.endpoints.get_products_by_date", return_value=mock_products):
            response = api_client.get("/products?date=2024-01-15")

        assert response.status_code == 200
        data = response.json()
        assert data["date"] == "2024-01-15"
        assert len(data["products"]) == 1
        assert data["products"][0]["name"] == "Acme AI"

    def test_products_by_tag_returns_200(self, api_client):
        """Tag search with results should return 200."""
        mock_products = [sample_product()]
        with patch("api.endpoints.get_products_by_tag", return_value=mock_products):
            response = api_client.get("/products?tag=AI&limit=5")

        assert response.status_code == 200
        data = response.json()
        assert data["tag"] == "AI"
        assert data["limit"] == 5
        assert len(data["products"]) == 1

    def test_products_by_tag_empty_result_is_200_not_404(self, api_client):
        """No results for a tag search is still 200 (empty list), not 404."""
        with patch("api.endpoints.get_products_by_tag", return_value=[]):
            response = api_client.get("/products?tag=Blockchain")

        assert response.status_code == 200
        assert response.json()["products"] == []

    # --- GET /tags ---

    def test_get_tags_returns_200(self, api_client):
        """GET /tags should return 200 with a tags list."""
        with patch("api.endpoints.get_all_tags", return_value=["AI", "DevTools"]):
            response = api_client.get("/tags")

        assert response.status_code == 200
        assert response.json()["tags"] == ["AI", "DevTools"]

    def test_get_tags_empty_is_200(self, api_client):
        """No tags in DB is still 200 with an empty list."""
        with patch("api.endpoints.get_all_tags", return_value=[]):
            response = api_client.get("/tags")

        assert response.status_code == 200
        assert response.json()["tags"] == []

    # --- GET /products/gtm ---

    def test_get_gtm_returns_200(self, api_client):
        """GET /products/gtm should return 200 with GTM products."""
        mock_products = [sample_product()]
        with patch("api.endpoints.get_gtm_products", return_value=mock_products):
            response = api_client.get("/products/gtm")

        assert response.status_code == 200
        assert len(response.json()["products"]) == 1

    def test_get_gtm_empty_is_200(self, api_client):
        """No GTM products in DB is still 200 with an empty list."""
        with patch("api.endpoints.get_gtm_products", return_value=[]):
            response = api_client.get("/products/gtm")

        assert response.status_code == 200
        assert response.json()["products"] == []
