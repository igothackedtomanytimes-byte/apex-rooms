import asyncio
import secrets
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from render_room import application

def pose():
    data=[0.]*33
    for i,x in ((0,0.),(7,-.3),(14,.3)):
        data[i:i+7]=[x,1.5 if i==0 else 1.25,0.,0.,0.,0.,1.]
    data[31:]=[1.,1.]
    return data

class SharedPractice(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.client=TestClient(TestServer(application(Path(temp.name),"localhost")))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def send(self, ws, **packet):
        await ws.send_json(packet)
        response=await asyncio.wait_for(ws.receive_json(),2)
        self.assertNotIn("error",response)
        return response

    async def join(self, code="BENCH"):
        ws=await self.client.ws_connect("/room")
        login=await self.send(ws,id="guest",publicMatch=True,key=secrets.token_hex(32),
                              session=secrets.token_hex(16),monsterVersion=12,build=63)
        self.assertEqual(login["labVersion"],2)
        await self.send(ws,type="join",mode="sandbox",text=code)
        await self.tick(ws)
        return ws,login["id"]

    async def tick(self,ws,**values):
        return await self.send(ws,type="pose",p=pose(),ready=True,labTick=True,**values)

    def specimen(self,writer):
        part=[.3,1.25,0,0,0,0,1]
        hit=dict(serial=1,link=3,t=.54,offset=dict(x=.02,y=0,z=.01),
                 normal=dict(x=0,y=1,z=0),radius=.09,crush=True)
        return dict(id="b"*32,managed=True,v=1,writer=writer,p=part*2,limbs=part,
                    vital=dict(seq=1,blood=95,region=2,stability=86,values=[0,0,24,0],force=.7,
                               stretch=0,cuts=[hit]),lightHits=1,bleed=1.2,bleedLeft=12)

    async def test_authority_cut_handoff_reset_and_room_isolation(self):
        a,aid=await self.join()
        b,bid=await self.join()
        outsider,_=await self.join("OTHER")
        rec=self.specimen(aid);key=rec["id"]
        await self.tick(a,spec=[rec])
        first=(await self.tick(b))["spec"][0]
        self.assertEqual(first["vital"]["cuts"],rec["vital"]["cuts"])
        self.assertEqual(first["writer"],aid)
        self.assertFalse((await self.tick(outsider,labClaim=key))["spec"])
        rec.update(v=2,busy=True)
        await self.tick(a,spec=[rec])
        self.assertEqual((await self.tick(b,labClaim=key))["spec"][0]["writer"],aid)
        rec.update(v=3,busy=False)
        await self.tick(a,spec=[rec])
        await asyncio.sleep(.52)
        handoff=(await self.tick(b,labClaim=key))["spec"][0]
        self.assertEqual((handoff["writer"],handoff["v"]),(bid,4))
        changed=dict(rec,v=5,writer=bid,heat=20)
        await self.tick(b,spec=[changed])
        result=(await self.tick(a,spec=[dict(rec,v=20,heat=95)]))["spec"][0]
        self.assertEqual((result["writer"],result["heat"],result["lightHits"]),(bid,20,1))
        self.assertEqual(result["vital"]["cuts"],first["vital"]["cuts"])
        await b.close()
        await asyncio.sleep(.05)
        inherited=(await self.tick(a))["spec"][0]
        self.assertEqual(inherited["writer"],aid)
        self.assertEqual(inherited["heat"],20)
        reset=dict(rec,gone=True,v=9)
        self.assertIn(key,(await self.tick(a,spec=[reset]))["retired"])
        self.assertIn(key,(await self.tick(a,spec=[reset]))["retired"])
        late,_=await self.join()
        self.assertFalse((await self.tick(late))["spec"])
        self.assertFalse((await self.tick(outsider))["spec"])

    async def test_gift_flight_and_detonation_are_visible_in_same_lab(self):
        thrower,player=await self.join()
        viewer,_=await self.join()
        other,_=await self.join("OTHER")
        origin=dict(x=.3,y=1.25,z=0.)
        gift=dict(serial=1,stage=1,origin=origin,point=origin,direction=dict(x=0,y=0,z=1))
        await self.tick(thrower,form=2,labFlight=gift)
        peer=next(s for s in (await self.tick(viewer))["peers"] if s["id"]==player)
        self.assertEqual(peer["flight"]["stage"],1)
        await self.tick(thrower,form=2,labFlight=dict(gift,stage=4,point=dict(x=.3,y=1.25,z=.12)))
        peer=next(s for s in (await self.tick(viewer))["peers"] if s["id"]==player)
        self.assertEqual(peer["flight"]["stage"],4)
        self.assertFalse((await self.tick(other))["peers"])

