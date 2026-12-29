from __future__ import annotations

import json
import re
from typing import Any

JSONLD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
META_PRICE_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:product:price:amount|og:price:amount)["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)

def _find_offer_prices(node: Any, out: list[float]) -> None:
    if isinstance(node, dict):
        t = node.get("@type")
        types = [t] if isinstance(t, str) else (t or [])
        if any(str(x).lower() in ("offer", "aggregateoffer") for x in types):
            for k in ("price", "lowPrice", "highPrice"):
                val = node.get(k)
                if val is not None:
                    try:
                        num = float(str(val).replace(",", "."))
                        if num > 0:
                            out.append(num)
                    except ValueError:
                        pass
        for v in node.values():
            _find_offer_prices(v, out)
    elif isinstance(node, list):
        for item in node:
            _find_offer_prices(item, out)

def extract_price_from_wp_item(wp_item: dict[str, Any]) -> float | None:
    yoast = wp_item.get("yoast_head_json") or {}
    schema = yoast.get("schema")
    prices: list[float] = []
    if schema is not None:
        _find_offer_prices(schema, prices)
    return min(prices) if prices else None

def extract_price_from_product_html(html_text: str) -> float | None:
    prices: list[float] = []
    for raw in JSONLD_RE.findall(html_text):
        try:
            data = json.loads(raw.strip())
            _find_offer_prices(data, prices)
        except Exception:
            continue
    if prices:
        return min(prices)

    m = META_PRICE_RE.search(html_text)
    if m:
        try:
            val = float(m.group(1).replace(",", "."))
            if val > 0:
                return val
        except ValueError:
            pass
    return None
