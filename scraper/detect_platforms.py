import json
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parent
SEED_PATH = ROOT / "config" / "stores.seed.json"
REPORT_PATH = ROOT / "config" / "platform_report.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) BoardGameRadar/1.0",
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
}


def detect_store(client: httpx.Client, store: dict) -> dict:
    root = store["root_url"].rstrip("/")
    detected = "custom"
    evidence = []

    # 1) Probar Shopify (/products.json)
    try:
        r = client.get(f"{root}/products.json", params={"limit": 5, "page": 1})
        if r.status_code == 200 and "application/json" in r.headers.get("content-type", "").lower():
            data = r.json()
            if isinstance(data, dict) and isinstance(data.get("products"), list):
                detected = "shopify"
                evidence.append(f"shopify_products_json={len(data['products'])}")
    except Exception as exc:
        evidence.append(f"shopify_err={type(exc).__name__}")

    # 2) Si no es Shopify, probar WooCommerce Store API
    if detected == "custom":
        try:
            r = client.get(f"{root}/wp-json/wc/store/v1/products", params={"per_page": 5})
            if r.status_code == 200 and "application/json" in r.headers.get("content-type", "").lower():
                data = r.json()
                if isinstance(data, list):
                    detected = "woocommerce"
                    evidence.append(f"wc_store_api={len(data)}")
        except Exception as exc:
            evidence.append(f"wc_err={type(exc).__name__}")

    # 3) Inspeccionar HTML para pistas de WooCommerce / PrestaShop / Shopify
    html_status = None
    try:
        r = client.get(root, follow_redirects=True)
        html_status = r.status_code
        body = (r.text or "").lower()
        if detected == "custom":
            if "cdn.shopify.com" in body or "shopify-section" in body:
                detected = "shopify"
                evidence.append("html_shopify")
            elif "wp-content/plugins/woocommerce" in body or "woocommerce" in body:
                detected = "woocommerce"
                evidence.append("html_woocommerce")
            elif "prestashop" in body or "ps_shoppingcart" in body:
                detected = "prestashop"
                evidence.append("html_prestashop")
    except Exception as exc:
        evidence.append(f"html_err={type(exc).__name__}")

    return {
        "name": store["name"],
        "root_url": store["root_url"],
        "previous_platform": store.get("platform", "custom"),
        "detected_platform": detected,
        "html_status": html_status,
        "evidence": evidence,
    }


def main() -> None:
    stores = json.loads(SEED_PATH.read_text(encoding="utf-8-sig"))
    report = []

    with httpx.Client(timeout=15.0, headers=HEADERS, follow_redirects=True) as client:
        for idx, store in enumerate(stores, start=1):
            info = detect_store(client, store)
            report.append(info)
            if info["detected_platform"] in ("shopify", "woocommerce"):
                store["platform"] = info["detected_platform"]
            print(f"[{idx:02d}/{len(stores)}] {store['name']:<20} -> {info['detected_platform']:<12} (HTTP {info['html_status']})")

    SEED_PATH.write_text(json.dumps(stores, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    counts = {}
    for row in report:
        p = row["detected_platform"]
        counts[p] = counts.get(p, 0) + 1
    print("\nResumen deteccion:", counts)
    print(f"Actualizado: {SEED_PATH}")
    print(f"Reporte:     {REPORT_PATH}")


if __name__ == "__main__":
    main()