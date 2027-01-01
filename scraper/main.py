import re
import html
import json
import os
import time
from pathlib import Path
import httpx

from connectors import PrestaShopConnector, ShopifyConnector, WooCommerceConnector
from deal_engine import classify_deal
# --- BOARDGAME_RADAR_FALLBACK_PATCH ---
try:
    from connectors.updown_fallback import extract_price_from_product_html, extract_price_from_wp_item  # type: ignore
except Exception:
    extract_price_from_product_html = None
    extract_price_from_wp_item = None
from normalizer import slugify_game

ROOT = Path(__file__).resolve().parent
PRICE_HISTORY_BATCH_SIZE = 300
GAME_CACHE: dict[str, dict] = {}


def rest_headers(service_key: str, *, prefer: str = "resolution=merge-duplicates,return=representation") -> dict[str, str]:
    return {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }


def request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_payload: object = None,
    params: dict | None = None,
    retries: int = 4,
    base_delay: float = 1.5,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = client.request(method, url, headers=headers, json=json_payload, params=params)
            retry_202_max = int(os.environ.get('RETRY_202_ATTEMPTS', '2'))
            delay_202 = float(os.environ.get('RETRY_202_DELAY', '2.0'))
            if resp.status_code == 202 and attempt < min(retries - 1, retry_202_max):
                time.sleep(delay_202 * (attempt + 1))
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(base_delay * (2 ** attempt))
                continue
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(base_delay * (2 ** attempt))
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("request_with_retry exhausted without response")


def seed_stores(client: httpx.Client, base_url: str, headers: dict[str, str]) -> list[dict]:
    seed_path = ROOT / "config" / "stores.seed.json"
    stores = json.loads(seed_path.read_text(encoding="utf-8-sig"))
    payload = [
        {
            "name": s["name"],
            "root_url": s["root_url"],
            "platform": s.get("platform", "custom"),
            "parser_config": s.get("parser_config", {}),
            "is_active": True,
        }
        for s in stores
    ]
    res = request_with_retry(
        client,
        "POST",
        f"{base_url}/rest/v1/stores?on_conflict=root_url",
        headers=headers,
        json_payload=payload,
    )
    res.raise_for_status()

    read_headers = {"apikey": headers["apikey"], "Authorization": headers["Authorization"]}
    all_res = request_with_retry(
        client,
        "GET",
        f"{base_url}/rest/v1/stores?is_active=eq.true&order=name.asc",
        headers=read_headers,
    )
    all_res.raise_for_status()
    return all_res.json()


_RESIDUAL_TOKENS_RE = re.compile(r"(?:^|-)(?:8211|8212|8217|038|amp)(?=-|$)")
_TCG_SLUG_RE = re.compile(
    r"(?:regular|foil|borderless|espanol|japones)-"
    r"|-(?:extended|showcase|etched|anime|surge|halo|retro|promo|token|booster|bundle|prerelease|commander-deck|secret-lair)"
)


