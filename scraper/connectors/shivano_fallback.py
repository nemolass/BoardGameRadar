from __future__ import annotations

import html as html_lib
import re
from urllib.parse import urljoin

PRICE_NUM_RE = re.compile(r"\$\s*([0-9]{1,3}(?:[.,][0-9]{3})+|[0-9]+)")
LINK_RE = re.compile(
    r'<a[^>]+class="[^"]*product-name[^"]*"[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
TAG_RE = re.compile(r"<[^>]+>")

def _to_int_clp(raw: str | None) -> int | None:
    if not raw:
        return None
    digits = re.sub(r"[^\d]", "", raw)
    return int(digits) if digits else None

def parse_shivano_catalog_html(html_text: str, base_url: str = "https://shivano.cl") -> list[dict]:
    items: list[dict] = []
    seen_urls: set[str] = set()

    # Quita el modal del carrito para no capturar spans vacíos con clase product-name
    cleaned = re.sub(r'<[^>]*id=["\']layer_cart[^"\']*["\'][^>]*>.*?</(?:div|section)>', " ", html_text, flags=re.I | re.S)

    blocks = re.findall(
        r'(<(?:li|div|article)[^>]*class="[^"]*(?:ajax_block_product|product-content|products-block)[^"]*"[^>]*>.*?</(?:li|div|article)>)',
        cleaned,
        re.IGNORECASE | re.DOTALL,
    )
    pool = blocks if len(blocks) >= 3 else [cleaned]

    for block in pool:
        for href, raw_title in LINK_RE.findall(block):
            url = urljoin(base_url, html_lib.unescape(href.strip()))
            if url in seen_urls:
                continue
            title = re.sub(r"\s+", " ", TAG_RE.sub(" ", html_lib.unescape(raw_title))).strip()
            if not title:
                continue

            price_box_m = re.search(
                r'<[^>]*class="[^"]*price-box[^"]*"[^>]*>(.*?)</(?:div|span|p)>',
                block,
                re.IGNORECASE | re.DOTALL,
            )
            price_scope = price_box_m.group(1) if price_box_m else block
            price_m = PRICE_NUM_RE.search(html_lib.unescape(TAG_RE.sub(" ", price_scope)))
            price = _to_int_clp(price_m.group(1) if price_m else None)

            seen_urls.add(url)
            items.append({
                "title": title,
                "url": url,
                "price": price,
                "source": "shivano_html_fallback",
            })
    return items
