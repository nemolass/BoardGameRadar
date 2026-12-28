from dataclasses import dataclass
from typing import Protocol


@dataclass
class ScrapedItem:
    title: str
    product_url: str
    external_id: str
    price: float
    compare_at_price: float | None
    in_stock: bool
    is_preorder: bool
    is_listed_sale: bool
    language: str


class StoreConnector(Protocol):
    def fetch_items(self, root_url: str, config: dict) -> list[ScrapedItem]: ...
