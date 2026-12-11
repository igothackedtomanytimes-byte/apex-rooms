import asyncio
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from render_room import application
from monster import BODY


def pose(x):
    values = [0.] * 33
    for start in (0, 7, 14):
        values[start:start+7] = [x, 1.6, 0, 0, 0, 0, 1]
    values[31:] = [1, 1]
    return values


class HostedGrab(unittest.IsolatedAsyncioTestCase):
    async def test_two_accounts_in_voted_round(self):
        async def send(ws, **data):
            await ws.send_json(data)
            reply = await asyncio.wait_for(ws.receive_json(), 2)
            self.assertNotIn("error", reply, reply)
            return reply

        with tempfile.TemporaryDirectory() as folder, patch('modes.VOTING_SECONDS', .05):
            async with TestClient(TestServer(application(Path(folder), "localhost"))) as client:
                players = []
                for _ in range(2):
                    ws = await client.ws_connect('/room')
                    login = await send(ws, publicMatch=True, id="guest", key=secrets.token_hex(32),
                                       session=secrets.token_hex(16), monsterVersion=12, build=64)
                    joined = await send(ws, type="join", mode="hunt", text="GRIPLAB")
                    players.append((ws, login["id"]))
                room = joined["room"]
                await send(players[0][0], type="vote", mode=room, roundNumber=0,
                           selected=1, seconds=120, text="backrooms")
                idle = dict(type="pose", p=pose(0), ready=False)
                await send(players[0][0], **idle)
                await asyncio.sleep(.08)
                roles = [(await send(ws, **idle))['assigned'] for ws, _ in players]
                self.assertEqual(sorted(roles), [0, 1])
                hunter, ident = players[roles.index(1)]
                victim, _ = players[roles.index(0)]
                frame = dict(type='pose', ready=True, roundNumber=1, playing=True)
                h, v = pose(-.35), pose(0)
                h[7:10] = [0,1.65,0]
                await send(victim, **frame, assigned=0, p=v)
                await send(hunter, **frame, assigned=1, p=h)
                h[22] = .85
                await send(hunter, **frame, assigned=1, p=h)
                state = await send(victim, **frame, assigned=0, p=v)
                self.assertEqual(state['vital']['holdPart'], BODY)
                self.assertEqual(state['vital']['holder'], ident)
                # Roll the wrist half a turn while the grip is closed.
                h[10:14] = [0,0,1,0]
                await send(hunter, **frame, assigned=1, p=h)
                turned = await send(victim, **frame, assigned=0, p=v)
                self.assertTrue(turned['vital']['wristCarry'])
                self.assertAlmostEqual(turned['vital']['carryOffset']['y'], .05, places=3)
                self.assertEqual(turned['damage'], 0)
                h[22] = 0
                await send(hunter, **frame, assigned=1, p=h)
                state = await send(victim, **frame, assigned=0, p=v)
                self.assertNotIn('holder', state['vital'] or {})

    async def test_sandbox_room_boundaries(self):
        async def exchange(ws, **packet):
            await ws.send_json(packet)
            result=await asyncio.wait_for(ws.receive_json(),2)
            self.assertNotIn('error',result)
            return result
        with tempfile.TemporaryDirectory() as folder:
            async with TestClient(TestServer(application(Path(folder),"localhost"))) as client:
                clients=[]
                for code in ("LABA","LABA","LABB"):
                    ws=await client.ws_connect("/room")
                    login=await exchange(ws,id="guest",publicMatch=True,key=secrets.token_hex(32),
                                         session=secrets.token_hex(16),build=64,monsterVersion=12)
                    reply=await exchange(ws,type="join",mode="sandbox",text=code)
                    self.assertEqual(reply['room'],"sandbox/ROOM-"+code)
                    clients.append((ws,login["id"]))
                tick=dict(type='pose',p=pose(0),labTick=True,ready=True)
                ws,writer=clients[0]
                record=dict(id='a'*32,v=1,writer=writer,p=[0]*14)
                await exchange(ws,**tick,spec=[record])
                friend=clients[1][0]
                self.assertEqual([d['id'] for d in (await exchange(friend,**tick))['spec']],[record['id']])
                self.assertFalse((await exchange(friend,**tick))['spec'])
                self.assertFalse((await exchange(clients[2][0],**tick))['spec'])
