"""Tool implementations, by MCP tool name."""

from . import orders, products

TOOL_FUNCS = {
    "list_orders": orders.list_orders,
    "get_order": orders.get_order,
    "search_orders": orders.search_orders,
    "list_products": products.list_products,
    "get_product": products.get_product,
    "check_inventory": products.check_inventory,
}

__all__ = ["TOOL_FUNCS", "orders", "products"]
