"""2-minute demo: the 'where is my order?' flow, over real MCP stdio, against the fake store.

python -m scripts.demo_where_is_my_order
"""

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from scripts import mock_woocommerce as mock

ROOT = Path(__file__).resolve().parent.parent


def show(title: str, payload: dict) -> None:
    print(f"\n=== {title}\n{json.dumps(payload, indent=2)}")


async def main() -> None:
    _, port = mock.start_in_thread()
    env = {
        "WC_BASE_URL": f"http://127.0.0.1:{port}",
        "WC_CONSUMER_KEY": mock.MOCK_KEY,
        "WC_CONSUMER_SECRET": mock.MOCK_SECRET,
        "LOG_LEVEL": "WARNING",
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "server.main"], env=env, cwd=str(ROOT)
    )
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()

        async def call(name, **args):
            res = await s.call_tool(name, args)
            return res.structuredContent or json.loads(res.content[0].text)

        print('Customer: "Where is my order #1001? My email is priya.sharma@example.com"')
        show(
            "agent calls get_order(1001, email=...)",
            await call("get_order", order_id=1001, email="priya.sharma@example.com"),
        )
        print('\nCustomer: "Actually it is order #1002" (wrong email for that order)')
        show(
            "agent calls get_order(1002, email=priya...) -> same error as a missing order",
            await call("get_order", order_id=1002, email="priya.sharma@example.com"),
        )
        print('\nCustomer: "Is the Ceramic Mug in stock?"')
        show(
            "agent calls check_inventory(sku=SKU-0110)",
            await call("check_inventory", sku="SKU-0110"),
        )


if __name__ == "__main__":
    asyncio.run(main())
