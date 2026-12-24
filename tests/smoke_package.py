"""Start the INSTALLED termius-mcp command and list its tools (not collected by pytest).

    uv build --wheel --out-dir /tmp/dist
    uv run --no-project --with /tmp/dist/*.whl python tests/smoke_package.py

Needs no Termius: listing tools never opens the debug port.
"""
import asyncio

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    async with stdio_client(StdioServerParameters(command="termius-mcp")) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name for t in (await s.list_tools()).tools}
    assert {"run_command", "run_on_host", "run_script", "get_file"} <= tools, tools
    print(f"ok: {len(tools)} tools")


asyncio.run(main())
