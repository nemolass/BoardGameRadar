import re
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
    # En CLP normalmente no hay decimales; si viene con separador de miles
    if minor_unit > 0 and digits.isdigit():
        return float(digits) / (10 ** minor_unit)
    cleaned = digits.replace(".", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


class WooCommerceConnector:
    def fetch_items(self, root_url: str, config: dict) -> list[ScrapedItem]:
        base = root_url.rstrip("/")
        items: list[ScrapedItem] = []
        page = 1
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) BoardGameRadar/1.0",
            "Accept": "application/json",
        }

        with httpx.Client(timeout=25.0, headers=headers, follow_redirects=True) as client:
            while page <= 15:
                res = client.get(
                    f"{base}/wp-json/wc/store/v1/products",
                    params={"per_page": 100, "page": page},
                )
                if res.status_code != 200:
                    break
                products = res.json()
                if not isinstance(products, list) or not products:
                    break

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
                page += 1

        return items