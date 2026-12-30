from __future__ import annotations

import html as _html
import json
import re
from urllib.parse import urljoin
import httpx

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-CL,es;q=0.9,en;q=0.8",
}

LOC_RE = re.compile(r"<loc>(.*?)</loc>", re.I | re.S)
JSONLD_RE = re.compile(r"<script[^>]+type=[\x22\x27]application/ld\+json[\x22\x27][^>]*>(.*?)</script>", re.I | re.S)


def parse_clp_price(raw: object) -> float | None:
    if raw is None:
        return None
    cleaned = re.sub(r"[^0-9,.]", "", str(raw)).strip()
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


def _extract_locs(client: httpx.Client, url: str) -> list[str]:
    try:
        r = client.get(url)
        if r.status_code != 200 or not r.text:
            return []
        return [_html.unescape(x.strip()) for x in LOC_RE.findall(r.text)]
    except Exception:
        return []


def discover_product_urls(store_name: str, max_urls: int = 120, timeout: float = 15.0) -> list[str]:
    key = store_name.strip().lower()
    urls: list[str] = []
    seen: set[str] = set()

    def add(u: str) -> None:
        if u and u not in seen and len(urls) < max_urls:
            seen.add(u)
            urls.append(u)

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=timeout) as client:
        if key == "updown":
            for loc in _extract_locs(client, "https://www.updown.cl/product-sitemap.xml"):
                if ("/producto/" in loc or "/product/" in loc) and not loc.rstrip("/").endswith("/tags"):
                    add(loc)
            if not urls:
                for page in range(1, 6):
                    if len(urls) >= max_urls:
                        break
                    shop_url = "https://www.updown.cl/shop/" if page == 1 else f"https://www.updown.cl/shop/page/{page}/"
                    try:
                        r_shop = client.get(shop_url)
                        if r_shop.status_code != 200 or not r_shop.text:
                            break
                        for href in re.findall(r"href=[\x22\x27]([^\x22\x27]+)[\x22\x27]", r_shop.text, re.I):
                            full = urljoin("https://www.updown.cl", href)
                            if "/producto/" in full and not full.rstrip("/").endswith("/tags"):
                                add(full)
                    except Exception:
                        break
        elif key == "vortex":
            sitemaps = _extract_locs(client, "https://vortexjuegos.cl/sitemap.xml")
            prod_sitemaps = [s for s in sitemaps if "product" in s.lower()] or sitemaps
            for sm in prod_sitemaps:
                for loc in _extract_locs(client, sm):
                    if not loc.endswith(".xml") and not loc.rstrip("/").endswith("vortexjuegos.cl"):
                        add(loc)
        elif key == "dr juegos":
            base = "https://www.drjuegos.cl"
            sm_locs = _extract_locs(client, base + "/1_index_sitemap.xml")
            for sm in sm_locs:
                if sm.endswith(".xml"):
                    for loc in _extract_locs(client, sm):
                        if loc.endswith(".html") and re.search(r"/\d+-[a-z0-9-]+\.html$", loc, re.I):
                            add(loc)
            if not urls:
                r = client.get(base + "/")
                for href in re.findall(r"href=[\x22\x27]([^\x22\x27]+)[\x22\x27]", r.text or "", re.I):
                    full = urljoin(base, href)
                    if re.search(r"/[a-z0-9-]+/\d+-[a-z0-9-]+\.html$", full, re.I):
                        add(full)
        elif key == "shivano":
            base = "https://shivano.cl"
            seed_pages = [base + "/"]
            r_home = client.get(base + "/")
            for href in re.findall(r"href=[\x22\x27]([^\x22\x27]+)[\x22\x27]", r_home.text or "", re.I):
                full = urljoin(base, href)
                if re.search(r"/\d+-[a-z0-9-]+\.html$", full, re.I):
                    add(full)
                elif re.search(r"/\d+-[a-z0-9-]+$", full, re.I) and full not in seed_pages and len(seed_pages) < 6:
                    seed_pages.append(full)
            for page in seed_pages[1:]:
                if len(urls) >= max_urls:
                    break
                r_cat = client.get(page)
                for href in re.findall(r"href=[\x22\x27]([^\x22\x27]+)[\x22\x27]", r_cat.text or "", re.I):
                    full = urljoin(base, href)
                    if re.search(r"/\d+-[a-z0-9-]+\.html$", full, re.I):
                        add(full)
    return urls


def parse_product_page(html_text: str, source_url: str) -> dict[str, object]:
    title: str | None = None
    price: float | None = None
    product_url = source_url

    m_can = re.search(
        r"<link[^>]+rel=[\x22\x27][^\x22\x27]*canonical[^\x22\x27]*[\x22\x27][^>]*href=[\x22\x27]([^\x22\x27]+)[\x22\x27]",
        html_text,
        re.I,
    )
    if m_can:
        product_url = _html.unescape(m_can.group(1).strip())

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
                    if isinstance(g.get("url"), str) and g["url"].startswith("http"):
                        product_url = g["url"]
                    offers = g.get("offers")
                    offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
                    for o in offer_list:
                        if isinstance(o, dict):
                            p = parse_clp_price(o.get("price") or o.get("lowPrice"))
                            if p is not None:
                                price = p if price is None else min(price, p)

    if not title:
        m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html_text, re.I | re.S)
        if m_h1:
            txt = _html.unescape(re.sub(r"<[^>]+>", " ", m_h1.group(1)))
            title = re.sub(r"\s+", " ", txt).strip() or None

    if price is None:
        bdi_matches = re.findall(r"woocommerce-Price-amount[^>]*>.*?<bdi[^>]*>(.*?)</bdi>", html_text, re.I | re.S)
        prices = [v for b in bdi_matches if (v := parse_clp_price(_html.unescape(re.sub(r"<[^>]+>", " ", b)))) is not None]
        if prices:
            price = min(prices)

    if price is None:
        m_meta = re.search(
            r"(?:itemprop=[\x22\x27]price[\x22\x27][^>]*content=[\x22\x27]([^\x22\x27]+)[\x22\x27]|data-price-amount=[\x22\x27]([^\x22\x27]+)[\x22\x27])",
            html_text,
            re.I,
        )
        if m_meta:
            raw_p = m_meta.group(1) or m_meta.group(2)
            price = parse_clp_price(raw_p)

    if price is None:
        patterns = [
            r"id=[\x22\x27]our_price_display[\x22\x27][^>]*>([^<]+)<",
            r"class=[\x22\x27][^\x22\x27]*price[^\x22\x27]*[\x22\x27][^>]*>\s*\$?\s*([0-9.,]+)",
            r"\$\s*([0-9]{1,3}(?:[.,][0-9]{3})+)",
        ]
        for pat in patterns:
            m = re.search(pat, html_text, re.I | re.S)
            if m:
                parsed = parse_clp_price(m.group(1))
                if parsed is not None:
                    price = parsed
                    break

    return {"title": title, "price": price, "product_url": product_url}
