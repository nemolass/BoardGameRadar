import json
import os
from pathlib import Path
import httpx

from connectors import PrestaShopConnector, ShopifyConnector, WooCommerceConnector
from deal_engine import classify_deal
from normalizer import slugify_game

ROOT = Path(__file__).resolve().parent


def rest_headers(service_key: str) -> dict[str, str]:
    return {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=representation",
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
    return created.json()[0]


def insert_price_history(client: httpx.Client, base_url: str, headers: dict[str, str], listing_id: str, price: float, in_stock: bool) -> None:
    payloads = [
        {"listing_id": listing_id, "price": price, "in_stock": in_stock},
        {"listing_id": listing_id, "price": price},
    ]
    last_err = None
    for body in payloads:
        res = client.post(f"{base_url}/rest/v1/price_history", headers=headers, json=body)
        if res.status_code < 300:
            return
        last_err = f"{res.status_code} {res.text}"
    raise RuntimeError(f"price_history insert failed: {last_err}")


def main() -> None:
    supabase_url = os.environ["SUPABASE_URL"].rstrip("/")
    service_key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    shard_index = int(os.environ.get("SHARD_INDEX", "0"))
    shard_total = max(1, int(os.environ.get("SHARD_TOTAL", "1")))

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
            platform = store.get("platform", "custom")
            connector = connectors.get(platform)
            if not connector:
                print(f"[SKIP] {store['name']} (platform={platform})")
                continue

            try:
                items = connector.fetch_items(store["root_url"], store.get("parser_config") or {})
            except Exception as exc:
                print(f"[ERR] {store['name']}: {exc}")
                continue

            print(f"[OK] {store['name']} ({platform}): {len(items)} productos")
            history_warned = False
            for item in items:
                if item.price <= 0 or not item.title:
                    continue
                game = upsert_game(client, supabase_url, headers, item.title, item.language, item.price)
                pct, tier = classify_deal(item.price, game.get("all_time_low_price"))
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
                        "in_stock": item.in_stock,
                        "is_preorder": item.is_preorder,
                        "is_listed_sale": item.is_listed_sale,
                        "discount_vs_low_pct": pct,
                        "deal_tier": tier,
                    },
                )
                listing_res.raise_for_status()
                rows = listing_res.json()
                listing_id = rows[0]["id"] if rows else None

                if listing_id and not history_warned:
                    try:
                        insert_price_history(client, supabase_url, headers, listing_id, item.price, item.in_stock)
                    except Exception as exc:
                        print(f"[WARN] {store['name']} price_history omitido: {exc}")
                        history_warned = True


if __name__ == "__main__":
    main()