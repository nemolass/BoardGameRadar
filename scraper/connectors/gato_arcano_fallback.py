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

def _parse_clp_price(raw: str) -> float | None:
    import re

    cleaned = re.sub(r"[^0-9,.]", "", raw or "").strip()
    if not cleaned:
        return None
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
        cleaned = re.sub(r"[.,]", "", cleaned)
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        val = float(cleaned)
        return val if val > 0 else None
    except ValueError:
        return None


def parse_gato_arcano_product_html(html_text: str) -> dict[str, Any]:
    import html as _html
    import re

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
                if any(str(x).lower() in ("product", "individualproduct", "someproducts") for x in types):
                    title = title or g.get("name")
                    offers = g.get("offers")
                    offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
                    for o in offer_list:
                        if isinstance(o, dict):
                            p_val = o.get("price") or o.get("lowPrice")
                            if p_val is not None:
                                parsed = _parse_clp_price(str(p_val))
                                if parsed is not None:
                                    price = parsed if price is None else price

    if not title:
        q = r"[\x22\x27]"
        m_h1 = re.search(
            r"<h1[^>]*class=" + q + r"[^\x22\x27]*product_title[^\x22\x27]*" + q + r"[^>]*>(.*?)</h1>",
            html_text,
            re.I | re.S,
        )
        if not m_h1:
            m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html_text, re.I | re.S)
        if m_h1:
            txt = _html.unescape(re.sub(r"<[^>]+>", " ", m_h1.group(1)))
            title = re.sub(r"\s+", " ", txt).strip() or None

    if price is None:
        q = r"[\x22\x27]"
        m_summary = re.search(
            r"<div[^>]*class=" + q + r"[^\x22\x27]*summary entry-summary[^\x22\x27]*" + q + r"[^>]*>(.*?)</div>",
            html_text,
            re.I | re.S,
        )
        scope = m_summary.group(1) if m_summary else html_text
        bdi_matches = re.findall(
            r"woocommerce-Price-amount[^>]*>.*?<bdi[^>]*>(.*?)</bdi>",
            scope,
            re.I | re.S,
        )
        prices = [
            v
            for raw_bdi in bdi_matches
            if (v := _parse_clp_price(_html.unescape(re.sub(r"<[^>]+>", " ", raw_bdi)))) is not None
        ]
        if prices:
            plausible = [p for p in prices if p >= 5000]
            price = min(plausible) if plausible else prices[0]

    return {"title": title, "price": price}

