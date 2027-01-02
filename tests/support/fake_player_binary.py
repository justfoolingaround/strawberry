"""A stand-in for straw-player (`serve --port <p>`), steered by FAKE_PLAYER_* variables:

RECORD (file of passwords), ENVIRONMENT (file to write its variables to, as JSON),
EXIT_FIRST (seconds), FAIL (exit 3), FULL (whole protocol)."""

import asyncio
import json
import os
import sys
from pathlib import Path

from aiohttp import web


async def main() -> None:
    assert sys.argv[1:3] == ["serve", "--port"]
    port = int(sys.argv[3])
    password = os.environ["STRAW_PASSWORD"]
    if os.environ.get("FAKE_PLAYER_FAIL"):
        sys.exit(3)
    record = Path(os.environ["FAKE_PLAYER_RECORD"])
    launches = len(record.read_text().splitlines()) if record.exists() else 0
    with record.open("a") as out:
        out.write(password + "\n")
    if seen := os.environ.get("FAKE_PLAYER_ENVIRONMENT"):
        Path(seen).write_text(json.dumps(dict(os.environ)))

    if os.environ.get("FAKE_PLAYER_FULL"):
        sys.path.insert(0, str(Path(__file__).parent))
        from straw_player import FakePlayer

        async with FakePlayer(port=port, password=password):
            await asyncio.Event().wait()

    async def info(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != password:
            return web.json_response({"status": 401}, status=401)
        return web.json_response(
            {"version": "1", "build": f"fake-{launches}", "device": {"model": "fake"}}
        )

    app = web.Application()
    app.router.add_get("/v1/info", info)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    print("fake player listening", flush=True)
    exit_first = os.environ.get("FAKE_PLAYER_EXIT_FIRST")
    if exit_first and launches == 0:
        await asyncio.sleep(float(exit_first))
        sys.exit(1)
    await asyncio.Event().wait()


asyncio.run(main())
