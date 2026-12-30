import re
import time
import httpx

from .base import ScrapedItem


def _parse_price(raw_price, minor_unit: int = 0) -> float:
    if raw_price is None:
        return 0.0
    if isinstance(raw_price, (int, float)):
        val = float(raw_price)
        return val / (10 ** minor_unit) if minor_unit > 0 else val
    text = str(raw_price).strip()
    digits = re.sub(r"[^0-9.,]", "", text)
    if not digits:
        return 0.0
    if minor_unit > 0 and digits.isdigit():
        return float(digits) / (10 ** minor_unit)
    cleaned = digits.replace(".", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _extract_price_from_html(html: str) -> tuple[float, float | None, bool]:
    m_price = re.search(r'"price"\s*:\s*"?([0-9]+(?:[.,][0-9]+)?)"?', html)
    price = _parse_price(m_price.group(1)) if m_price else 0.0
    if price <= 0:
        m_span = re.search(
            r'class="[^"]*woocommerce-Price-amount[^"]*"[^>]*>.*?<bdi[^>]*>[^0-9]*([0-9.,]+)',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if m_span:
            price = _parse_price(m_span.group(1))
    in_stock = ("out-of-stock" not in html.lower()) and ("agotado" not in html.lower())
    return price, None, in_stock


def _safe_get_json_list(client: httpx.Client, url: str, params: dict, label: str) -> tuple[int, list | None]:
    headers_alt = {
        "Accept": "application/json, text/plain, */*",
        "Referer": url.split("/wp-json/")[0] + "/",
    }
    for attempt in range(1, 4):
        try:
            res = client.get(url, params=params, headers=headers_alt if attempt > 1 else None)
        except httpx.HTTPError as exc:
            print(f"[ERR] {label} attempt={attempt}: {exc}")
            time.sleep(1.5 * attempt)
            continue

        code = res.status_code
        if code in (429, 500, 502, 503, 504):
            retry_after = res.headers.get("Retry-After")
            delay = float(retry_after) if retry_after and retry_after.replace(".", "", 1).isdigit() else (1.5 * attempt)
            time.sleep(min(delay, 10.0))
            continue

        if code != 200:
            return code, None

        ctype = (res.headers.get("content-type") or "").lower()
        body_start = res.text.lstrip()[:20]
        if "json" not in ctype and body_start.startswith("<"):
            print(f"[WARN] {label} devolvio HTML en vez de JSON (ct={ctype})")
            return 200, None

        try:
            data = res.json()
        except ValueError as exc:
            print(f"[WARN] {label} JSON invalido: {exc}")
            return 200, None

        if isinstance(data, list):
            return 200, data
        return 200, None

    return 0, None


class WooCommerceConnector:
    def fetch_items(self, root_url: str, config: dict) -> list[ScrapedItem]:
        base = root_url.rstrip("/")
        items: list[ScrapedItem] = []
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-CL,es;q=0.9,en;q=0.8",
        }

        with httpx.Client(timeout=25.0, headers=headers, follow_redirects=True) as client:
            # 1) Store API pública
            store_api_ok = False
            page = 1
            while page <= 25:
                code, products = _safe_get_json_list(
                    client,
                    f"{base}/wp-json/wc/store/v1/products",
                    {"per_page": 100, "page": page},
                    f"{base} store-api p{page}",
                )
                if code != 200 or products is None:
                    if code != 200:
                        print(f"[HTTP] {base} store-api page={page}: {code}")
                    store_api_disconnected = (page == 1 and code == 0)
                    break
                if not products:
                    if page == 1:
                        break
                    store_api_ok = True
                    break
                store_api_ok = True

                for p in products:
                    prices = p.get("prices") or {}
                    minor_unit = int(prices.get("currency_minor_unit") or 0)
                    price = _parse_price(prices.get("price"), minor_unit)
                    regular = _parse_price(prices.get("regular_price"), minor_unit)
                    compare_val = regular if regular > price else None

                    title = re.sub(r"<[^>]+>", "", str(p.get("name") or "")).strip()
                    cats = " ".join(c.get("name", "") for c in (p.get("categories") or []))
                    text_blob = f"{title} {cats}".lower()

                    items.append(
                        ScrapedItem(
                            title=title,
                            product_url=str(p.get("permalink") or base),
                            external_id=str(p.get("id") or ""),
                            price=price,
                            compare_at_price=compare_val,
                            in_stock=bool(p.get("is_in_stock", False)),
                            is_preorder="preventa" in text_blob or "pre-venta" in text_blob,
                            is_listed_sale=bool(compare_val and compare_val > price),
                            language="en" if ("ingles" in text_blob or "inglés" in text_blob or "english" in text_blob) else "es",
                        )
                    )

                if len(products) < 100:
                    break
                page += 1

            if store_api_ok and items:
                return items

            store_api_disconnected = False
            # 2) Fallback: WP REST API /wp/v2/product
            max_pages = int((config or {}).get("wp_v2_max_pages", 10))
            fetch_html_prices = bool((config or {}).get("fetch_html_prices", False))
            for page in range(1, max_pages + 1):
                code, products = _safe_get_json_list(
                    client,
                    f"{base}/wp-json/wp/v2/product",
                    {"per_page": 50, "page": page},
                    f"{base} wp/v2 p{page}",
                )
                if code != 200 or not products:
                    if code not in (200, 400):
                        print(f"[HTTP] {base} wp/v2 page={page}: {code}")
                    if page == 1 and code == 0 and store_api_disconnected:
                        break
                    break

                for p in products:
                    raw_title = ((p.get("title") or {}).get("rendered")) or ""
                    title = re.sub(r"<[^>]+>", "", str(raw_title)).strip()
                    url = str(p.get("link") or base)
                    ext_id = str(p.get("id") or url)
                    blob = title.lower()

                    price = 0.0
                    compare_val = None
                    in_stock = True
                    if fetch_html_prices and url.startswith("http"):
                        try:
                            pr = client.get(url)
                            if pr.status_code == 200:
                                price, compare_val, in_stock = _extract_price_from_html(pr.text)
                        except Exception:
                            pass

                    items.append(
                        ScrapedItem(
                            title=title,
                            product_url=url,
                            external_id=ext_id,
                            price=price,
                            compare_at_price=compare_val,
                            in_stock=in_stock,
                            is_preorder="preventa" in blob or "pre-venta" in blob,
                            is_listed_sale=False,
                            language="en" if ("ingles" in blob or "inglés" in blob or "english" in blob) else "es",
                        )
                    )

                if len(products) < 50:
                    break

        if not items and "gatoarcano.cl" in base.lower():
            # --- GATO_ARCANO_FALLBACK_HOOK ---
            try:
                import hashlib, time as _time
                from connectors.gato_arcano_fallback import (
                    fetch_gato_arcano_urls,
                    parse_gato_arcano_product_html,
                    _fetch_text,
                )
                t_fb = _time.monotonic()
                max_urls = int((config or {}).get("fallback_max_urls") or 120)
                print(f"[FALLBACK] Gato Arcano: iniciando sitemap/HTML (max_urls={max_urls})", flush=True)
                urls = fetch_gato_arcano_urls(max_urls=max_urls)
                print(f"[FALLBACK] Gato Arcano: {len(urls)} URLs en {_time.monotonic()-t_fb:.1f}s", flush=True)
                parsed_ok = 0
                for i, url in enumerate(urls, 1):
                    if _time.monotonic() - t_fb > 120:
                        print(f"[FALLBACK] Gato Arcano: corte por presupuesto de tiempo en {i-1}/{len(urls)}", flush=True)
                        break
                    html_text = _fetch_text(url, timeout=8.0)
                    if not html_text:
                        continue
                    parsed = parse_gato_arcano_product_html(html_text) or {}
                    title = (parsed.get("title") or "").strip()
                    if not title:
                        slug = url.rstrip("/").split("/")[-1].replace("-", " ").strip()
                        title = slug.title() if slug else url
                    raw_price = parsed.get("price")
                    if raw_price is None:
                        continue
                    price = float(raw_price)
                    if price <= 0:
                        continue
                    parsed_ok += 1
                    ext_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
                    text_blob = f"{title} {url}".lower()
                    items.append(
                        ScrapedItem(
                            title=title,
                            product_url=url,
                            external_id=ext_id,
                            price=price,
                            compare_at_price=None,
                            in_stock=True,
                            is_preorder="preventa" in text_blob or "pre-venta" in text_blob,
                            is_listed_sale=False,
                            language="en" if ("ingles" in text_blob or "english" in text_blob) else "es",
                        )
                    )
                print(f"[FALLBACK] Gato Arcano: {len(items)} productos (parsed_ok={parsed_ok}, {_time.monotonic()-t_fb:.1f}s)", flush=True)
            except Exception as exc:
                print(f"[WARN] Gato Arcano fallback error: {exc}", flush=True)
        no_price_ratio = (sum(1 for x in items if (getattr(x, "price", 0) or 0) <= 0) / len(items)) if items else 1.0
        needs_fb = (not items) or all((getattr(x, "price", 0) or 0) <= 0 for x in items) or (
            "updown.cl" in base.lower() and len(items) >= 10 and no_price_ratio >= 0.5
        )
        if needs_fb and any(k in base.lower() for k in ("updown.cl", "vortexjuegos.cl")):
            # --- STORE_SITEMAP_FALLBACK_HOOK ---
            try:
                import hashlib, time as _time
                from connectors.store_fallbacks import discover_product_urls, parse_product_page, HEADERS as FB_HEADERS
                store_key = "updown" if "updown.cl" in base.lower() else "vortex"
                t_fb = _time.monotonic()
                max_urls = int((config or {}).get("fallback_max_urls") or 120)
                print(f"[FALLBACK] {store_key}: iniciando sitemap/HTML (max_urls={max_urls})", flush=True)
                urls = discover_product_urls(store_key, max_urls=max_urls)
                import random
                fb_items = []
                blocked_streak = 0
                status_counts = {}
                with httpx.Client(headers=FB_HEADERS, follow_redirects=True, timeout=12.0) as fb_client:
                    for idx, u in enumerate(urls):
                        if _time.monotonic() - t_fb > 120:
                            break
                        if idx > 0 and store_key in ("updown", "vortex"):
                            _time.sleep(random.uniform(0.6, 1.4))
                        try:
                            resp = fb_client.get(u)
                            status_counts[resp.status_code] = status_counts.get(resp.status_code, 0) + 1
                            if resp.status_code in (403, 429):
                                blocked_streak += 1
                                if blocked_streak >= 3:
                                    print(f"[FALLBACK] {store_key}: corte temprano tras {blocked_streak} bloqueos ({resp.status_code})", flush=True)
                                    break
                                continue
                            blocked_streak = 0
                            if resp.status_code != 200 or not resp.text:
                                continue
                            parsed = parse_product_page(resp.text, u)
                            raw_price = parsed.get("price")
                            if raw_price is None or float(raw_price) <= 0:
                                continue
                            p_url = str(parsed.get("product_url") or u)
                            title = (str(parsed.get("title") or "").strip()) or p_url.rstrip("/").split("/")[-1].replace("-", " ").title()
                            blob = f"{title} {p_url}".lower()
                            fb_items.append(
                                ScrapedItem(
                                    title=title,
                                    product_url=p_url,
                                    external_id=hashlib.sha1(p_url.encode("utf-8")).hexdigest()[:16],
                                    price=float(raw_price),
                                    compare_at_price=None,
                                    in_stock=True,
                                    is_preorder="preventa" in blob or "pre-venta" in blob,
                                    is_listed_sale=False,
                                    language="en" if ("ingles" in blob or "english" in blob) else "es",
                                )
                            )
                        except Exception:
                            continue
                print(f"[FALLBACK] {store_key}: {len(fb_items)}/{len(urls)} productos en {_time.monotonic()-t_fb:.1f}s statuses={status_counts}", flush=True)
                if fb_items:
                    return fb_items
            except Exception as exc:
                print(f"[WARN] {base} fallback error: {exc}", flush=True)
        return items
