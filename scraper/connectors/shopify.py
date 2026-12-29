import time
import httpx

from .base import ScrapedItem


class ShopifyConnector:
    def fetch_items(self, root_url: str, config: dict) -> list[ScrapedItem]:
        base = root_url.rstrip("/")
        items: list[ScrapedItem] = []
        page = 1
        max_pages = int((config or {}).get("max_pages", 200))
        headers = {"User-Agent": "BoardGameRadar/1.0"}

        with httpx.Client(timeout=25.0, headers=headers) as client:
            while page <= max_pages:
                res = client.get(f"{base}/products.json", params={"limit": 250, "page": page})
                if res.status_code == 429:
                    time.sleep(float(res.headers.get("Retry-After", "2")))
                    continue
                if res.status_code != 200:
                    break
                products = res.json().get("products", [])
                if not products:
                    break

                for p in products:
                    variants = p.get("variants") or [{}]
                    variant = variants[0]
                    price = float(variant.get("price") or 0)
                    compare = variant.get("compare_at_price")
                    compare_val = float(compare) if compare else None
                    title = (p.get("title") or "").strip()
                    handle = p.get("handle") or ""
                    tags = " ".join(p.get("tags") or [])
                    text_blob = f"{title} {tags}".lower()

                    items.append(
                        ScrapedItem(
                            title=title,
                            product_url=f"{base}/products/{handle}",
                            external_id=str(p.get("id") or ""),
                            price=price,
                            compare_at_price=compare_val,
                            in_stock=bool(variant.get("available", False)),
                            is_preorder="preventa" in text_blob or "pre-venta" in text_blob,
                            is_listed_sale=bool(compare_val and compare_val > price),
                            language="en" if ("ingles" in text_blob or "inglés" in text_blob or "english" in text_blob) else "es",
                        )
                    )

                if len(products) < 250:
                    break
                page += 1

        return items
