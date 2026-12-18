# app/services/config_utils.py
import math
from urllib.parse import urlparse


def parse_int(
    s: str,
    minimum: int | None = None,
    maximum: int | None = None,
) -> tuple[int | None, str | None]:
    try:
        v = int(s)
    except Exception:
        return None, "not an integer"
    if minimum is not None and v < minimum:
        return None, f"must be >= {minimum}"
    if maximum is not None and v > maximum:
        return None, f"must be <= {maximum}"
    return v, None


def parse_float(
    s: str,
    minimum: float | None = None,
    maximum: float | None = None,
) -> tuple[float | None, str | None]:
    try:
        v = float(s)
    except Exception:
        return None, "not a number"
    if not math.isfinite(v):
        return None, "must be a finite number"
    if minimum is not None and v < minimum:
        return None, f"must be >= {minimum}"
    if maximum is not None and v > maximum:
        return None, f"must be <= {maximum}"
    return v, None


def is_valid_form_url(value: str) -> bool:
    """Accept only absolute http(s) links; Telegram rejects other URL buttons."""
    parsed = urlparse(value)
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
        and not any(ch.isspace() for ch in value)
    )
