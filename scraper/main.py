import json
import os
from collections import Counter
from pathlib import Path
import httpx

from connectors import PrestaShopConnector, ShopifyConnector, WooCommerceConnector
from deal_engine import classify_deal
from normalizer import slugify_game

ROOT = Path(__file__).resolve().parent
HISTORY_BATCH_SIZE = 300


def rest_headers(service_key: str) -> dict[str, str]:
    return {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=representation",
    }


def seed_stores(client: httpx.Client, base_url: str, headers: dict[str, str]) -> list[dict]:
    stores = load_seed()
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


def price_history_row(listing_id: str, price: float, in_stock: bool | None, is_preorder: bool | None) -> dict:
    # Todas las filas llevan las mismas claves (requisito del insert masivo de PostgREST)
    return {
        "listing_id": listing_id,
        "price": price,
        "in_stock": bool(in_stock),
        "is_preorder": bool(is_preorder),
    }


class PriceHistoryWriter:
    """Acumula filas de price_history de una tienda y las inserta por lotes."""

    def __init__(self, client: httpx.Client, base_url: str, headers: dict[str, str], batch_size: int = HISTORY_BATCH_SIZE):
        self.client = client
        self.url = f"{base_url}/rest/v1/price_history"
        self.headers = {**headers, "Prefer": "resolution=merge-duplicates,return=minimal"}
        self.batch_size = batch_size
        self.rows: list[dict] = []
        self.saved = 0
        self.omitted = 0
        self.uncertain = 0
        self.errors: Counter[str] = Counter()

    def add(self, row: dict) -> None:
        self.rows.append(row)
        if len(self.rows) >= self.batch_size:
            self.flush()

    def flush(self) -> None:
        rows, self.rows = self.rows, []
        if not rows:
            return
        status, error = self._post(rows)
        if status == "rejected" and len(rows) > 1:
            # PostgREST rechaza el lote completo: reintentar fila por fila
            for row in rows:
                self._record(1, *self._post([row]))
        else:
            self._record(len(rows), status, error)

    def _post(self, rows: list[dict]) -> tuple[str, str]:
        for attempt in (1, 2):
            try:
                res = self.client.post(self.url, headers=self.headers, json=rows)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # La petición no llegó al servidor: reintentar no duplica
                if attempt == 2:
                    return "failed", type(exc).__name__
            except httpx.TransportError as exc:
                return "uncertain", type(exc).__name__

        if res.status_code < 300:
            return "ok", ""
        try:
            code = str(res.json().get("code") or "")
        except (ValueError, AttributeError):
            code = ""
        error = f"HTTP {res.status_code} {code}".strip()
        # Errores de credenciales, tabla o columna: fila por fila fallaría igual
        if res.status_code in (401, 403, 404) or code == "PGRST204":
            return "failed", error
        # Con 502/504 el insert pudo haberse confirmado: no reintentar
        if res.status_code in (502, 504):
            return "uncertain", error
        return "rejected", error

    def _record(self, count: int, status: str, error: str) -> None:
        if status == "ok":
            self.saved += count
            return
        if status == "uncertain":
            self.uncertain += count
        else:
            self.omitted += count
        self.errors[error] += count


def load_seed() -> list[dict]:
    return json.loads((ROOT / "config" / "stores.seed.json").read_text(encoding="utf-8-sig"))


def process_item(client: httpx.Client, base_url: str, headers: dict[str, str], store: dict, item, history: PriceHistoryWriter) -> None:
    game = upsert_game(client, base_url, headers, item.title, item.language, item.price)
    pct, tier = classify_deal(item.price, game.get("all_time_low_price"))
    listing_res = client.post(
        f"{base_url}/rest/v1/listings?on_conflict=store_id,product_url",
        headers=headers,
        json={
            "game_id": game["id"],
            "store_id": store["id"],
            "product_url": item.product_url,
            "external_id": item.external_id,
            "current_price": item.price,
            "compare_at_price": item.compare_at_price,
            "in_stock": bool(item.in_stock),
            "is_preorder": bool(item.is_preorder),
            "is_listed_sale": item.is_listed_sale,
            "discount_vs_low_pct": pct,
            "deal_tier": tier,
        },
    )
    listing_res.raise_for_status()
    rows = listing_res.json()
    if rows:
        history.add(price_history_row(rows[0]["id"], item.price, item.in_stock, item.is_preorder))


def print_summary(label: str, results: list[tuple[str, PriceHistoryWriter]]) -> None:
    saved = sum(h.saved for _, h in results)
    omitted = sum(h.omitted for _, h in results)
    uncertain = sum(h.uncertain for _, h in results)
    print(f"[RESUMEN] {label}: price_history guardadas={saved} omitidas={omitted} inciertas={uncertain}")
    for name, history in results:
        if history.errors:
            print(f"[WARN] {name}: omitidas={history.omitted} inciertas={history.uncertain} errores={dict(history.errors)}")


def main() -> None:
    dry_run = os.environ.get("DRY_RUN") == "1"
    store_filter = os.environ.get("STORE_FILTER", "").strip().lower()
    item_limit = int(os.environ.get("ITEM_LIMIT") or 0)
    shard_index = int(os.environ.get("SHARD_INDEX", "0"))
    shard_total = max(1, int(os.environ.get("SHARD_TOTAL", "1")))

    if not dry_run:
        supabase_url = os.environ["SUPABASE_URL"].rstrip("/")
        headers = rest_headers(os.environ["SUPABASE_SERVICE_ROLE_KEY"])

    connectors = {
        "shopify": ShopifyConnector(),
        "woocommerce": WooCommerceConnector(),
        "prestashop": PrestaShopConnector(),
    }
    results: list[tuple[str, PriceHistoryWriter]] = []

    with httpx.Client(timeout=30.0) as client:
        stores = load_seed() if dry_run else seed_stores(client, supabase_url, headers)
        if store_filter:
            shard_stores = [s for s in stores if s["name"].lower() == store_filter]
            if not shard_stores:
                raise SystemExit(f"STORE_FILTER sin coincidencias: {store_filter}")
        else:
            shard_stores = [s for i, s in enumerate(stores) if i % shard_total == shard_index]
        print(f"Total tiendas activas: {len(stores)} | Shard {shard_index}/{shard_total}: {len(shard_stores)} tiendas")

        try:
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

                valid = [i for i in items if i.price > 0 and i.title]
                print(f"[OK] {store['name']} ({platform}): {len(items)} productos, {len(items) - len(valid)} sin precio o título")
                if item_limit > 0:
                    valid = valid[:item_limit]

                if dry_run:
                    sample = [price_history_row("dry-run", i.price, i.in_stock, i.is_preorder) for i in valid]
                    print(f"[DRY-RUN] {len(sample)} filas; ejemplo: {json.dumps(sample[:2])}")
                    continue

                history = PriceHistoryWriter(client, supabase_url, headers)
                results.append((store["name"], history))
                try:
                    for item in valid:
                        process_item(client, supabase_url, headers, store, item, history)
                finally:
                    history.flush()
        finally:
            if not dry_run:
                print_summary(f"shard {shard_index}/{shard_total}", results)


if __name__ == "__main__":
    main()