import json
import os
import time
from pathlib import Path
import httpx

from connectors import PrestaShopConnector, ShopifyConnector, WooCommerceConnector
from deal_engine import classify_deal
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
    res = client.post(
        f"{base_url}/rest/v1/stores?on_conflict=root_url",
        headers=headers,
        json=payload,
    )
    res.raise_for_status()

    all_res = client.get(
        f"{base_url}/rest/v1/stores?is_active=eq.true&order=name.asc",
        headers={"apikey": headers["apikey"], "Authorization": headers["Authorization"]},
    )
    all_res.raise_for_status()
    return all_res.json()


def upsert_game(client: httpx.Client, base_url: str, headers: dict[str, str], title: str, language: str, price: float) -> dict:
    slug = slugify_game(title)
    cached = GAME_CACHE.get(slug)
    if cached is not None:
        low = cached.get("all_time_low_price")
        if price > 0 and (low is None or price < float(low)):
            client.patch(
                f"{base_url}/rest/v1/games?id=eq.{cached['id']}",
                headers=headers,
                json={"all_time_low_price": price, "all_time_low_at": "now()"},
            ).raise_for_status()
            cached["all_time_low_price"] = price
        return cached

    existing = client.get(
        f"{base_url}/rest/v1/games?canonical_slug=eq.{slug}&select=id,all_time_low_price",
        headers={"apikey": headers["apikey"], "Authorization": headers["Authorization"]},
    )
    existing.raise_for_status()
    rows = existing.json()
    if rows:
        game = rows[0]
        low = game.get("all_time_low_price")
        if price > 0 and (low is None or price < float(low)):
            client.patch(
                f"{base_url}/rest/v1/games?id=eq.{game['id']}",
                headers=headers,
                json={"all_time_low_price": price, "all_time_low_at": "now()"},
            ).raise_for_status()
            game["all_time_low_price"] = price
        GAME_CACHE[slug] = game
        return game

    created = client.post(
        f"{base_url}/rest/v1/games?on_conflict=canonical_slug",
        headers=headers,
        json={
            "canonical_slug": slug,
            "title": title,
            "language": language,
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

    res = client.post(url, headers=headers, json=rows)
    if 200 <= res.status_code < 300:
        return len(rows), 0, None

    inserted = 0
    skipped = 0
    last_err: str | None = f"{res.status_code} {res.text[:240]}"
    for row in rows:
        r = client.post(url, headers=headers, json=row)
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

    with httpx.Client(timeout=30.0) as client:
        stores = seed_stores(client, supabase_url, headers)
        shard_stores = [s for i, s in enumerate(stores) if i % shard_total == shard_index]
        print(f"Total tiendas activas: {len(stores)} | Shard {shard_index}/{shard_total}: {len(shard_stores)} tiendas")

        for store in shard_stores:
            t0 = time.monotonic()
            platform = store.get("platform", "custom")
            connector = connectors.get(platform)
            if not connector:
                print(f"[SKIP] {store['name']} (platform={platform})")
                continue

            try:
                items = connector.fetch_items(store["root_url"], store.get("parser_config") or {})
            except Exception as exc:
                print(f"[ERR] {store['name']} ({time.monotonic() - t0:.1f}s): {exc}")
                continue

            print(f"[OK] {store['name']} ({platform}): {len(items)} productos")

            pending_history: list[dict] = []
            history_inserted = 0
            history_skipped = 0
            last_history_err: str | None = None

            for item in items:
                if item.price <= 0 or not item.title:
                    continue
                game = upsert_game(client, supabase_url, headers, item.title, item.language, item.price)
                pct, tier = classify_deal(item.price, game.get("all_time_low_price"))
                is_preorder_clean = bool(item.is_preorder) if item.is_preorder is not None else False

                listing_res = client.post(
                    f"{supabase_url}/rest/v1/listings?on_conflict=store_id,product_url",
                    headers=headers,
                    json={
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
            msg = f"[SUMMARY] {store['name']} ({elapsed:.1f}s): price_history_ok={history_inserted} skipped={history_skipped}"
            if last_history_err:
                msg += f" last_err={last_history_err}"
            print(msg)


if __name__ == "__main__":
    main()
