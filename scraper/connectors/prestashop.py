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

        return items