def normalize_canonical_slug(title: str) -> str:
    clean_title = html.unescape(title or "")
    slug = slugify_game(clean_title)
    slug = _RESIDUAL_TOKENS_RE.sub("-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug


def detect_catalog_type(slug: str, title: str = "") -> str:
    haystack = f"{slug} {html.unescape(title or '').lower()}"
    return "tcg" if _TCG_SLUG_RE.search(haystack) else "board_game"


_MIN_PRICE_BY_CATALOG = {
    "board_game": 5000.0,
    "tcg": 100.0,
}


def is_price_plausible(
    price: float,
    catalog_type: str,
    *,
    historical_low: float | None = None,
    previous_listing_price: float | None = None,
    min_ratio_vs_anchor: float = 0.35,
    max_ratio_vs_anchor: float = 5.0,
) -> tuple[bool, str]:
    min_floor = _MIN_PRICE_BY_CATALOG.get(catalog_type, 1000.0)
    if price < min_floor:
        return False, f"below_floor_{min_floor:g}"

    anchors = [v for v in (historical_low, previous_listing_price) if v is not None and v > 0]
    if not anchors:
        return True, "no_baseline"

    if (
        previous_listing_price is not None
        and previous_listing_price > 0
        and historical_low is not None
        and historical_low < previous_listing_price * 0.35
    ):
        anchor = previous_listing_price
    else:
        anchor = max(anchors)

    if price < anchor * min_ratio_vs_anchor:
        return False, f"drop_vs_anchor({price:g}<{anchor * min_ratio_vs_anchor:g})"
    if price > anchor * max_ratio_vs_anchor:
        return False, f"spike_vs_anchor({price:g}>{anchor * max_ratio_vs_anchor:g})"
    return True, "ok"


def fetch_store_listing_prices(
    client: httpx.Client,
    base_url: str,
    headers: dict[str, str],
    store_id: str,
) -> dict[str, float]:
    read_headers = {"apikey": headers["apikey"], "Authorization": headers["Authorization"]}
    res = request_with_retry(
        client,
        "GET",
        f"{base_url}/rest/v1/listings?store_id=eq.{store_id}&select=product_url,current_price",
        headers=read_headers,
    )
    res.raise_for_status()
    out: dict[str, float] = {}
    for row in res.json() or []:
        url = row.get("product_url")
        val = row.get("current_price")
        if url and val is not None:
            try:
                fval = float(val)
                if fval > 0:
                    out[url] = fval
            except (TypeError, ValueError):
                continue
    return out

def upsert_game(client: httpx.Client, base_url: str, headers: dict[str, str], title: str, language: str, price: float, *, allow_update_low: bool = True) -> dict:
    clean_title = html.unescape(title or "")
    slug = normalize_canonical_slug(clean_title)
    catalog_type = detect_catalog_type(slug, clean_title)
    read_headers = {"apikey": headers["apikey"], "Authorization": headers["Authorization"]}

    cached = GAME_CACHE.get(slug)
    if cached is not None:
        low = cached.get("all_time_low_price")
        if allow_update_low and price > 0 and (low is None or price < float(low)):
            request_with_retry(
                client,
                "PATCH",
                f"{base_url}/rest/v1/games?id=eq.{cached['id']}",
                headers=headers,
                json_payload={"all_time_low_price": price, "all_time_low_at": "now()"},
            ).raise_for_status()
            cached["all_time_low_price"] = price
        return cached

    existing = request_with_retry(
        client,
        "GET",
        f"{base_url}/rest/v1/games?canonical_slug=eq.{slug}&select=id,all_time_low_price",
        headers=read_headers,
    )
    existing.raise_for_status()
    rows = existing.json()
    if rows:
        game = rows[0]
        low = game.get("all_time_low_price")
        if allow_update_low and price > 0 and (low is None or price < float(low)):
            request_with_retry(
                client,
                "PATCH",
                f"{base_url}/rest/v1/games?id=eq.{game['id']}",
                headers=headers,
                json_payload={"all_time_low_price": price, "all_time_low_at": "now()"},
            ).raise_for_status()
            game["all_time_low_price"] = price
        GAME_CACHE[slug] = game
        return game

    created = request_with_retry(
        client,
        "POST",
        f"{base_url}/rest/v1/games?on_conflict=canonical_slug",
        headers=headers,
        json_payload={
            "canonical_slug": slug,
            "title": clean_title,
            "language": language,
            "catalog_type": catalog_type,
            "all_time_low_price": price if price > 0 else None,
            "all_time_low_at": "now()" if price > 0 else None,
        },
    )
    created.raise_for_status()
    game = created.json()[0]
    GAME_CACHE[slug] = game
    return game
def flush_price_history_batch(
    client: httpx.Client,
    base_url: str,
    service_key: str,
    rows: list[dict],
    *,
    on_conflict: str | None = None,
) -> tuple[int, int, str | None]:
    if not rows:
        return 0, 0, None

    headers = rest_headers(service_key, prefer="resolution=merge-duplicates,return=minimal")
    url = f"{base_url}/rest/v1/price_history"
    if on_conflict:
        url = f"{url}?on_conflict={on_conflict}"

    res = request_with_retry(client, "POST", url, headers=headers, json_payload=rows)
    if 200 <= res.status_code < 300:
        return len(rows), 0, None

    inserted = 0
    skipped = 0
    last_err: str | None = f"{res.status_code} {res.text[:240]}"
    for row in rows:
        r = request_with_retry(client, "POST", url, headers=headers, json_payload=row)
        if 200 <= r.status_code < 300:
            inserted += 1
        else:
            skipped += 1
            last_err = f"{r.status_code} {r.text[:240]}"
    return inserted, skipped, last_err


def main() -> None:
    supabase_url = os.environ["SUPABASE_URL"].rstrip("/")
    service_key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    shard_index = int(os.environ.get("SHARD_INDEX", "0"))
    shard_total = max(1, int(os.environ.get("SHARD_TOTAL", "1")))
    price_history_conflict = os.environ.get("PRICE_HISTORY_ON_CONFLICT") or None

    headers = rest_headers(service_key)
    connectors = {
        "shopify": ShopifyConnector(),
        "woocommerce": WooCommerceConnector(),
        "prestashop": PrestaShopConnector(),
    }

    timeout = httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=30.0)
    with httpx.Client(timeout=timeout) as client:
        stores = seed_stores(client, supabase_url, headers)
        store_only = (os.environ.get("STORE_ONLY") or "").strip().lower()
        excluded = {
            x.strip().lower()
            for x in (os.environ.get("EXCLUDE_STORES") or "").split(",")
            if x.strip()
        }
        only_stores = {
            x.strip().lower()
            for x in (os.environ.get("ONLY_STORES") or "").split(",")
            if x.strip()
        }
        if store_only:
            stores = [s for s in stores if (s.get("name") or "").strip().lower() == store_only]
            shard_stores = stores
        elif only_stores:
            stores = [s for s in stores if (s.get("name") or "").strip().lower() in only_stores]
            shard_stores = stores
        else:
            if excluded:
                stores = [s for s in stores if (s.get("name") or "").strip().lower() not in excluded]
            shard_stores = [s for i, s in enumerate(stores) if i % shard_total == shard_index]
        print(f"Total tiendas activas: {len(stores)} | Shard {shard_index}/{shard_total}: {len(shard_stores)} tiendas", flush=True)

        for store in shard_stores:
            t0 = time.monotonic()
            platform = store.get("platform", "custom")
            connector = connectors.get(platform)
            if not connector:
                print(f"[SKIP] {store['name']} (platform={platform})", flush=True)
                continue

            try:
                items = connector.fetch_items(store["root_url"], store.get("parser_config") or {})
            except Exception as exc:
                print(f"[ERR] {store['name']} ({time.monotonic() - t0:.1f}s): {exc}", flush=True)
                continue

            print(f"[OK] {store['name']} ({platform}): {len(items)} productos", flush=True)

            try:
                prev_prices = fetch_store_listing_prices(client, supabase_url, headers, store["id"])
            except Exception as exc:
                prev_prices = {}
                print(f"[WARN] {store['name']} sin baseline previo de listings: {exc}", flush=True)

            suspect_price_count = 0
            pending_history: list[dict] = []
            history_inserted = 0
            history_skipped = 0
            listings_failed = 0
            no_price_count = 0
            fallback_priced = 0
            last_history_err: str | None = None

            for item in items:
                if (getattr(item, 'price', 0) or 0) <= 0:
                    raw_html = getattr(item, 'raw_html', None)
                    raw_wp = getattr(item, 'raw_wp_item', None)
                    fb_price = None
                    if raw_wp and extract_price_from_wp_item:
                        fb_price = extract_price_from_wp_item(raw_wp)
                    elif raw_html and extract_price_from_product_html:
                        fb_price = extract_price_from_product_html(raw_html)
                    if fb_price and fb_price > 0:
                        item.price = fb_price
                        fallback_priced += 1
                if item.price <= 0 or not item.title:
                    no_price_count += 1
                    continue
                try:
                    clean_title = html.unescape(item.title or "")
                    slug = normalize_canonical_slug(clean_title)
                    catalog_type = detect_catalog_type(slug, clean_title)
                    prev_price = prev_prices.get(item.product_url)
                    cached_game = GAME_CACHE.get(slug)
                    known_low = cached_game.get("all_time_low_price") if cached_game else None
                    try:
                        known_low_f = float(known_low) if known_low is not None else None
                    except (TypeError, ValueError):
                        known_low_f = None
                
                    ok_price, reason = is_price_plausible(
                        float(item.price),
                        catalog_type,
                        historical_low=known_low_f,
                        previous_listing_price=prev_price,
                    )
                    if not ok_price:
                        suspect_price_count += 1
                        if suspect_price_count <= 10:
                            print(
                                f"[SUSPECT_PRICE] {store['name']} | {clean_title} | price={item.price} | prev={prev_price} | low={known_low_f} | reason={reason}",
                                flush=True,
                            )
                        continue
                
                    game = upsert_game(client, supabase_url, headers, item.title, item.language, item.price)
                    pct, tier = classify_deal(item.price, game.get("all_time_low_price"))
                    is_preorder_clean = bool(item.is_preorder) if item.is_preorder is not None else False

                    listing_res = request_with_retry(
                        client,
                        "POST",
                        f"{supabase_url}/rest/v1/listings?on_conflict=store_id,product_url",
                        headers=headers,
                        json_payload={
                            "game_id": game["id"],
                            "store_id": store["id"],
                            "product_url": item.product_url,
                            "external_id": item.external_id,
                            "current_price": item.price,
                            "compare_at_price": item.compare_at_price,
                            "in_stock": bool(item.in_stock),
                            "is_preorder": is_preorder_clean,
                            "is_listed_sale": bool(item.is_listed_sale),
                            "discount_vs_low_pct": pct,
                            "deal_tier": tier,
                        },
                    )
                    listing_res.raise_for_status()
                    rows = listing_res.json()
                    listing_id = rows[0]["id"] if rows else None
                except Exception as exc:
                    listings_failed += 1
                    if listings_failed <= 5:
                        print(f"[WARN] {store['name']} listing omitido: {exc}", flush=True)
                    continue

                if listing_id:
                    pending_history.append(
                        {
                            "listing_id": listing_id,
                            "price": item.price,
                            "in_stock": bool(item.in_stock),
                            "is_preorder": is_preorder_clean,
                        }
                    )
                    if len(pending_history) >= PRICE_HISTORY_BATCH_SIZE:
                        ok, skip, err = flush_price_history_batch(
                            client,
                            supabase_url,
                            service_key,
                            pending_history,
                            on_conflict=price_history_conflict,
                        )
                        history_inserted += ok
                        history_skipped += skip
                        if err:
                            last_history_err = err
                        pending_history.clear()

            if pending_history:
                ok, skip, err = flush_price_history_batch(
                    client,
                    supabase_url,
                    service_key,
                    pending_history,
                    on_conflict=price_history_conflict,
                )
                history_inserted += ok
                history_skipped += skip
                if err:
                    last_history_err = err
                pending_history.clear()

            elapsed = time.monotonic() - t0
            msg = (
                f"[SUMMARY] {store['name']} ({elapsed:.1f}s): "
                f"fetched={len(items)} fallback_priced={fallback_priced} no_price={no_price_count} suspect_price={suspect_price_count} price_history_ok={history_inserted} skipped={history_skipped} listings_err={listings_failed}"
            )
            if last_history_err:
                msg += f" last_err={last_history_err}"
            print(msg, flush=True)


if __name__ == "__main__":
    main()


