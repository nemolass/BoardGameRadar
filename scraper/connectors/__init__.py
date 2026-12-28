from .base import ScrapedItem, StoreConnector
from .prestashop import PrestaShopConnector
from .shopify import ShopifyConnector
from .woocommerce import WooCommerceConnector

__all__ = [
    "ScrapedItem",
    "StoreConnector",
    "ShopifyConnector",
    "WooCommerceConnector",
    "PrestaShopConnector",
]