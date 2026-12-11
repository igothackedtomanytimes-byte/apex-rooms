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
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import discord_control as dc
from render_room import application

APP="123400000000000001"
GUILD="123400000000000002"
OWNER="123400000000000003"

class Integration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder=tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db=Path(self.folder.name)/"fern.sqlite3"
        self.signer=Ed25519PrivateKey.generate()
        key=self.signer.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()
        self.env=patch.dict(os.environ,{"APEX_DISCORD_APP_ID":APP,"APEX_DISCORD_GUILD_ID":GUILD,"APEX_DISCORD_OWNER_ID":OWNER,"APEX_DISCORD_PUBLIC_KEY":key,"APEX_DISCORD_BOT_TOKEN":""})
        self.env.start();self.addCleanup(self.env.stop)
        self.iid=543210000000000000
        self.player_key=secrets.token_hex(32)
        self.account="Guest-"+hashlib.sha256(self.player_key.encode()).hexdigest()[:20]
        await self.start()

    async def start(self):
        app=application(Path(self.folder.name),"localhost")
        self.client=TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):await self.client.close()

    async def player(self, key=None, build=63):
        ws=await self.client.ws_connect("/room")
        await ws.send_json(dict(id="guest",key=key or self.player_key,publicMatch=True,session=secrets.token_hex(16),monsterVersion=12,build=build))
        return ws,await asyncio.wait_for(ws.receive_json(),2)

    async def send(self,ws,**data):
        await ws.send_json(data)
        return await asyncio.wait_for(ws.receive_json(),2)

    def event(self,sub,opts=None):
        self.iid+=1
        return dict(type=2,id=str(self.iid),application_id=APP,guild_id=GUILD,member={"user":{"id":OWNER}},data={"name":"apex","options":[{"type":1,"name":sub,"options":[dict(name=k,value=v) for k,v in (opts or {}).items()]}]})

    async def post(self, event, key=None, age=0):
        raw=json.dumps(event,separators=(",",":")).encode();ts=str(int(time.time())-age)
        sig=(key or self.signer).sign(ts.encode()+raw).hex()
        return await self.client.post("/discord/interactions",data=raw,headers={"X-Signature-Timestamp":ts,"X-Signature-Ed25519":sig,"Content-Type":"application/json"})

    async def cmd(self,sub,**opts):
        resp=await self.post(self.event(sub,opts));self.assertEqual(resp.status,200)
        msg=await resp.json();self.assertEqual(msg["data"]["flags"],64)
        return msg["data"]["content"]

    async def test_signed_boundary_and_schema(self):
        res=await self.post({"type":1,"application_id":APP});self.assertEqual(await res.json(),{"type":1})
        self.assertEqual((await self.client.post("/discord/interactions",json={})).status,401)
        self.assertEqual((await self.post(self.event("status"),Ed25519PrivateKey.generate())).status,401)
        self.assertEqual((await self.post(self.event("status"),age=600)).status,401)
        event=self.event("status");event["application_id"]=GUILD
        self.assertEqual((await self.post(event)).status,403)
        for field in ("guild_id","member"):
            event=self.event("coins",{"player_id":"22409384","amount":500})
            event[field]="123400000000000005" if field=="guild_id" else {"user":{"id":APP}}
            self.assertIn("Only the configured", (await (await self.post(event)).json())["data"]["content"])
        with sqlite3.connect(self.db) as db:self.assertEqual(db.execute("select count(*) from apex_action_log").fetchone()[0],0)
        self.assertIn("V67",await self.cmd("status"))
        ac=self.event("give",{"item":"santa"});ac["type"]=4;ac["data"]["options"][0]["options"][0]["focused"]=True
        self.assertEqual((await (await self.post(ac)).json())["data"]["choices"][0]["value"],"og_monster")
        with patch.object(dc,"CATALOGUE",dc.CATALOGUE|{"future_shoes"}):
            ac["data"]["options"][0]["options"][0]["value"]="future"
            self.assertEqual((await (await self.post(ac)).json())["data"]["choices"][0]["value"],"future_shoes")
        schema=dc.command_schema()
        self.assertLessEqual(len(schema["options"]),25)
        for sub in schema["options"]:
            self.assertLessEqual(len(sub["description"]),100)
            self.assertLessEqual(len(sub["options"]),25)
        self.assertIn("protected",await self.cmd("ban",player_id="22409384",minutes=0))
        self.assertIn("Unknown permanent ID",await self.cmd("give",player_id="998877",item="trail_cap"))

    async def test_registration_after_updates(self):
        seen=[]
        async def register(request):
            self.assertEqual(request.headers["Authorization"],"Bot local-test")
            seen.append(await request.json())
            return web.json_response({"id":"100000000000000000"})
        fake=web.Application()
        fake.router.add_post(f"/applications/{APP}/guilds/{GUILD}/commands",register)
        async with TestServer(fake) as stub:
            key=self.signer.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()
            ctrl=dc.DiscordControl(None,APP,GUILD,OWNER,key)
            with patch.object(dc,"DISCORD_API",str(stub.make_url("/")).rstrip("/")):
                await ctrl.register("local-test")
                await ctrl.register("local-test")
        self.assertEqual([x["name"] for x in seen],["apex","apex"])
        self.assertEqual(seen[1],dc.command_schema())

    async def test_offline_ban_and_catalog_update(self):
        ws,info=await self.player();ident=info["id"];await ws.close()
        # Every release imports this same catalog in both command discovery and game validation.
        dc.CATALOGUE.add("future_shoes")
        self.addCleanup(dc.CATALOGUE.discard,"future_shoes")
        self.assertIn("FUTURE SHOES",await self.cmd("give",player_id=ident,item="future_shoes"))
        self.assertIn("future_shoes",await self.cmd("inventory",player_id=ident))
        self.assertIn("starter monster",await self.cmd("remove",player_id=ident,item="starter_monster"))
        self.assertIn("Applied ban",await self.cmd("ban",player_id=ident,minutes=0))
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("select expiry from fern_bans where account=?",(self.account,)).fetchone(),(-1,))
        ws,reply=await self.player();self.assertIn("error",reply);await ws.close()

    async def test_active_ban_and_role_persist_after_server_restart(self):
        ws,info=await self.player()
        ident=info["id"]
        self.assertIn("STAFF",await self.cmd("role",player_id=ident,rank="staff"))
        self.assertIn("Applied ban",await self.cmd("ban",player_id=ident,minutes=60))
        self.assertNotEqual((await asyncio.wait_for(ws.receive(),2)).type,web.WSMsgType.TEXT)
        await ws.close()
        await self.client.close()
        await self.start()
        ws,blocked=await self.player()
        self.assertEqual(blocked["error"],"Access denied")
        await ws.close()
        self.assertIn("Applied unban",await self.cmd("unban",player_id=ident))
        ws,info=await self.player()
        self.assertIn("staff",info["titles"])
        self.assertIn("kick_hammer",info["owned"])
        self.assertNotIn("ban_hammer",info["owned"])
        await ws.close()

    async def test_wallet_inventory_roles_moderation_and_restart(self):
        ws,login=await self.player()
        ident=login["id"]
        ws2,other=await self.player(secrets.token_hex(32),64)
        for client in (ws,ws2):
            joined=await self.send(client,type="code",mode="hunt",text="DCTEST")
            self.assertEqual(joined["room"],"hunt/ROOM-DCTEST")
        self.assertIn(ident,await self.cmd("players"))
        forged=await self.send(ws,type="owner",op="coins",seconds=80,text=ident,nonce=secrets.token_hex(16),external=True)
        self.assertIn("error",forged)
        req=self.event("coins",{"player_id":ident,"amount":50})
        for msg in await asyncio.gather(self.post(req),self.post(req)):
            self.assertEqual(msg.status,200)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("select coins from wallets where player=?",(self.account,)).fetchone()[0],550)
            actor=db.execute("select sender, target from apex_action_log where op='coins'").fetchall()
            self.assertEqual(actor,[("discord:"+OWNER,ident)])
        self.assertIn("ADMIN",await self.cmd("role",player_id=ident,rank="admin"))
        self.assertIn("HOLLOWJAW",await self.cmd("give",player_id=ident,item="hollowjaw_monster"))
        def pose():
            p=[0.0]*33
            for off in (0,7,14):p[off:off+7]=[-6,1.6,-31,0,0,0,1]
            return p
        state=await self.send(ws,type="pose",ready=True,p=pose(),selected=0,roundNumber=0)
        self.assertEqual(state["wallet"],551)
        self.assertIn("admin",state["titles"]);self.assertIn("ban_hammer",state["owned"]);self.assertIn("hollowjaw_monster",state["owned"])
        self.assertIn("damage",await self.cmd("room",player_id=ident,setting="damage",value=1))
        self.assertIn("Applied",await self.cmd("announce",player_id=ident,message="Test notice"))
        state=await self.send(ws2,type="pose",ready=True,p=pose(),selected=0,roundNumber=0)
        self.assertIn("Test notice",[n["item"] for n in state["notices"]])
        self.assertIn("PLAYER",await self.cmd("role",player_id=ident,rank="player"))
        state=await self.send(ws,type="pose",ready=True,p=pose(),selected=0,roundNumber=0)
        self.assertNotIn("admin",state["titles"]);self.assertNotIn("ban_hammer",state["owned"])
        self.assertIn("Applied freeze",await self.cmd("live",player_id=ident,action="freeze",enabled=True))
        state=await self.send(ws,type="pose",ready=True,p=pose(),selected=0,roundNumber=0)
        self.assertEqual(state["control"]["freeze"],1)
        self.assertIn("Applied freeze",await self.cmd("live",player_id=ident,action="freeze",enabled=False))
        self.assertIn("Applied kick",await self.cmd("kick",player_id=ident))
        self.assertNotEqual((await asyncio.wait_for(ws.receive(),2)).type,web.WSMsgType.TEXT)
        await ws.close()
        self.assertIn("Applied ban",await self.cmd("ban",player_id=ident,minutes=60))
        self.assertIn(ident,await self.cmd("bans"))
        self.assertIn("Gave TRAIL CAP",await self.cmd("give",player_id=ident,item="trail_cap",minutes=60))
        self.assertIn("Unlocked FORMS",await self.cmd("bundle",player_id=ident,group="forms"))
        with sqlite3.connect(self.db) as db:
            expiry=db.execute("select expires from test_access where item='trail_cap' and account=?",(self.account,)).fetchone()[0]
            self.assertAlmostEqual(expiry-time.time(),3600,delta=3)
        await ws2.close();await self.client.close();await self.start()
        blocked,info=await self.player();self.assertEqual(info["error"],"Access denied");await blocked.close()
        self.assertIn("Applied unban",await self.cmd("unban",player_id=ident))
        ws,info=await self.player();self.assertEqual(info["id"],ident);self.assertEqual(info["coins"],550)
        self.assertIn("trail_cap",info["owned"]);self.assertIn("og_monster",info["owned"])
        self.assertEqual((await self.send(ws,type="equip",text="trail_cap"))["equipped"],"trail_cap")
        self.assertIn("Removed",await self.cmd("remove",player_id=ident,item="trail_cap"))
        self.assertIn("error",await self.send(ws,type="equip",text="trail_cap"))
        self.assertIn("unban",await self.cmd("logs"))
        self.assertIn("Player",await self.cmd("inspect",player_id=ident))
        await ws.close()
