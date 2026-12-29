import json
import sys
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import PriceHistoryWriter, price_history_row  # noqa: E402


def run(handler, rows, batch_size=300):
    sizes = []

    def wrapped(request):
        body = json.loads(request.content)
        sizes.append(len(body))
        return handler(body)

    with httpx.Client(transport=httpx.MockTransport(wrapped)) as client:
        writer = PriceHistoryWriter(client, "https://x.test", {}, batch_size)
        for row in rows:
            writer.add(row)
        writer.flush()
    return writer, sizes


def rows(n):
    return [price_history_row(str(i), 1000, None, None) for i in range(n)]


class PriceHistoryTests(unittest.TestCase):
    def test_booleans_are_never_null(self):
        row = price_history_row("a", 1, None, None)
        self.assertIs(row["is_preorder"], False)
        self.assertIs(row["in_stock"], False)

    def test_batches(self):
        writer, sizes = run(lambda body: httpx.Response(201), rows(650))
        self.assertEqual(sizes, [300, 300, 50])
        self.assertEqual(writer.saved, 650)

    def test_row_fallback_keeps_valid_rows(self):
        def handler(body):
            if any(r["listing_id"] == "2" for r in body):
                return httpx.Response(400, json={"code": "23502"})
            return httpx.Response(201)

        writer, sizes = run(handler, rows(5))
        self.assertEqual((writer.saved, writer.omitted), (4, 1))
        self.assertEqual(sizes, [5, 1, 1, 1, 1, 1])

    def test_auth_error_has_no_fallback(self):
        writer, sizes = run(lambda body: httpx.Response(401, json={}), rows(5))
        self.assertEqual((writer.omitted, sizes), (5, [5]))

    def test_read_timeout_is_not_retried(self):
        def handler(body):
            raise httpx.ReadTimeout("timeout")

        writer, sizes = run(handler, rows(5))
        self.assertEqual((writer.uncertain, sizes), (5, [5]))


if __name__ == "__main__":
    unittest.main()
