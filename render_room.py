"""Public WebSocket transport for the Apex room service."""
import asyncio
import os
from pathlib import Path

from aiohttp import WSMsgType, web
from room import Room


class Session:
    def __init__(self, ws):
        self.ws = ws
        self.pending = ""
        self.closing = None

    async def readline(self):
        message = await self.ws.receive()
        if message.type != WSMsgType.TEXT:
            raise ConnectionError("Player disconnected")
        return message.data

    def write(self, data):
        self.pending = data.decode("utf-8").rstrip("\n")

    async def drain(self):
        await self.ws.send_str(self.pending)

    def close(self):
        if self.closing is None:
            self.closing = asyncio.create_task(self.ws.close())


def application(directory, hostname):
    directory.mkdir(parents=True, exist_ok=True)
    room = Room({}, str(directory / "fern.sqlite3"), public=True)

    async def connect(request):
        ws = web.WebSocketResponse(max_msg_size=65536)
        await ws.prepare(request)
        session = Session(ws)
        try:
            await room.serve(session, session)
        finally:
            session.close()
            await session.closing
        return ws

    async def config(request):
        return web.json_response({"host": hostname, "transport": "wss", "port": 443},
                                 headers={"Content-Disposition": 'attachment; filename="PublicServer.json"'})

    async def home(request):
        return web.Response(content_type="text/html", text='<h1>Apex room server is online</h1><a href="/PublicServer.json">Download PublicServer.json for Unity</a>')

    app = web.Application()
    app.router.add_get("/", home)
    app.router.add_get("/room", connect)
    app.router.add_get("/PublicServer.json", config)
    from gateway_bridge import install as install_gateway_bridge
    if not install_gateway_bridge(app, room) and any(k.startswith("APEX_DISCORD_") for k in os.environ):
        from discord_control import install
        install(app, room)
    return app


if __name__ == "__main__":
    web.run_app(application(Path(os.environ.get("FERN_STATE_DIR", "data")),
                            os.environ["RENDER_EXTERNAL_HOSTNAME"]),
                port=int(os.environ.get("PORT", "10000")))
