from __future__ import annotations

import json
import re
import ssl
import urllib.request
from typing import Any

LOC_RE = re.compile(r"<loc>(.*?)</loc>", re.IGNORECASE | re.DOTALL)
JSONLD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)

def _fetch_text(url: str, timeout: float = 20.0) -> str | None:
    ctx = ssl._create_unverified_context()
    headers = {"User-Agent": "curl/8.5.0", "Accept": "*/*"}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            if r.status == 200:
                return r.read().decode("utf-8", errors="replace")
    except Exception:
        return None
    return None

def fetch_gato_arcano_urls(max_urls: int = 5000) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    queue = [
        "https://gatoarcano.cl/wp-sitemap.xml",
        "https://gatoarcano.cl/sitemap_index.xml",
    ]
    visited_sm: set[str] = set()

    while queue and len(urls) < max_urls:
        sm_url = queue.pop(0)
        if sm_url in visited_sm:
            continue
        visited_sm.add(sm_url)
        xml_text = _fetch_text(sm_url)
        if not xml_text:
            continue
        for loc in (m.strip() for m in LOC_RE.findall(xml_text)):
            low = loc.lower()
            if low.endswith(".xml"):
                if "product" in low or "sitemap-posts-product" in low:
                    queue.append(loc)
            else:
                if "/product/" in loc and loc not in seen:
                    seen.add(loc)
                    urls.append(loc)
                    if len(urls) >= max_urls:
                        break
    return urls

def parse_gato_arcano_product_html(html_text: str) -> dict[str, Any]:
    title: str | None = None
    price: float | None = None

    for raw in JSONLD_RE.findall(html_text):
        try:
            data = json.loads(raw.strip())
        except Exception:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            graph = node.get("@graph") if isinstance(node.get("@graph"), list) else [node]
            for g in graph:
                if not isinstance(g, dict):
                    continue
                t = g.get("@type")
                types = [t] if isinstance(t, str) else (t or [])
                if any(str(x).lower() == "product" for x in types):
                    title = title or g.get("name")
                    offers = g.get("offers")
                    offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
                    for o in offer_list:
                        if isinstance(o, dict):
                            p = o.get("price") or o.get("lowPrice")
                            if p is not None:
                                try:
                                    val = float(str(p).replace(",", "."))
                                    if val > 0:
                                        price = val if price is None else min(price, val)
                                except ValueError:
                                    pass
    return {"title": title, "price": price}
