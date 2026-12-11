"""Loopback HTTP tests against the unchanged V64 command engine and SQLite."""
import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import discord_control as dc
from gateway_bridge import BRIDGE_KEY
from render_room import application

GUILD = "123400000000000002"
ACTOR = "123400000000000003"
SECRET = "local-test-bridge-credential-0123456789"


class GatewayIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)
        self.db = self.path / "fern.sqlite3"
        self.env = patch.dict(os.environ, dict(APEX_DISCORD_BRIDGE="1", APEX_DISCORD_SECRET=SECRET,
                                              APEX_DISCORD_GUILD_ID=GUILD, APEX_DISCORD_OWNER_IDS=ACTOR), clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.seq = 0
        self.key = secrets.token_hex(32)
        self.account = "Guest-" + hashlib.sha256(self.key.encode()).hexdigest()[:20]
        await self.start()

    async def start(self):
        self.app = application(self.path, "localhost")
        self.bridge = self.app[BRIDGE_KEY]
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def player(self):
        ws = await self.client.ws_connect("/room")
        await ws.send_json(dict(publicMatch=True, id="guest", key=self.key,
                                session=secrets.token_hex(16), monsterVersion=12, build=64))
        return ws, await asyncio.wait_for(ws.receive_json(), 2)

    def body(self, action, **args):
        self.seq += 1
        return dict(request_id=f"cc:{GUILD}:{self.seq}", guild_id=GUILD, actor_id=ACTOR, action=action, **args)

    async def post(self, body, token=SECRET):
        response = await self.client.post("/admin/v1/command", json=body,
                                          headers={"Authorization": "Bearer " + token} if token is not None else {})
        return response.status, await response.json()

    async def command(self, action, **args):
        status, result = await self.post(self.body(action, **args))
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"], result)
        return result

    def coins(self):
        with sqlite3.connect(self.db) as db:
            return db.execute("SELECT coins FROM wallets WHERE player=?", (self.account,)).fetchone()[0]

    async def test_timed_menu_and_role(self):
        ws, auth = await self.player()
        ident=auth["id"]
        await self.command("grantmenu",player_id=ident,menu="owner",minutes=1)
        console=self.bridge.room.console
        self.assertTrue(console.permissions(self.account)["consoleAccess"])
        self.assertFalse(console.owner(self.account))
        with patch("owner_console.time.time",return_value=console.menu_grants[self.account,"owner"]+1):
            self.assertFalse(console.permissions(self.account)["consoleAccess"])
        await self.command("role",player_id=ident,rank="co_owner",minutes=1)
        self.assertEqual(console.rank(self.account),3)
        with self.assertRaises(ValueError):
            console.run(self.account,self.bridge.room.lobbies[self.account],dict(op="ban",text=ident,seconds=-1,nonce="f"*32))
        await self.command("revokemenu",player_id=ident,menu="owner")
        self.assertFalse(console.has_menu(self.account))
        await ws.close()

    async def test_auth_validation_and_normal_game_routes(self):
        self.assertEqual((await self.client.get("/")).status, 200)
        self.assertEqual((await self.client.get("/PublicServer.json")).status, 200)
        for token in (None, "wrong"):
            self.assertEqual((await self.post(self.body("status"), token))[0], 401)
        for field in ("guild_id", "actor_id"):
            body = self.body("status")
            body[field] = "123400000000000009"
            self.assertEqual((await self.post(body))[0], 403)
        body = self.body("status");body["actor_id"] = []
        self.assertEqual((await self.post(body))[0], 403)
        self.assertEqual((await self.post(self.body("eval", code="anything")))[0], 400)
        self.assertEqual((await self.post(self.body("status", unexpected="x")))[0], 400)
        self.assertEqual((await self.post(self.body("coins", player_id="１２３４５６", amount=1)))[0], 400)
        self.assertEqual((await self.post(self.body("coins", player_id="123456", amount=True)))[0], 400)
        result = await self.command("status")
        self.assertEqual(result["result"]["release"], "V67")
        ws, login = await self.player()
        self.assertNotIn("error", login)
        await ws.close()

    async def test_idempotency_conflict_and_cc_tag_without_badge(self):
        ws, login = await self.player();ident = login["id"]
        before_badges = set(login["badges"])
        body = self.body("coins", player_id=ident, amount=50)
        with patch.object(self.bridge.room.console, "discord", wraps=self.bridge.room.console.discord) as engine:
            status, first = await self.post(body)
            self.assertEqual(status, 200)
            self.assertFalse(first["replayed"])
            status, replay = await self.post(body)
            self.assertEqual(status, 200)
            self.assertTrue(replay["replayed"])
            self.assertEqual(engine.call_count, 1)
        self.assertEqual(self.coins(), 550)
        changed = dict(body, amount=100)
        status, result = await self.post(changed)
        self.assertEqual(status, 409)
        self.assertEqual(result["error"]["code"], "idempotency_conflict")
        self.assertEqual(self.coins(), 550)
        given = await self.command("give", player_id=ident, item="content_creator", minutes=0)
        self.assertEqual(given["result"]["status"], "applied")
        inv = (await self.command("inventory", player_id=ident))["result"]
        self.assertIn("content_creator", inv["titles"])
        self.assertEqual(set(inv["badges"]), before_badges)
        with sqlite3.connect(self.db) as db:
            rows = db.execute("SELECT sender,op,target FROM apex_action_log ORDER BY rowid").fetchall()
            self.assertEqual(rows, [("discord:"+ACTOR, "coins", ident), ("discord:"+ACTOR, "grant", ident)])
        await ws.close()

    async def test_retry_after_engine_commit_before_response_save(self):
        ws, login = await self.player();ident = login["id"]
        body = self.body("coins", player_id=ident, amount=80)
        original = self.bridge._dispatch
        def interrupted(*args):
            original(*args)
            raise sqlite3.OperationalError("simulated response persistence interruption")
        with patch.object(self.bridge, "_dispatch", side_effect=interrupted):
            status, first = await self.post(body)
        self.assertEqual(status, 503)
        self.assertEqual(first["error"]["code"], "retry_same_request")
        self.assertEqual(self.coins(), 580)
        status, retry = await self.post(body)
        self.assertEqual(status, 200)
        self.assertTrue(retry["replayed"])
        self.assertTrue(retry["result"]["recovered"])
        self.assertEqual(self.coins(), 580)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM apex_action_log WHERE op='coins'").fetchone()[0], 1)
        await ws.close()

    async def test_offline_bans_unban_and_restart_persistence(self):
        ws, login = await self.player();ident = login["id"]
        await self.command("role", player_id=ident, rank="admin")
        ban = await self.command("ban", player_id=ident, minutes=60)
        self.assertEqual(ban["result"]["status"], "applied")
        self.assertNotEqual((await asyncio.wait_for(ws.receive(), 2)).type, web.WSMsgType.TEXT)
        await ws.close()
        with sqlite3.connect(self.db) as db:
            expiry = db.execute("SELECT expiry FROM fern_bans WHERE account=?", (self.account,)).fetchone()[0]
            self.assertAlmostEqual(expiry - time.time(), 3600, delta=3)
        await self.command("ban", player_id=ident, minutes=0)
        await self.command("ban", player_id=ident, minutes=1)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT expiry FROM fern_bans WHERE account=?", (self.account,)).fetchone()[0], -1)
        await self.client.close();await self.start()
        ws, blocked = await self.player()
        self.assertEqual(blocked["error"], "Access denied");await ws.close()
        await self.command("unban", player_id=ident)
        ws, login = await self.player()
        self.assertEqual(login["id"], ident)
        self.assertIn("admin", login["titles"])
        self.assertIn("ban_hammer", login["owned"])
        await ws.close()

    async def test_owner_unknown_ids_and_dynamic_catalog(self):
        owner = self.bridge.room.owner_number
        for action, args in (("ban", dict(minutes=0)), ("kick", {}), ("live", dict(control="mute"))):
            status, response = await self.post(self.body(action, player_id=owner, **args))
            self.assertEqual(status, 403, response)
        for item in ("owner", "owner_badge", "kick_hammer", "ban_hammer", "staff", "admin"):
            self.assertEqual((await self.post(self.body("give", player_id=owner, item=item)))[0], 403)
        status, response = await self.post(self.body("coins", player_id="998877", amount=5))
        self.assertEqual(status, 404)
        with sqlite3.connect(self.db) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM player_ids WHERE public_id='998877'").fetchone())
        first = (await self.command("catalog_data"))["result"]
        self.assertTrue(first["version"].startswith("V67:"))
        self.assertNotIn("owner", {item["id"] for item in first["items"]})
        self.assertFalse(next(item for item in first["items"] if item["id"] == "starter_monster")["revocable"])
        dc.CATALOGUE.add("future_shoes")
        try:
            changed = (await self.command("catalog_data"))["result"]
            self.assertIn("future_shoes", {item["id"] for item in changed["items"]})
            self.assertNotEqual(first["version"], changed["version"])
        finally:
            dc.CATALOGUE.discard("future_shoes")

    async def test_live_controls_are_explicitly_queued_and_room_rules_preserved(self):
        ws, login = await self.player();ident = login["id"]
        result = await self.command("live", player_id=ident, control="freeze", enabled=True)
        self.assertEqual(result["result"]["status"], "queued")
        self.assertFalse(result["result"]["durable"])
        self.assertEqual(self.bridge.room.console.flag(self.account, "freeze"), 1)
        await self.command("live", player_id=ident, control="freeze", enabled=False)
        await ws.send_json(dict(type="code", mode="hunt", text="BRIDGETEST"))
        await ws.receive_json()
        status, response = await self.post(self.body("room", player_id=ident, setting="damage", value=1))
        self.assertEqual(status, 400)
        self.assertIn("Round rules", response["error"]["message"])
        result = await self.command("room", player_id=ident, setting="locked", value=1)
        self.assertEqual(result["result"]["status"], "queued")
        await ws.close()

    async def test_partial_bridge_config_suppresses_legacy_registration(self):
        await self.client.close()
        signer = Ed25519PrivateKey.generate()
        key = signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
        with patch.dict(os.environ, dict(APEX_DISCORD_SECRET="short", APEX_DISCORD_APP_ID="123400000000000001",
                                         APEX_DISCORD_OWNER_ID=ACTOR, APEX_DISCORD_PUBLIC_KEY=key,
                                         APEX_DISCORD_BOT_TOKEN="local-test-legacy-token")):
            with patch.object(dc.DiscordControl, "register", new_callable=AsyncMock) as registration:
                await self.start()
                self.assertEqual((await self.post(self.body("status")))[0], 503)
                self.assertEqual((await self.client.post("/discord/interactions", json={})).status, 404)
                self.assertEqual((await self.client.get("/")).status, 200)
                ws, login = await self.player();self.assertNotIn("error", login);await ws.close()
                registration.assert_not_called()

    async def test_whitespace_or_non_ascii_secret_fails_closed(self):
        for secret in (" " + SECRET, SECRET + " ", "é" * 32, SECRET + "\n"):
            await self.client.close()
            with patch.dict(os.environ, {"APEX_DISCORD_SECRET": secret}):
                await self.start()
                self.assertFalse(self.bridge.enabled)
                self.assertEqual((await self.post(self.body("status")))[0], 503)


if __name__ == "__main__":
    unittest.main()
