import importlib.util
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

SCRAPER_DIR = Path(__file__).resolve().parents[1]
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

# Stub mínimo de httpx si el intérprete local no lo tiene instalado
if "httpx" not in sys.modules:
    try:
        import httpx  # noqa: F401
    except ModuleNotFoundError:
        httpx_stub = types.ModuleType("httpx")

        class _TimeoutException(Exception):
            pass

        class _TransportError(Exception):
            pass

        class _ReadTimeout(_TimeoutException):
            pass

        class _Response:
            def __init__(self, status_code: int, json_data=None, text: str = ""):
                self.status_code = status_code
                self._json = json_data if json_data is not None else {}
                self.text = text if text else json.dumps(self._json)

            def json(self):
                return self._json

        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, method, url, headers=None, json=None, params=None):
                raise NotImplementedError("Stub client requires monkeypatching")

        httpx_stub.TimeoutException = _TimeoutException
        httpx_stub.TransportError = _TransportError
        httpx_stub.ReadTimeout = _ReadTimeout
        httpx_stub.Response = _Response
        httpx_stub.Client = _Client
        sys.modules["httpx"] = httpx_stub

import httpx  # noqa: E402
import main as scraper_main  # noqa: E402


def _load_updown_fallback():
    path = SCRAPER_DIR / "connectors" / "updown_fallback.py"
    spec = importlib.util.spec_from_file_location("updown_fallback_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeClient:
    def __init__(self, responder):
        self._responder = responder
        self.calls = []

    def request(self, method, url, headers=None, json=None, params=None):
        self.calls.append((method, url, json, params))
        return self._responder(method, url, json, params)


def _sample_rows(n: int) -> list[dict]:
    return [
        {
            "listing_id": f"lst-{i}",
            "price": 19990.0 + i,
            "in_stock": True,
            "is_preorder": False,
        }
        for i in range(n)
    ]


class PriceHistoryAndFallbackTests(unittest.TestCase):
    def test_flush_batches_ok(self):
        batches = []

        def responder(method, url, payload, params):
            batches.append(len(payload))
            return httpx.Response(201, json=[])

        client = FakeClient(responder)
        ok, skipped, err = scraper_main.flush_price_history_batch(
            client,
            "https://example.supabase.co",
            "service-key",
            _sample_rows(5),
        )
        self.assertEqual((ok, skipped, err), (5, 0, None))
        self.assertEqual(batches, [5])

    def test_flush_row_fallback_on_batch_400(self):
        def responder(method, url, payload, params):
            if isinstance(payload, list):
                return httpx.Response(400, json={"code": "23502"})
            if payload.get("listing_id") == "lst-2":
                return httpx.Response(400, json={"code": "23502"})
            return httpx.Response(201, json=[])

        client = FakeClient(responder)
        ok, skipped, err = scraper_main.flush_price_history_batch(
            client,
            "https://example.supabase.co",
            "service-key",
            _sample_rows(4),
        )
        self.assertEqual((ok, skipped), (3, 1))
        self.assertIsNotNone(err)

    def test_retry_on_202_recovers(self):
        attempts = {"count": 0}

        def responder(method, url, payload, params):
            attempts["count"] += 1
            if attempts["count"] < 2:
                return httpx.Response(202, json={})
            return httpx.Response(200, json={"ok": True})

        client = FakeClient(responder)
        with patch.dict(os.environ, {"RETRY_202_ATTEMPTS": "2", "RETRY_202_DELAY": "0"}), patch(
            "main.time.sleep"
        ):
            resp = scraper_main.request_with_retry(
                client,
                "GET",
                "https://gatoarcano.cl/wp-json/wc/store/v1/products",
                headers={},
                retries=3,
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(attempts["count"], 2)

    def test_updown_fallback_extractors(self):
        uf = _load_updown_fallback()

        wp_item = {
            "yoast_head_json": {
                "schema": {
                    "@graph": [
                        {"@type": "Offer", "price": "34990"},
                        {"@type": "Offer", "price": "29990"},
                    ]
                }
            }
        }
        self.assertEqual(uf.extract_price_from_wp_item(wp_item), 29990.0)

        html_jsonld = '<script type="application/ld+json">{"@type":"AggregateOffer","lowPrice":"24990","highPrice":"27990"}</script>'
        self.assertEqual(uf.extract_price_from_product_html(html_jsonld), 24990.0)

        html_meta = '<meta property="product:price:amount" content="18500">'
        self.assertEqual(uf.extract_price_from_product_html(html_meta), 18500.0)


if __name__ == "__main__":
    unittest.main()
