"""Gemini client with timeouts and retries for temporary failures."""

import os
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

MODEL = "gemini-3.5-flash-lite"

_client: genai.Client | None = None


def get_client() -> genai.Client:
    """Create the Gemini client once and reuse it."""
    global _client
    if _client is None:
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
        # 60s timeout so a request that never gets a reply fails and is retried instead of hanging.
        _client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=60_000))
    return _client


def _is_temporary(e: Exception) -> bool:
    """Errors worth retrying: rate limits, server errors, and network timeouts."""
    if isinstance(e, errors.ClientError):
        return e.code == 429  # rate limit; other 4xx (bad key, bad request) won't fix themselves
    if isinstance(e, errors.ServerError):
        return True           # 5xx: Google's side had a problem
    name = type(e).__name__
    return isinstance(e, (TimeoutError, ConnectionError)) or "Timeout" in name or "Connect" in name


def with_retry(call, retries: int = 5, wait_seconds: int = 30):
    """Run `call`, retrying temporary API failures after a pause."""
    for attempt in range(retries):
        try:
            return call()
        except Exception as e:
            if not _is_temporary(e) or attempt == retries - 1:
                raise
            print(f"Temporary Gemini error ({type(e).__name__}), retrying in {wait_seconds}s...")
            time.sleep(wait_seconds)


def generate(prompt: str, system: str, temperature: float = 0.0) -> str:
    """Send one prompt to Gemini and return the text reply."""
    response = with_retry(lambda: get_client().models.generate_content(
        model=MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=system, temperature=temperature),
    ))
    return (response.text or "").strip()
