"""Exact arithmetic reconciliation for operator-selected two-period gross margins."""
from fractions import Fraction
import re

from .store import WorkError, digest, identifier, reference

AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,14})(?:\.[0-9]{1,6})?")
PERCENT = re.compile(r"-?(?:0|[1-9][0-9]{0,21})(?:\.[0-9]{1,2})?")
CURRENCY = re.compile(r"[A-Z]{3}")
METHOD = "gross_margin_two_period_v1"


def normalize(fixture):
    if not isinstance(fixture, dict) or set(fixture) != {"source_url", "currency", "scale", "periods"}:
        raise WorkError("Margin input requires source_url, currency, scale and periods")
    url = fixture["source_url"]
    if not isinstance(url, str):
        raise WorkError("Invalid margin source URL")
    url = reference(url)
    currency = fixture["currency"]
    scale = fixture["scale"]
    if not isinstance(currency, str) or not CURRENCY.fullmatch(currency) or scale not in ("units", "thousands", "millions"):
        raise WorkError("Declare one currency code and one amount scale for both periods")
    periods = fixture["periods"]
    if not isinstance(periods, list) or len(periods) != 2:
        raise WorkError("Supply two ordered periods (baseline first, comparison second)")
    rows = []
    for item in periods:
        if not isinstance(item, dict) or set(item) != {"period", "revenue", "cost_of_revenue"}:
            raise WorkError("A period requires period, revenue and cost_of_revenue only")
        period = identifier(item["period"], "period")
        amounts = []
        for key in ("revenue", "cost_of_revenue"):
            amount = item[key]
            if not isinstance(amount, str) or not AMOUNT.fullmatch(amount):
                raise WorkError("Enter nonnegative exact decimal strings; no floats, signs, or currency symbols")
            amounts.append(amount)
        if Fraction(amounts[0]) <= 0:
            raise WorkError("Revenue must be positive in each period")
        rows.append({"period": period, "revenue": amounts[0], "cost_of_revenue": amounts[1]})
    if rows[0]["period"] == rows[1]["period"]:
        raise WorkError("Use distinct periods")
    inputs = {"source_url": url, "currency": currency, "scale": scale, "periods": rows}
    return {"method": METHOD, "input": inputs, "input_sha256": digest(inputs)}


def _round_hundredth(value):
    # Rounding half away from zero once, using exact rational values.
    scaled = abs(value) * 100 + Fraction(1, 2)
    whole = scaled.numerator // scaled.denominator
    return -whole if value < 0 else whole


def _format_hundredth(value):
    whole = abs(value)
    return f"{'-' if value < 0 else ''}{whole // 100}.{whole % 100:02d}"


def _parse_claim(value):
    if not isinstance(value, str) or not PERCENT.fullmatch(value):
        raise WorkError("Percentage and percentage-point claims must be decimal strings with up to two places")
    return int(Fraction(value) * 100)


def check(gate, claims):
    if not isinstance(claims, dict) or set(claims) != {"margins_pct", "change_pp"}:
        raise WorkError("Margin result requires numeric_claims with margins_pct and change_pp")
    rows = gate["input"]["periods"]
    names = [r["period"] for r in rows]
    reported = claims["margins_pct"]
    if not isinstance(reported, dict) or set(reported) != set(names):
        raise WorkError("Report a margin for each of the two exact declared periods")
    rates = []
    for row in rows:
        revenue = Fraction(row["revenue"])
        rates.append((revenue - Fraction(row["cost_of_revenue"])) * 100 / revenue)
    calculated = [_round_hundredth(rate) for rate in rates]
    delta = _round_hundredth(rates[1] - rates[0])
    reported_margins = [_parse_claim(reported[name]) for name in names]
    reported_delta = _parse_claim(claims["change_pp"])
    mismatches = [name for name, actual, expected in zip(names, reported_margins, calculated) if actual != expected]
    if reported_delta != delta:
        mismatches.append("change_pp")
    return {
        "status": "mismatch" if mismatches else "passed",
        "scope": "arithmetic_only_not_source_verified",
        "method": gate["method"], "input_sha256": gate["input_sha256"],
        "source_url": gate["input"]["source_url"],
        "margins_pct": dict(zip(names, map(_format_hundredth, calculated))),
        "change_pp": _format_hundredth(delta), "mismatches": mismatches,
    }
