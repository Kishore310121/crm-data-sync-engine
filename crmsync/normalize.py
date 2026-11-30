"""Value normalisers. Each returns the clean value or raises ValueError with a readable reason.

Spreadsheets are typed by humans, so " mumbai ", "MUMBAI" and "Mumbai" must compare equal, and
"98450 12345", "+91-9845012345" and "09845012345" are the same phone number.
"""
from __future__ import annotations

import re

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_SPACES = re.compile(r"\s+")


def is_blank(value) -> bool:
    return value is None or (isinstance(value, float) and value != value) or str(value).strip() == ""


def text(value) -> str:
    return _SPACES.sub(" ", str(value)).strip()


def title(value) -> str:
    return " ".join(part.capitalize() for part in text(value).split(" "))


def email(value) -> str:
    cleaned = text(value).lower()
    if not EMAIL_RE.match(cleaned):
        raise ValueError(f"'{value}' is not a valid email address")
    return cleaned


def phone_in(value) -> str:
    """Indian mobile/landline to E.164: +91 followed by 10 digits."""
    if isinstance(value, float) and value.is_integer():  # Excel hands numbers back as floats
        value = int(value)
    digits = re.sub(r"\D", "", str(value))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 10:
        raise ValueError(f"'{value}' is not a 10-digit Indian phone number")
    return "+91" + digits


def money_inr(value) -> float:
    """Accepts 150000, '1,50,000', '₹1.5L', '2 Cr', '75K'."""
    if isinstance(value, (int, float)):
        return float(value)
    raw = text(value).replace("₹", "").replace("Rs.", "").replace("Rs", "").replace(",", "").strip()
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(cr|crore|l|lakh|lakhs|k)?", raw, flags=re.IGNORECASE)
    if not match:
        raise ValueError(f"'{value}' is not an amount")
    number, unit = float(match.group(1)), (match.group(2) or "").lower()
    multiplier = {"cr": 1e7, "crore": 1e7, "l": 1e5, "lakh": 1e5, "lakhs": 1e5, "k": 1e3}.get(unit, 1)
    amount = round(number * multiplier, 2)
    if amount < 0:
        raise ValueError(f"'{value}' is negative")
    return amount


def enum(value, allowed: tuple[str, ...], synonyms: dict[str, str]) -> str:
    cleaned = text(value)
    lowered = cleaned.lower()
    for option in allowed:
        if option.lower() == lowered:
            return option
    if lowered in synonyms:
        return synonyms[lowered]
    raise ValueError(f"'{cleaned}' is not one of: {', '.join(allowed)}")
