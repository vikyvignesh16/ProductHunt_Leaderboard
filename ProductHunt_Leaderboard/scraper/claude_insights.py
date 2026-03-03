"""
scraper/claude_insights.py

Single responsibility: given a product's name, tagline, and website URL,
call the Claude API and return a structured dict of 8 AI-generated insights.

If the Claude API call fails for any reason (network error, bad response,
rate limit, etc.), we return a dict with all 8 fields set to None so that
the scraper can still save the Product Hunt data for this product.
"""

import json
import logging
import os

import anthropic

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Null fallback — returned when Claude fails for any reason
# ---------------------------------------------------------------------------
# Defining the "empty" shape in one place means:
#   1. The caller always gets a dict with exactly the right 8 keys, even on failure
#   2. If we add a new field later, we only update this one constant
NULL_INSIGHTS: dict = {
    "claude_description": None,
    "sector": None,
    "how_it_works": None,
    "industry": None,
    "pricing": None,
    "uniqueness_factor": None,
    "gtm_friendly": None,
    "gtm_use_case": None,
}


# ---------------------------------------------------------------------------
# Prompt builder
# ---------------------------------------------------------------------------

def _build_prompt(name: str, tagline: str, website_url: str) -> str:
    """
    Builds the structured prompt we send to Claude.

    Why a separate function?
    Keeping the prompt text here makes it easy to read, tweak, and test
    independently of the API call logic. We can update the wording without
    touching the function that calls Claude.

    Prompt design rules (from cursorrules):
    - Direct and instructional — no filler language
    - Make no assumptions about the product
    - Request JSON output only — no markdown, no preamble, no explanation
    - Cover exactly the 8 required fields
    """
    return f"""You are analysing a product listed on Product Hunt.

Product name: {name}
Tagline: {tagline}
Website: {website_url}

Return a JSON object with exactly these 8 fields and no other text:

{{
  "claude_description": "What this product does in max 3 lines",
  "sector": "One of: B2B / B2C / D2C / B2B2C / Other",
  "how_it_works": "What it does and what problem it solves",
  "industry": "Target audience or ICP (ideal customer profile)",
  "pricing": "Pricing info as a string, or null if unavailable",
  "uniqueness_factor": "What makes it stand out in max 3 lines",
  "gtm_friendly": true or false,
  "gtm_use_case": "GTM engineering use case explanation, or null if gtm_friendly is false"
}}

Rules:
- Output raw JSON only. No markdown code fences, no explanation before or after.
- Do not invent pricing information. Set pricing to null if you are not sure.
- gtm_friendly is true if this product could be used in a go-to-market engineering workflow.
- gtm_use_case must be null when gtm_friendly is false.
"""


# ---------------------------------------------------------------------------
# Main function
# ---------------------------------------------------------------------------

def get_insights(name: str, tagline: str, website_url: str) -> dict:
    """
    Calls the Claude API and returns a dict of 8 AI-generated insights
    about the given product.

    Args:
        name        — product name, e.g. "Acme AI"
        tagline     — short tagline from Product Hunt, e.g. "The best AI tool"
        website_url — link to the product's own website

    Returns:
        A dict with exactly these keys:
            claude_description, sector, how_it_works, industry,
            pricing, uniqueness_factor, gtm_friendly, gtm_use_case

        If the API call fails or the response cannot be parsed,
        all 8 values are None (see NULL_INSIGHTS above).

    Why wrap everything in try/except?
    If Claude is down, rate-limits us, or returns malformed JSON, we don't
    want the entire scraping run to crash. We log the error and return nulls
    so the product is still saved with its Product Hunt data intact.
    """

    # Read the API key from the environment each time this is called.
    # main.py validates that it's non-empty at startup, so we trust it here.
    api_key = os.getenv("ANTHROPIC_API_KEY")

    try:
        # Create the Anthropic client. It uses api_key to authenticate.
        client = anthropic.Anthropic(api_key=api_key)

        logger.debug("Calling Claude API for product: %s", name)

        # messages.create() sends a prompt and returns a response.
        # model: claude-3-5-haiku is fast and cheap — good for structured extraction.
        # max_tokens: 1024 is plenty for a small JSON object.
        response = client.messages.create(
            model="claude-3-5-haiku-20241022",
            max_tokens=1024,
            messages=[
                {
                    "role": "user",
                    "content": _build_prompt(name, tagline, website_url),
                }
            ],
        )

        # response.content is a list of content blocks.
        # For a text response, the first block's .text attribute holds the string.
        raw_text = response.content[0].text.strip()

        logger.debug("Claude response received for product: %s", name)

        # json.loads() parses a JSON string into a Python dict.
        # If Claude returned anything other than valid JSON, this will raise
        # a json.JSONDecodeError, which we catch below.
        insights = json.loads(raw_text)

        # Validate that all 8 expected keys are present.
        # If Claude omitted a field, fill it in with None rather than
        # letting the caller deal with a KeyError later.
        for key in NULL_INSIGHTS:
            if key not in insights:
                logger.warning("Claude response missing field '%s' for product '%s'", key, name)
                insights[key] = None

        return insights

    except anthropic.RateLimitError:
        # 429 from Anthropic — we've hit the API rate limit.
        logger.warning("Claude API rate limit hit for product '%s'. Returning null insights.", name)
        return NULL_INSIGHTS.copy()

    except anthropic.APIError as e:
        # Any other Anthropic API error (auth failure, server error, etc.)
        logger.error("Claude API error for product '%s': %s", name, e)
        return NULL_INSIGHTS.copy()

    except json.JSONDecodeError as e:
        # Claude returned something that isn't valid JSON.
        logger.error("Could not parse Claude JSON response for product '%s': %s", name, e)
        return NULL_INSIGHTS.copy()

    except Exception as e:
        # Catch-all for anything unexpected (network timeout, etc.)
        logger.error("Unexpected error calling Claude for product '%s': %s", name, e)
        return NULL_INSIGHTS.copy()
