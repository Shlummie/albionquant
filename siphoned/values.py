"""Small value helpers shared by the calculators and feeds."""
import math
import re


def as_number(value, default=None):
    """A finite float, or ``default`` for missing, boolean, text or infinite values."""
    if isinstance(value, bool):
        return default
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if math.isfinite(value) else default


def as_positive(value):
    value = as_number(value)
    return value if value is not None and value > 0 else None


def quote_age(stamp, now):
    """Seconds since an observation; None for missing times or clocks more than 5 s ahead."""
    stamp = as_number(stamp)
    if stamp is None or stamp <= 0 or stamp > now + 5:
        return None
    return max(0.0, now - stamp)


def is_fresh(stamp, now, max_age):
    age = quote_age(stamp, now)
    return age is not None and age <= max_age


def age_text(seconds):
    """Rounded plain-language age, e.g. "45 seconds", "12 minutes", "17 hours", "3 days"."""
    for unit, size, limit in (("second", 1, 90), ("minute", 60, 90 * 60), ("hour", 3600, 36 * 3600)):
        if seconds < limit:
            value = round(seconds / size)
            return f"{value} {unit}{'' if value == 1 else 's'}"
    value = round(seconds / 86400)
    return f"{value} day{'' if value == 1 else 's'}"


def location_id(value):
    """Game cluster ids are zero-padded (Thetford's market is "0007"); prices and this app use "7"."""
    text = str(value if value is not None else "").strip()
    return str(int(text)) if re.fullmatch(r"[0-9]+", text) else text
