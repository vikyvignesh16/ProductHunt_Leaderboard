"""
scraper/ph_linkbuilder.py

Single responsibility: turn a date string into the correct Product Hunt
leaderboard URL for that date.

Why a separate file?
- Easy to test in isolation (no browser, no network, no API needed)
- The URL format is a detail — if PH ever changes their URL structure,
  we only update one place
"""

from datetime import datetime


def build_leaderboard_url(date: str) -> str:
    """
    Converts a date string into the Product Hunt daily leaderboard URL.

    Args:
        date: A date string in YYYY-MM-DD format, e.g. "2024-01-15"

    Returns:
        The full leaderboard URL, e.g.
        "https://www.producthunt.com/leaderboard/daily/2024/1/15"

    Why no leading zeros?
    Product Hunt's URL uses plain integers for month and day:
    /daily/2024/1/15  ✓  (correct)
    /daily/2024/01/15 ✗  (returns a 404)

    Python's datetime attributes (.month, .day) are plain integers,
    so f-string formatting produces the right result automatically.
    """

    # datetime.strptime parses a string into a datetime object using a format pattern.
    # %Y = 4-digit year, %m = 2-digit month, %d = 2-digit day
    # e.g. "2024-01-15" → datetime(2024, 1, 15)
    parsed = datetime.strptime(date, "%Y-%m-%d")

    # .year, .month, .day are plain integers on a datetime object.
    # Putting them directly in the f-string gives us 2024/1/15 (no leading zeros).
    return f"https://www.producthunt.com/leaderboard/daily/{parsed.year}/{parsed.month}/{parsed.day}"
