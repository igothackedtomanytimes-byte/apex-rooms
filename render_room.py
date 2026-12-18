"""Public WebSocket transport for the Apex room service."""
import asyncio
import os
import tempfile
from pathlib import Path

from aiohttp import WSMsgType, web
from room import Room


class Session:
    def __init__(self, ws, saves=None):
        self.ws = ws
        self.saves = saves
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
        if self.saves:
            await self.saves.flush()
        await self.ws.send_str(self.pending)

    def close(self):
        if self.closing is None:
            self.closing = asyncio.create_task(self.ws.close())


def application(directory, hostname, save_store=None):
    directory.mkdir(parents=True, exist_ok=True)
    from external_saves import PlayerSaves, PostgresStore, install_image, save_image
    dsn=os.environ.get("APEX_SAVE_DATABASE_URL")
    if save_store is None and dsn:
        save_store=PostgresStore(dsn)
    database=directory/"fern.sqlite3"
    working=None
    saves=None
    if save_store is not None:
        working=tempfile.TemporaryDirectory(dir=directory,prefix="live-")
        local=Path(working.name)/"fern.sqlite3"
        saves=PlayerSaves(save_store,local)
        if not saves.revision and database.exists():
            checksum,payload=save_image(database)
            # The initial connection has created an empty file. Install a verified
            # image through SQLite so the monitor keeps observing this database.
            temporary=Path(working.name)/"migration.sqlite3"
            install_image(checksum,payload,temporary)
            from contextlib import closing
            import sqlite3
            with closing(sqlite3.connect(temporary)) as source:
                source.backup(saves.monitor)
            temporary.unlink()
        database=local
    room = Room({}, str(database), public=True)

    async def connect(request):
        ws = web.WebSocketResponse(max_msg_size=65536)
        await ws.prepare(request)
        session = Session(ws,saves)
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

    @web.middleware
    async def save_changes(request, handler):
        response=await handler(request)
        if saves and request.method in {"POST","PUT","PATCH","DELETE"}:
            try:
                await saves.flush()
            except OSError:
                raise web.HTTPServiceUnavailable(text="Save temporarily unavailable")
        return response

    async def health(request):
        release=Path(__file__).with_name("RELEASE").read_text().strip()
        return web.json_response(dict(release=release, storage="external" if saves else "local",
                                      checkpointed=bool(saves and saves.revision)))

    app = web.Application(middlewares=[save_changes])
    if saves:
        async def working_files(app):
            try:
                yield
            finally:
                working.cleanup()
        app.cleanup_ctx.extend([working_files,saves.lifecycle])
    app.router.add_get("/healthz",health)
    from backup_store import daily
    if os.getenv("APEX_BACKUP_BUCKET"):
        app["backup_source"] = database
        app.cleanup_ctx.append(daily)
    app.router.add_get("/", home)
    app.router.add_get("/room", connect)
    from sandbox_v10 import install_sandbox
    install_sandbox(app)
    app.router.add_get("/PublicServer.json", config)
    from gateway_bridge import install as install_gateway_bridge
    if not install_gateway_bridge(app, room) and any(k.startswith("APEX_DISCORD_") for k in os.environ):
        from discord_control import install
        install(app, room)
    return app


if __name__ == "__main__":
    if os.getenv("RENDER_SERVICE_ID") and not os.getenv("APEX_SAVE_DATABASE_URL"):
        raise SystemExit("Configure APEX_SAVE_DATABASE_URL before starting the hosted V67 release")
    web.run_app(application(Path(os.environ.get("FERN_STATE_DIR", "data")),
                            os.environ["RENDER_EXTERNAL_HOSTNAME"]),
                port=int(os.environ.get("PORT", "10000")))
