import re
import httpx

from .base import ScrapedItem


class PrestaShopConnector:
    def fetch_items(self, root_url: str, config: dict) -> list[ScrapedItem]:
        base = root_url.rstrip("/")
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) BoardGameRadar/1.0",
            "Accept": "text/html,application/xhtml+xml",
        }
        items: list[ScrapedItem] = []

        with httpx.Client(timeout=25.0, headers=headers, follow_redirects=True) as client:
            for path in ("/buscar?controller=search&s=juego", "/"):
                res = client.get(f"{base}{path}")
                if res.status_code != 200:
                    print(f"[HTTP] {base}{path}: {res.status_code}")
                    continue
                html = res.text
                # Busca enlaces de producto con precio cercano de forma conservadora
                matches = re.findall(
                    r'<article[^>]*class="[^"]*product-miniature[^"]*"[^>]*>(.*?)</article>',
                    html,
                    flags=re.DOTALL | re.IGNORECASE,
                )
                print(f"[HTML] {base}{path}: {len(matches)} bloques product-miniature")
                for block in matches:
                    link_m = re.search(r'href="([^"]+)"', block)
                    title_m = re.search(r'class="[^"]*product-title[^"]*"[^>]*>\s*<a[^>]*>([^<]+)<', block, flags=re.IGNORECASE)
                    price_m = re.search(r'class="[^"]*price[^"]*"[^>]*>\s*\$?\s*([0-9.]+)', block, flags=re.IGNORECASE)
                    if not (link_m and title_m and price_m):
                        continue
                    title = title_m.group(1).strip()
                    url = link_m.group(1).strip()
                    price = float(price_m.group(1).replace(".", ""))
                    low_blob = title.lower()
                    items.append(
                        ScrapedItem(
                            title=title,
                            product_url=url,
                            external_id=url,
                            price=price,
                            compare_at_price=None,
                            in_stock=True,
                            is_preorder="preventa" in low_blob or "pre-venta" in low_blob,
                            is_listed_sale=False,
                            language="en" if ("ingles" in low_blob or "inglés" in low_blob) else "es",
                        )
                    )
                if items:
                    break

        needs_fb = (not items) or all((getattr(x, "price", 0) or 0) <= 0 for x in items)
        if needs_fb and any(k in base.lower() for k in ("drjuegos.cl", "shivano.cl")):
            # --- PRESTASHOP_SITEMAP_FALLBACK_HOOK ---
            try:
                import hashlib, time as _time
                import httpx
                from connectors import ScrapedItem
                from connectors.store_fallbacks import discover_product_urls, parse_product_page, HEADERS as FB_HEADERS
                store_key = "dr juegos" if "drjuegos.cl" in base.lower() else "shivano"
                t_fb = _time.monotonic()
                max_urls = int((config or {}).get("fallback_max_urls") or 120)
                print(f"[FALLBACK] {store_key}: iniciando sitemap/HTML (max_urls={max_urls})", flush=True)
                urls = discover_product_urls(store_key, max_urls=max_urls)
                fb_items = []
                with httpx.Client(headers=FB_HEADERS, follow_redirects=True, timeout=12.0) as fb_client:
                    for u in urls:
                        if _time.monotonic() - t_fb > 120:
                            break
                        try:
                            resp = fb_client.get(u)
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
                print(f"[FALLBACK] {store_key}: {len(fb_items)}/{len(urls)} productos en {_time.monotonic()-t_fb:.1f}s", flush=True)
                if fb_items:
                    return fb_items
            except Exception as exc:
                print(f"[WARN] {base} fallback error: {exc}", flush=True)
        return items