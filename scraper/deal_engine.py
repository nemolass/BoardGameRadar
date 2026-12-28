def classify_deal(current_price: float, historical_low: float | None) -> tuple[float, str]:
    if not historical_low or historical_low <= 0 or current_price <= 0:
        return 0.0, "none"
    pct_below_low = ((historical_low - current_price) / historical_low) * 100.0
    if pct_below_low > 20.0:
        return round(pct_below_low, 2), "great"
    if pct_below_low > 0.0:
        return round(pct_below_low, 2), "good"
    return 0.0, "none"
