import asyncio
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from aiohttp.test_utils import TestClient, TestServer
from render_room import application
from monster import BODY
from chase import sweep_body, clear


def rig(x=0., z=0.):
    p=[0.]*33
    for start,dx,dy,dz in ((0,0,0,0),(7,-.51,-.23,.05),(14,.51,-.23,.05)):
        p[start:start+7]=[x+dx,1.6+dy,z+dz,0,0,0,1]
    p[31:]=[1,1]
    return p


class RoundContacts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.client=TestClient(TestServer(application(Path(temp.name),"localhost")))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def exchange(self,ws,**msg):
        await ws.send_json(msg)
        response=await asyncio.wait_for(ws.receive_json(),2)
        self.assertNotIn("error",response,response)
        return response

    async def round(self,form):
        users=[]
        for _ in range(2):
            ws=await self.client.ws_connect('/room')
            welcome=await self.exchange(ws,publicMatch=True,id="guest",key=secrets.token_hex(32),session=secrets.token_hex(16),monsterVersion=12,build=63)
            joined=await self.exchange(ws,type="join",mode="hunt",text="IMPACT")
            if form!=1:
                purchase=await self.exchange(ws,type="buy",text={3:"brute_monster",5:"hollowjaw_monster"}[form])
                self.assertIn({3:"brute_monster",5:"hollowjaw_monster"}[form],purchase["owned"])
            users.append((ws,welcome['id']))
        idle=dict(type="pose",p=rig(),ready=False,selected=form)
        with patch('modes.VOTING_SECONDS',.12):
            for ws,_ in users:await self.exchange(ws,**idle)
            await self.exchange(users[0][0],type="vote",mode=joined["room"],roundNumber=0,selected=1,seconds=120,text="backrooms")
            for ws,_ in users:await self.exchange(ws,**idle)
            await asyncio.sleep(.15)
            roles=[(await self.exchange(ws,**idle))['assigned'] for ws,_ in users]
        self.assertEqual(sorted(roles),[0,form])
        self.h,self.hid=users[roles.index(form)];self.v,self.vid=users[roles.index(0)]
        self.form=form
        self.frame=dict(type="pose",ready=True,roundNumber=1,playing=True,selected=form)

    async def pose(self,is_hunter,p):
        return await self.exchange(self.h if is_hunter else self.v,**self.frame,p=p,assigned=self.form if is_hunter else 0)

    async def test_blade_two_distinct_contacts_and_repeated_snapshot(self):
        await self.round(3)
        hp,vp=rig(0,-.68),rig()
        await self.pose(False,vp);await self.pose(True,hp)
        # Two different locations on the same arm, working towards the shoulder.
        hp[24]=hp[26]=1
        def contact(fraction):
            shoulder=(-.155,1.455,-.086);wrist=vp[7:10]
            target=[a+(b-a)*fraction for a,b in zip(shoulder,wrist)]
            hp[14:17]=[target[0],target[1],target[2]-.70]
        contact(.91);await self.pose(True,hp)
        one=await self.pose(False,vp)
        c=one['vital']['cuts'][0]
        self.assertEqual(c['link'],3);self.assertAlmostEqual(c['t'],.82,delta=.04)
        self.assertEqual(one['vital']['cutMask'],256)
        again=await self.pose(True,hp)
        remote=next(peer for peer in again['peers'] if peer['id']==self.vid)
        self.assertEqual(remote['vital']['cuts'],one['vital']['cuts'])
        self.assertEqual(len((await self.pose(False,vp))['vital']['cuts']),1)
        hp[24]=hp[26]=0;await self.pose(True,hp)
        for _ in range(6):
            await asyncio.sleep(.211);await self.pose(False,vp);await self.pose(True,hp)
        contact(.64);hp[24]=hp[26]=1;await self.pose(True,hp)
        cuts=(await self.pose(False,vp))['vital']['cuts']
        self.assertEqual(len(cuts),2);self.assertEqual(cuts[1]['link'],3)
        self.assertAlmostEqual(cuts[1]['t'],.28,delta=.05)
        self.assertGreater(cuts[1]['serial'],cuts[0]['serial'])

    async def test_fast_unpressed_fist_crushes_only_contact(self):
        await self.round(5)
        hp,vp=rig(0,-.58),rig()
        hp[14:17]=[-.48,1.38,-.27]
        await self.pose(False,vp);await self.pose(True,hp)
        await asyncio.sleep(.045);hp[16]=.02
        await self.pose(True,hp)
        local=await self.pose(False,vp);v=local['vital']
        self.assertTrue(v['cuts'][0]['crush']);self.assertIn(v['cuts'][0]['link'],(2,3))
        self.assertFalse(v['burst']);self.assertEqual(v['cutMask'],0);self.assertGreater(v['values'][2],0)
        self.assertEqual([v['values'][i] for i in (0,1,3)],[0,0,0])
        remote=await self.pose(True,hp)
        self.assertEqual(remote['peers'][0]['vital']['cuts'],v['cuts'])

    async def test_stationary_hold_and_slow_release_do_no_damage(self):
        await self.round(5);hp,vp=rig(-.3),rig()
        hp[7:10]=[-.11,1.43,-.04];hp[14:17]=[.11,1.43,-.04]
        await self.pose(False,vp);await self.pose(True,hp)
        hp[22]=hp[25]=.85
        for _ in range(8):
            await self.pose(True,hp);await self.pose(False,vp);await asyncio.sleep(.10)
        hp[22]=hp[25]=0;await self.pose(True,hp)
        v=(await self.pose(False,vp))['vital'] or {}
        self.assertFalse(v.get('cuts'));self.assertFalse(v.get('burst'));self.assertFalse(v.get('tossSeq'))
        self.assertEqual(sum(v.get('values',[])),0)
        hp[21]=hp[22]=hp[24]=hp[25]=1
        for _ in range(4):
            await self.pose(True,hp);await self.pose(False,vp);await asyncio.sleep(.06)
        still=(await self.pose(False,vp))['vital'] or {}
        self.assertEqual(sum(still.get('values',[])),0);self.assertFalse(still.get('cuts'))

    async def test_thrown_survivor_hits_gallery_wall_arm_first(self):
        await self.round(5)
        x,z=-60.2,-18.19;vp=rig(x,z);hp=rig(x-.32,z-.35)
        vp[14:17]=[x+.24,1.45,z+.62]
        hp[7:10]=[x,1.61,z];await self.pose(False,vp);await self.pose(True,hp)
        hp[22]=.88;await self.pose(True,hp)
        v=(await self.pose(False,vp))['vital']
        self.assertEqual(v['holdPart'],BODY)
        for _ in range(3):
            await asyncio.sleep(.05);await self.pose(False,vp);await self.pose(True,hp)
        await asyncio.sleep(.04);hp[9]+=.244;hp[22]=0
        await self.pose(True,hp);launch=(await self.pose(False,vp))['vital']
        self.assertGreater(launch['tossVelocity']['z'],4);self.assertFalse(launch.get('cuts'))
        await asyncio.sleep(.24);v=(await self.pose(False,vp))['vital']
        self.assertTrue(v['cuts'][0]['crush']);self.assertIn(v['cuts'][0]['link'],(4,5))
        self.assertFalse(v['burst']);self.assertEqual(len(v['cuts']),1)

    def test_gallery_paths_match_host_collision(self):
        for z in (-32,-64):
            for x in (-63.25,-52.15):
                self.assertTrue(clear((x,1.25,z+11.55),(x,1.25,z+13.0)))
                self.assertFalse(clear((x,2.9,z+11.55),(x,2.9,z+13.0)))
            self.assertTrue(clear((-63.25,1.4,z+13.2),(-60.,1.4,z+13.2)))
            self.assertFalse(clear((-60.,1.4,z+14.5),(-60.,1.4,z+16.2)))
        self.assertIsNone(sweep_body([((0,20,0),.12,0)],(3,0,0),"hunt/LAB"))


    def test_floor_impact_uses_normal_speed_and_first_part(self):
        result=sweep_body([((0,1.6,0),.155,0),((0,.8,0),.083,2)],(1.,-5.,0),"hunt/LAB")
        self.assertIsNotNone(result)
        elapsed,point,region,outward,speed=result
        self.assertLess(elapsed,.2);self.assertEqual(region,2);self.assertEqual(outward,(0.,-1.,0.));self.assertGreater(speed,5)
        # A fast tangent along the wall is a graze. Only the normal speed counts.
        tangent=sweep_body([((-60.,1.6,-16.82),.10,0)],(5.8,0,.85),"hunt/LAB")
        self.assertIsNotNone(tangent);self.assertLess(tangent[-1],1.1)
