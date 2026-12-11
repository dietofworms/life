"""End-to-end smoke test: start the server over stdio and call every tool."""
import asyncio, json, sys
from datetime import datetime, timedelta
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main() -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "life.server"])
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        print("tools:", [t.name for t in (await s.list_tools()).tools])
        start = (datetime.now() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)

        async def call(name, **args):
            res = await s.call_tool(name, args)
            text = "\n".join(c.text for c in res.content if hasattr(c, "text"))
            print(f"\n== {name} {'ERROR' if res.isError else 'ok'}\n{text[:1500]}")

        await call("list_events")
        await call("add_event", title="life test event", start=start.isoformat(timespec="minutes"),
                   notes="Created by life smoke test; safe to delete.")
        await call("list_events", start=start.date().isoformat(), end=(start + timedelta(days=1)).date().isoformat())
        await call("list_reminders")
        await call("add_reminder", title="life test reminder", due=start.isoformat(timespec="minutes"),
                   notes="Created by life smoke test; safe to delete.")
        await call("list_reminders")

asyncio.run(main())
