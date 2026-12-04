"""Single invitation-only Fern test room, TLS over TCP. Python 3.10+."""
import base64
import os
import sqlite3
import argparse
import asyncio
import hashlib
import json
import math
import re
import secrets
import ssl
import time
from pathlib import Path
from coin_store import CoinStore
from playtest import Playtest, clean, specimen, CATALOGUE, REVIEWED_AWARDS
from modes import Hunt, BITS, CARRY, PAID, FORMS, WIN_REWARD, SHAPESHIFTER, INFECTION
from monster import MonsterRoom
from badges import Badges, CATALOG
from locker import Locker
from pose_guard import PoseGuard
from fern_owner import OwnerModeration
from owner_console import Console

OWNER_ID = "5275194315"


class Room:
    def __init__(self, accounts, database, public=False):
        self.public = public
        self.accounts = accounts
        with sqlite3.connect(database) as db:
            db.execute("CREATE TABLE IF NOT EXISTS player_ids (account TEXT PRIMARY KEY, public_id TEXT UNIQUE NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS apex_owner_target(slot INTEGER PRIMARY KEY CHECK(slot=1), public_id TEXT NOT NULL)")
            # A saved override from an older build cannot transfer this role.
            self.owner_number=OWNER_ID
            db.execute("INSERT OR REPLACE INTO apex_owner_target VALUES(1,?)", (OWNER_ID,))
            registered=db.execute("SELECT account FROM player_ids WHERE public_id=?", (self.owner_number,)).fetchone()
        self.policy = OwnerModeration(database, registered[0] if registered else "<unassigned>")
        self.id_cache={}
        self.peers = {}
        self.poses = {}
        self.monsters=MonsterRoom(self.public_id)
        self.hunts={}
        self.specimens={}
        self.machine_times={}
        self.gifts_everyone=False
        self.playtest=Playtest(database)
        self.wardrobes={}
        self.refresh=set()
        self.doors={}
        self.wing={}
        self.balances={}
        self.preferred={}
        self.slots = {}
        self.lobbies = {}
        self.names = {}
        self.audio = {}
        catalog_file = Path(__file__).with_name("shop_offers.json")
        self.button_offers = set()
        if catalog_file.exists():
            for offer in json.loads(catalog_file.read_text(encoding="utf-8-sig"))["offers"]:
                reward, price = offer["reward"], offer["price"]
                if reward not in PAID or type(price) is not int or not 0 <= price <= 2147483647:
                    raise ValueError("Invalid entry in shop_offers.json")
                self.button_offers.add((reward, price))
        self.lockers=Locker(database)
        self.store=CoinStore(database)
        self.badge_store=Badges(database)
        self.badge_slots={}
        self.titles={}
        self.outfits={}
        self.originals={}
        self.carry={}
        self.gear={}
        self.database = database
        self.console = Console(self)
        with sqlite3.connect(database) as db:
            db.execute("CREATE TABLE IF NOT EXISTS display_names(account TEXT PRIMARY KEY,nick TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS title_slots(account TEXT PRIMARY KEY,title TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS friend_links (sender TEXT, recipient TEXT, PRIMARY KEY(sender,recipient))")
            db.execute("CREATE TABLE IF NOT EXISTS reports (created INTEGER, lobby TEXT, reporter TEXT, target TEXT)")


    def tick_room(self, room):
        members=[p for p,r in self.lobbies.items() if r==room]
        if not members:
            self.hunts.pop(room,None)
            self.doors.pop(room,None)
            self.machine_times.pop(room,None)
            self.console.rooms.pop(room,None)
        if members and room.startswith("hunt/") and room not in self.hunts:self.hunts[room]=Hunt()
        hunt=self.hunts.get(room)
        if hunt:
            before = {p: hunt.phase(p) for p in members}
            volunteers = {}
            if not hunt.mode or hunt.mode == INFECTION:
                for p in members:
                    selected = self.preferred.get(p, 0)
                    item = "starter_monster" if selected == 1 else "og_monster"
                    if selected and item in self.wardrobes.get(p, {}).get("owned", ()):
                        volunteers[p] = selected
            winners = hunt.tick(members, self.monsters, time.monotonic(), volunteers)
            moved = [p for p in members if before[p] != hunt.phase(p)]
            for p in moved:
                self.monsters.forget(p)
                self.wing.pop(p, None)
                self.poses.pop(p, None)
            if winners:
                with sqlite3.connect(self.database) as db:
                    for p in winners:
                        db.execute("UPDATE wallets SET coins=min(coins+?,2147483646) WHERE player=?",
                                   (WIN_REWARD, p))
                        self.balances[p] = db.execute(
                            "SELECT coins FROM wallets WHERE player=?", (p,)).fetchone()[0]
        return hunt

    def public_id(self, account):
        if account in self.id_cache:return self.id_cache[account]
        with sqlite3.connect(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT public_id FROM player_ids WHERE account=?",(account,)).fetchone()
            if row:
                self.id_cache[account]=row[0];return row[0]
            # Only operator binding may allocate the reserved number on an empty host.
            # An existing profile keeps its number even if environment settings change.
            candidate = None
            if account == os.environ.get("APEX_OWNER_PROFILE"):
                candidate = self.owner_number
            elif re.fullmatch(r"Guest-[0-9a-f]{20}", account):
                candidate = str(1000000000 + int(account[6:14], 16))
            while True:
                ident=candidate or str(10000000+secrets.randbelow(90000000))
                candidate=None
                if ident==self.owner_number and account!=os.environ.get("APEX_OWNER_PROFILE",""):continue
                if db.execute("INSERT OR IGNORE INTO player_ids VALUES (?,?)",(account,ident)).rowcount:
                    self.id_cache[account]=ident;return ident

    def match(self, exclude=None, mode="sandbox", avoid=None):
        prefix=mode+"/PUB-"
        counts={}
        for account,room in self.lobbies.items():
            if account!=exclude and room.startswith(prefix):counts[room]=counts.get(room,0)+1
        available=[r for r in counts if counts[r]<16 and r!=avoid and not self.console.state(r)["locked"]]
        if available:return min(available,key=lambda r:(-counts[r],r))
        number=1
        while prefix+"%03d"%number in counts or prefix+"%03d"%number in self.lobbies.values() and self.console.state(prefix+"%03d"%number)["locked"] or prefix+"%03d"%number==avoid:number+=1
        return prefix+"%03d"%number

    async def serve(self, reader, writer):
        name = None
        async def receive():
            return json.loads(await asyncio.wait_for(reader.readline(), 15))
        async def reply(**values):
            values["online"]=len(self.peers)
            writer.write((json.dumps(values, separators=(",",":"))+"\n").encode())
            await asyncio.wait_for(writer.drain(), 5)
        try:
            login = await receive()
            user = login.get("id","")
            a = self.accounts.get(user)
            key = hashlib.sha256(login.get("key","").encode()).hexdigest()
            guest=login.get("publicMatch") is True
            if guest and self.public and re.fullmatch(r"[0-9a-f]{64}",login.get("key","")):
                user="Guest-"+key[:20]
                allowed=True
            else:allowed=not guest and a and secrets.compare_digest(a["hash"],key)
            if not allowed or not self.policy.may_join(user):
                await reply(error="Access denied"); return
            if user in self.peers:
                await reply(error="Account already connected"); return
            selected="hub"
            initial=self.match(mode=selected)
            if sum(v==initial for v in self.lobbies.values())>=16:
                await reply(error="Room full"); return
            name=user
            self.peers[name]=writer
            self.lobbies[name]=initial
            self.names[name]=("Fern"+key[:4] if guest else name); self.audio[name]=[]
            with sqlite3.connect(self.database) as db:
                saved=db.execute("SELECT nick FROM display_names WHERE account=?",(name,)).fetchone()
                self.names[name]=self.playtest.nick(name) or self.names[name]
            self.slots[name]=next(i for i in range(16) if all(self.lobbies[k]!=initial or v!=i for k,v in self.slots.items()))
            last_keeper_jump=0
            guard=PoseGuard();arrival=None;seen_spec={};phase=None
            last_report=0
            tokens=8.
            last_command=time.monotonic()
            violations=0
            inventory=self.lockers.load(name)
            self.balances[name]=inventory["coins"]
            inventory["owned"]=self.lockers.load(name)["owned"]
            player_number=self.public_id(name)
            bound_account=os.environ.get("APEX_OWNER_PROFILE")
            game_owner=(player_number==self.owner_number and
                        (not bound_account or name==bound_account))
            if game_owner:self.policy.owner=name
            badge_state=self.badge_store.state(name,owner=game_owner)
            allowed_titles=["content_creator","beta_tester","moderator","owner"]
            with sqlite3.connect(self.database) as db:
                row=db.execute("SELECT title FROM title_slots WHERE account=?",(name,)).fetchone()
            ward=self.playtest.wardrobe(name,self.lockers,self.badge_store,game_owner)
            self.wardrobes[name]=ward
            inventory["owned"]=ward["owned"];badge_state["badges"]=ward["badges"];allowed_titles=ward["titles"]
            next_inventory=0
            self.titles[name]=row[0] if row and row[0] in allowed_titles else ""
            with sqlite3.connect(self.database) as db:
                slot=db.execute("SELECT badge FROM badge_slots WHERE player=?",(name,)).fetchone()
            badge_state["badge"]=slot[0] if slot and slot[0] in ward["badges"] else ""
            self.badge_slots[name]=badge_state["badge"]
            if inventory["equipped"] not in ward["owned"]:
                inventory["equipped"]=""
            self.outfits[name]=inventory["equipped"]
            await reply(paidStore=self.store.enabled,giftTools=False,**self.console.permissions(name),titles=allowed_titles,title=self.titles[name],monsterVersion=8,slot=self.slots[name],room=initial,id=player_number,owner=game_owner,nick=self.names[name],**inventory,**badge_state)
            while True:
                req=await receive()
                action=req.get("type")
                if action!="pose":
                    now=time.monotonic()
                    tokens=min(8.,tokens+(now-last_command)*2)
                    last_command=now
                    if tokens<1:
                        await reply(error="Please wait before pressing again")
                        await asyncio.sleep(.1)
                        continue
                    tokens-=1
                if action in ("friendadd","friendremove"):
                    target_id=req.get("text")
                    with sqlite3.connect(self.database) as db:
                        if action=="friendadd":
                            if not any(self.public_id(k)==target_id and k!=name and place==self.lobbies[name] for k,place in self.lobbies.items()):
                                await reply(error="Choose someone in your room");continue
                            db.execute("INSERT OR IGNORE INTO friend_links VALUES (?,?)",(player_number,target_id))
                        else:
                            db.execute("DELETE FROM friend_links WHERE sender=? AND recipient=?",(player_number,target_id))
                    await reply(message="Friends updated");continue
                if action in ("join","public","mode","follow","code","create"):
                    selected=req.get("mode") or "hub"
                    if selected not in ("hub","sandbox","hunt"):
                        await reply(error="Unknown mode");continue
                    code=req.get("text","")
                    current=self.lobbies[name].split("/",1)[1]
                    if action=="follow":
                        target=next((k for k in self.peers if self.public_id(k)==code),None)
                        if target is None:
                            await reply(error="Friend is offline");continue
                        destination=self.lobbies[target]
                        if "/ROOM-" in destination:
                            await reply(error="Ask your friend for the private room code");continue
                        code=destination
                    elif action=="create":
                        while True:
                            pin=str(10000000+secrets.randbelow(90000000))
                            code=selected+"/ROOM-"+pin
                            if clean(pin,True) and code not in self.lobbies.values():break
                    elif action=="public" or (action=="mode" and current.startswith("PUB-")):
                        code=self.match(name,selected,self.lobbies[name] if action=="mode" else None)
                    else:
                        if action=="mode":code=current.removeprefix("ROOM-")
                        if not clean(code,True):
                            await reply(error="Choose a different code using 1-12 letters or digits");continue

                        code=selected+"/ROOM-"+code
                    taken={self.slots[k] for k in self.peers if k!=name and self.lobbies[k]==code}
                    if code!=self.lobbies[name] and self.console.state(code)["locked"] and not game_owner:
                        await reply(error="Lobby locked");continue
                    if len(taken)>=16:
                        await reply(error="Lobby full");continue
                    if code==self.lobbies[name]:
                        await reply(slot=self.slots[name],room=code,**self.console.permissions(name));continue
                    guard=PoseGuard();arrival=None;seen_spec={};phase=None
                    self.preferred.pop(name,None)
                    self.console.leave(name);previous=self.lobbies[name];self.lobbies[name]=code;self.tick_room(previous);self.specimens.pop(previous,None) if previous not in self.lobbies.values() else None;self.slots[name]=next(i for i in range(16) if i not in taken)
                    self.wing.pop(name,None);self.poses.pop(name,None);self.monsters.forget(name);self.audio[name].clear()
                    for q in self.audio.values():q[:]=[clip for clip in q if clip["id"]!=self.public_id(name)]
                    await reply(slot=self.slots[name],room=code,**self.console.permissions(name));continue
                room=self.lobbies[name]
                hunt=self.tick_room(room)
                if action == "vote":
                    if not hunt or req.get("mode") != room or req.get("roundNumber") != hunt.number:
                        await reply(error="Vote in the monster lobby")
                        continue
                    try:
                        hunt.vote(name, req.get("selected"), req.get("seconds"), req.get("text"))
                        self.tick_room(room)
                        await reply(message="Vote saved")
                    except ValueError as error:
                        await reply(error=str(error))
                    continue
                if action == "machine":
                    machine = req.get("text")
                    if not room.startswith("sandbox/") or req.get("mode") != room or machine not in ("1", "2"):
                        await reply(error="Choose a machine in Sandbox")
                        continue
                    ready = self.machine_times.setdefault(room, {})
                    if now < ready.get(machine, 0):
                        await reply(error="Machine busy")
                        continue
                    ready[machine] = now + 3
                    for peer, place in self.lobbies.items():
                        if peer != name and place == room:
                            self.console.signal(peer, "machine", machine)
                    await reply(message="Machine running")
                    continue
                if action=="owner":
                    if hunt and req.get("op") in ("form", "event", "damage"):
                        await reply(error="The round controls forms and damage")
                        continue
                    try:result=self.console.run(name,room,req)
                    except ValueError as error:result=dict(error=str(error))
                    await reply(**result);continue
                if action=="shutter" and room.startswith("hub/"):
                    self.doors[room]=not self.doors.get(room,False)
                    await reply(door=self.doors[room]);continue
                if action=="title":
                    title=req.get("text")
                    if title!="" and title not in self.wardrobes[name]["titles"]:
                        await reply(error="Title unavailable");continue
                    with sqlite3.connect(self.database) as db:
                        db.execute("INSERT OR REPLACE INTO title_slots VALUES (?,?)",(name,title))
                    self.titles[name]=title
                    await reply(title=title,message="Name tag saved");continue
                if action=="coinsync":
                    try:
                        balance=await self.store.sync(name,req.get("text"),req.get("item"))
                        self.balances[name]=balance
                        await reply(message="Wallet synced",coins=balance)
                    except ValueError as e:await reply(error=str(e))
                    except Exception:await reply(error="Quest store could not sync. Retry on the coin screen")
                    continue
                if action=="claimog":
                    from modes import FREE
                    with sqlite3.connect(self.database) as db:
                        db.executemany("INSERT OR IGNORE INTO locker_items VALUES(?,?)",[(name,item) for item in FREE if item.startswith("og_")])
                    ward=self.playtest.wardrobe(name,self.lockers,self.badge_store,game_owner)
                    self.wardrobes[name]=ward
                    await reply(message="OG set claimed",**ward);continue
                if action in ("buy","buttonbuy"):
                    item=req.get("text")
                    price=req.get("seconds") if action=="buttonbuy" else min((cost for reward,cost in self.button_offers if reward==item),default=500)
                    if action=="buttonbuy" and (not isinstance(item,str) or type(price) is not int or (item,price) not in self.button_offers):
                        await reply(error="This offer has not been published on the host");continue
                    if isinstance(item, str) and item in FORMS:
                        if action != "buy" or not hunt or hunt.playing(name):
                            await reply(error="Buy forms in the Be the Monster lobby")
                            continue
                        ward = self.playtest.wardrobe(name,self.lockers,self.badge_store,game_owner)
                        if item in ward["owned"]:
                            await reply(message="Already owned", coins=self.balances[name], **ward)
                            continue
                        with sqlite3.connect(self.database) as db:
                            restriction = db.execute(
                                "SELECT 1 FROM test_access WHERE account=? AND item=? AND enabled=0 "
                                "AND (expires=0 OR expires>?)", (name, item, time.time())
                            ).fetchone()
                        if restriction:
                            await reply(error="This form has been disabled")
                            continue
                    msg=self.lockers.buy(name,item,unlimited=False,price=price) if isinstance(item,str) else "Item unavailable"
                    inventory=self.lockers.load(name)
                    self.wardrobes[name]=self.playtest.wardrobe(name,self.lockers,self.badge_store,game_owner)
                    inventory["owned"]=self.wardrobes[name]["owned"]
                    self.balances[name]=inventory["coins"]
                    await reply(message=msg,**inventory,badges=self.wardrobes[name]["badges"],
                                titles=self.wardrobes[name]["titles"],badge=self.badge_slots[name]);continue
                if action in ("badge","equip","moderate") and self.monsters.forms.get(name):
                    await reply(error="Return to normal form first");continue
                if action=="badge":
                    item=req.get("text")
                    if item and item not in self.wardrobes[name]["badges"]:
                        await reply(error="Badge unavailable");continue
                    with sqlite3.connect(self.database) as db:db.execute("INSERT OR REPLACE INTO badge_slots VALUES (?,?)",(name,item))
                    self.badge_slots[name]=item
                    await reply(message="Badge saved",badge=item);continue
                if action=="equip":
                    item=req.get("text")
                    if item and item not in self.wardrobes[name]["owned"] or not self.lockers.equip(name,item):
                        await reply(error="Item unavailable");continue
                    self.outfits[name]=item
                    await reply(message="Locker saved",equipped=item);continue
                if action=="profile":
                    nick=req.get("text","")
                    if not clean(nick):
                        await reply(error="Choose a different name using 1-16 letters or digits");continue
                    with sqlite3.connect(self.database) as db:
                        db.execute("INSERT OR REPLACE INTO display_names VALUES (?,?)",(name,nick.strip()))
                    self.names[name]=nick.strip();await reply(message="Name saved");continue
                if action=="report":
                    target=next((k for k in self.peers if self.public_id(k)==req.get("text")),None)
                    if target==name or self.lobbies.get(target)!=self.lobbies[name] or time.monotonic()-last_report<5:
                        await reply(error="Report unavailable");continue
                    with sqlite3.connect(self.database) as db:
                        db.execute("INSERT INTO reports VALUES (?,?,?,?)",(int(time.time()),self.lobbies[name],name,target))
                    last_report=time.monotonic();await reply(message="Report recorded");continue
                if action=="gift":
                    await reply(error="Use the owner menu");continue
                if action=="moderate":
                    seconds=req.get("seconds")
                    try:
                        result=self.console.run(name,room,dict(op="kick" if seconds==0 else "ban",text=req.get("text"),seconds=seconds,nonce=secrets.token_hex(16)))
                    except ValueError as error:result=dict(error=str(error))
                    await reply(**result);continue
                if action!="pose":break
                p=req.get("p")
                if not isinstance(p,list) or len(p)!=33 or any(type(v) not in (int,float) or abs(v)>10000 or not math.isfinite(v) for v in p):break
                if hunt:
                    requested = req.get("selected")
                    self.preferred[name] = requested if type(requested) is int and requested in (1, 2) else 0
                    current = hunt.phase(name)
                    if current != phase:
                        guard = PoseGuard()
                        arrival = None
                        phase = current
                    # Wait for acknowledgment of the new spawn. Never sweep a hand
                    # between distant lobbies, even if an old pose crosses the deadline.
                    if current != (req.get("roundNumber"), req.get("playing"), req.get("assigned", 0)):
                        req["ready"] = False
                if req.get("ready") is True:
                    form=req.get("form",0)
                    form=form if type(form) is int and form in (1,2) else 0
                    control=self.console.state(room)
                    owned = self.wardrobes[name]["owned"]
                    if not room.startswith("sandbox/") or (form == 2 and "og_monster" not in owned and "og_top_hat" not in owned):
                        form = 0
                    if self.console.allowed(name) and self.console.flag(name,"form"):form=self.console.flag(name,"form")
                    if hunt:
                        form = hunt.hunters.get(name, 0)
                        disguised = form and hunt.mode == SHAPESHIFTER and req.get("disguised") is True
                        if disguised:
                            form = 0
                    landing=self.console.landings.get(name)
                    if landing and time.monotonic()>landing[1]:self.console.landings.pop(name,None)
                    elif landing and math.dist(p[:3],landing[0])<3.5:guard=PoseGuard();self.console.landings.pop(name,None)
                    frozen=self.console.flag(name,"freeze")
                    if frozen and name in self.poses:p=self.poses[name]

                    if req.get("returning") is True and arrival and guard.position and math.dist(p[:3],arrival)<2 and math.dist(p[:3],guard.position)>2.5:guard=PoseGuard()
                    jump=req.get("keeperJump",0)
                    keeper_move=self.console.allowed(name) and type(jump) is int and jump>last_keeper_jump
                    pose_guard=PoseGuard() if keeper_move else guard
                    speed=max(self.console.flag(name,"speed"),self.console.flag(name,"jump"))
                    if pose_guard.accepts(p,time.monotonic(),1.85 if form else 1.05,speed):
                        guard=pose_guard
                        if keeper_move:last_keeper_jump=jump
                        if hunt and not hunt.playing(name):self.monsters.pause(name);self.monsters.forms[name]=0
                        else:
                            immune={k for k in self.peers if self.console.flag(k,"god")}
                            swings=None if frozen or keeper_move else req.get("swings")
                            enabled = bool(hunt.mode) if hunt else bool(control["damage"])
                            if hunt:
                                allies = hunt.hunters.keys() if name in hunt.hunters else hunt.survivors
                                immune.update(allies - {name})
                                if disguised:
                                    immune.update(hunt.survivors)
                            self.monsters.observe(name,room,p,form,time.monotonic(),enabled,immune,swings)
                        carry=req.get("carry",0)
                        self.carry[name]=carry if not form and type(carry) is int and 0<=carry<=54 and (carry&7)<=6 and ((carry>>3)&7)<=6 and ((carry&7)==0 or (carry&7)!=(carry>>3)) else 0
                        outfit=req.get("originals",0)
                        self.originals[name]=outfit if not form and type(outfit) is int and 0<=outfit<=2047 and all((outfit & group).bit_count() <= 1 for group in (1|4|128, 16|32|256, 64|512, 2|8)) else 0
                        valid=set(self.wardrobes[name]["owned"])
                        self.originals[name]&=sum(bit for key,bit in BITS.items() if key in valid)
                        for shift in (0,3):
                            if CARRY[(self.carry[name]>>shift)&7] not in valid:self.carry[name]&=~(7<<shift)
                        state=req.get("gear",0)
                        state=state if type(state) is int and 0<=state<=127 and not form else 0
                        slots=self.carry[name];left=state&3 if (slots&7) else 0;right=(state>>2)&3 if slots>>3 else 0
                        left=left if left in (1,2) else 0;right=right if right in (1,2) and right!=left else 0
                        glow=(state&16) if (slots&7)==5 or slots>>3==5 else 0
                        brace=(state&32) if left and not right else (state&64) if right and not left else 0
                        self.gear[name]=left|(right<<2)|glow|brace
                        if arrival is None:arrival=p[:3]
                        self.poses[name]=p
                        wire=req.get("wing");self.wing[name]=wire if isinstance(wire,str) and len(wire)<4800 else ""
                        violations=max(0,violations-1)
                    else:
                        violations+=1
                        if violations>=12:
                            await reply(error="Movement rejected by host")
                            break
                else:
                    self.poses.pop(name,None);self.monsters.pause(name)
                room=self.lobbies[name]
                clip=req.get("voice")
                if not self.console.flag(name,"mute") and clip and isinstance(clip,str) and len(clip)<=4280 and req.get("ready") is True:
                    block=base64.b64decode(clip,validate=True)
                    if len(block)<=3200 and len(block)%2==0:
                        for k,q in self.audio.items():
                            if k!=name and self.lobbies[k]==room:
                                q.append(dict(id=self.public_id(name),data=clip))
                                if len(q)>24:del q[0]
                outgoing,self.audio[name]=self.audio[name],[]
                hunt=self.tick_room(room)
                state=hunt.state(name,time.monotonic()) if hunt else dict(mode="sandbox")
                if room.startswith("sandbox/"):
                    records=self.specimens.setdefault(room,{})
                    incoming=req.get("spec");rejected=[]
                    if isinstance(incoming,list) and not self.console.state(room)["dummyfreeze"]:
                        for update in sorted((d for d in incoming[:16] if isinstance(d,dict)),key=lambda d:not d.get("gone")):
                            if update.get("writer")!=player_number:continue
                            if not specimen(records,update) and isinstance(update.get("id"),str) and update["id"] not in records:rejected.append(update["id"])
                    if rejected:state["rejected"]=rejected
                    if req.get("labTick"):
                        changed=[]
                        for ident,d in records.items():
                            revision=(d['v'],d['writer'])
                            if seen_spec.get(ident)!=revision:
                                if not d['gone'] or ident in seen_spec:changed.append(d)
                                seen_spec[ident]=revision
                        state["spec"]=changed
                if time.monotonic()>=next_inventory or name in self.refresh:
                    next_inventory=time.monotonic()+1;self.refresh.discard(name)
                    ward=self.playtest.wardrobe(name,self.lockers,self.badge_store,game_owner)
                    if self.wardrobes[name]!=ward:state.update(ward)
                    self.wardrobes[name]=ward
                    if self.outfits.get(name) not in ward["owned"]:self.outfits[name]=""
                    if self.titles.get(name) not in ward["titles"]:self.titles[name]=""
                    if self.badge_slots.get(name) not in ward["badges"]:self.badge_slots[name]=""
                    self.names[name]=self.playtest.nick(name) or ("Fern"+key[:4] if guest else name)
                    state.update(nick=self.names[name],title=self.titles[name],badge=self.badge_slots[name])
                state.update(self.console.take(name,room));state["vital"]=self.monsters.snapshot(name,time.monotonic());state["wallet"]=self.balances[name]+1
                await reply(**state,door=self.doors.get(room,False),damage=self.monsters.damage(name,time.monotonic()),peers=[dict(vital=self.monsters.snapshot(k,time.monotonic()),hidden=bool(self.console.flag(k,"hidden")),god=bool(self.console.flag(k,"god")),keeperOwner=self.console.owner(k),consoleAccess=self.console.allowed(k),wing=self.wing.get(k,""),title=self.titles.get(k,""),form=self.monsters.forms.get(k,0),spectator=bool(hunt and hunt.mode and not hunt.playing(k)),damage=self.monsters.damage(k,time.monotonic()),id=self.public_id(k),nick=self.names[k],p=self.poses.get(k),originals=self.originals.get(k,0),carry=self.carry.get(k,0),gear=self.gear.get(k,0),equipped="" if self.monsters.forms.get(k) else self.outfits.get(k,""),badge="" if self.monsters.forms.get(k) else self.badge_slots.get(k,"")) for k in self.peers if k!=name and self.lobbies[k]==room],audio=outgoing)
                await asyncio.sleep(.025)
        except (TimeoutError,OSError,ValueError,TypeError,KeyError,AttributeError,asyncio.IncompleteReadError):
            pass
        finally:
            if name is not None:
                self.console.leave(name);self.monsters.forget(name);self.carry.pop(name,None);self.gear.pop(name,None);self.originals.pop(name,None);self.badge_slots.pop(name,None)
                self.outfits.pop(name,None);self.wing.pop(name,None)
                previous=self.lobbies.get(name);self.titles.pop(name,None);self.balances.pop(name,None);self.preferred.pop(name,None);self.peers.pop(name,None); self.poses.pop(name,None); self.slots.pop(name,None);self.lobbies.pop(name,None);self.names.pop(name,None);self.audio.pop(name,None);self.tick_room(previous);self.wardrobes.pop(name,None);self.refresh.discard(name)
                if previous not in self.lobbies.values():self.specimens.pop(previous,None)
            writer.close()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--add",metavar="ACCOUNT")
    parser.add_argument("--address",help="Server address reachable from the player device")
    parser.add_argument("--owner-id",help="Verify the registered owner ID")
    parser.add_argument("--owner",action="store_true")
    parser.add_argument("--set-owner",metavar="EXISTING_ACCOUNT",help="Designate an existing private account when no owner is configured")
    parser.add_argument("--port",type=int,default=7788)
    parser.add_argument("--host",default="0.0.0.0")
    parser.add_argument("--public",action="store_true",help="Allow game clients to join public lobbies")
    args=parser.parse_args()
    path=Path("accounts.json")
    accounts=json.loads(path.read_text()) if path.exists() else {}
    if args.owner_id:
        if args.owner_id != OWNER_ID:parser.error("This build reserves the owner role for "+OWNER_ID)
        database=Path(os.environ.get("FERN_STATE_DIR", ".")) / "fern.sqlite3"
        if not database.is_file():
            parser.error("Set FERN_STATE_DIR to the folder containing this host's fern.sqlite3")
        with sqlite3.connect(database) as db:
            row=db.execute("SELECT account FROM player_ids WHERE public_id=?",(args.owner_id,)).fetchone()
            if not row:parser.error("That ID has not joined this host")
            if os.environ.get("APEX_OWNER_PROFILE") and row[0]!=os.environ["APEX_OWNER_PROFILE"]:
                parser.error("That ID belongs to a different account than APEX_OWNER_PROFILE")
        print("Registered owner ID verified.")
        return
    if args.set_owner:
        if args.set_owner not in accounts:parser.error("Choose an existing private account")
        if any(k!=args.set_owner and v.get("owner") for k,v in accounts.items()):parser.error("An owner is already configured")
        accounts[args.set_owner]["owner"]=True
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(accounts));tmp.replace(path)
        print("Owner login configured. Restart the host.")
        return
    if args.add:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,36}",args.add):
            parser.error("Use letters, digits, hyphens or underscores for the account name")
        if args.address and not Path("room.crt").exists():
            parser.error("Create room.crt before provisioning device files")
        if args.add in accounts or (args.owner and any(v["owner"] for v in accounts.values())):
            parser.error("Account or owner already exists")
        key=secrets.token_urlsafe(32)
        accounts[args.add]=dict(hash=hashlib.sha256(key.encode()).hexdigest(),owner=args.owner)
        path.write_text(json.dumps(accounts))
        if args.address:
            device=Path("devices")/args.add
            device.mkdir(parents=True,exist_ok=True)
            pin=hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path("room.crt").read_text())).hexdigest()
            (device/"fern-room.json").write_text(json.dumps(dict(host=args.address,port=args.port,id=args.add,key=key,pin=pin)))
            print("Private device configuration:",device/"fern-room.json")
        else:
            print("Private device key:",key)
        return
    room=Room(accounts,"fern.sqlite3",public=args.public)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("room.crt","room.key")
    print("Device pin:",hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path("room.crt").read_text())).hexdigest(),flush=True)
    async def run():
        server=await asyncio.start_server(room.serve,args.host,args.port,ssl=ctx,limit=16384)
        async with server: await server.serve_forever()
    asyncio.run(run())
if __name__=="__main__": main()
