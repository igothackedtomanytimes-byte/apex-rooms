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
from playtest import Playtest, clean, specimen, take_specimen, lab_gift, CATALOGUE, REVIEWED_AWARDS
from modes import Hunt, BITS, CARRY, PAID, FORMS, FORM_IDS, WIN_REWARD, SHAPESHIFTER, INFECTION
from monster import MonsterRoom, pose_reach
from throws import Projectiles
import chase
from badges import Badges, CATALOG
from locker import Locker
from pose_guard import PoseGuard
from fern_owner import OwnerModeration
from owner_console import Console

MAX_WING_LENGTH = 12288
OWNER_ID = "22409384"
RESUME_SECONDS = 15


def owner_profile(account):
    return hashlib.sha256(account.encode()).hexdigest() == "dd265a65e60c0c1c0397b9001a2bfa6e426bbcfa16de37406001f9bc2146c34f"


def room_access(pose, area, owner, titles):
    """ServiceDeck doors are 9.69 m behind each lobby's ServicePortal marker."""
    for zone, x, z in (("hub", 0, -7), ("hunt", -6, -42)):
        dx, depth = pose[0] - x, z - pose[2]
        if abs(dx) > 7.5 or not 9.69 < depth < 14.18:
            continue
        if zone != area:
            return False
        role = "staff" if dx < -2.5 else "admin" if dx < 2.5 else "owner"
        return owner or "delegated_owner" in titles or role != "owner" and (role in titles or "co_owner" in titles)
    return True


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
        self.policy = OwnerModeration(database, registered[0] if registered and owner_profile(registered[0]) else "<unassigned>")
        self.id_cache={}
        self.peers = {}
        self.poses = {}
        self.pose_times = {}
        self.snow = {}
        self.sessions = {}
        self.parked = {}
        self.removed = {}
        self.monsters=MonsterRoom(self.public_id)
        self.throws=Projectiles(self)
        self.hunts={}
        self.specimens={}
        self.lab_flights={}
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
            chase.release_times.pop(room, None)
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
                    item = FORM_IDS[selected]
                    if selected and item in self.wardrobes.get(p, {}).get("owned", ()):
                        volunteers[p] = selected
            winners = hunt.tick(members, self.monsters, time.monotonic(), volunteers)
            if not hunt.mode:
                self.doors.pop(room, None)
                chase.release_times.pop(room, None)
            moved = [p for p in members if before[p] != hunt.phase(p)]
            for p in moved:
                self.throws.reset(p)
                self.monsters.forget(p)
                self.wing.pop(p, None)
                self.poses.pop(p, None)
            if winners:
                with sqlite3.connect(self.database) as db:
                    pool = sorted(winners)
                    secrets.SystemRandom().shuffle(pool)
                    share, remainder = divmod(WIN_REWARD,len(pool))
                    for i,p in enumerate(pool):
                        db.execute("UPDATE wallets SET coins=min(coins+?,2147483646) WHERE player=?",
                                   (share + int(i < remainder), p))
                        self.balances[p] = db.execute(
                            "SELECT coins FROM wallets WHERE player=?", (p,)).fetchone()[0]
        return hunt

    def public_id(self, account):
        if account in self.id_cache:return self.id_cache[account]
        with sqlite3.connect(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT public_id FROM player_ids WHERE account=?",(account,)).fetchone()
            if row and owner_profile(account) and row[0] != OWNER_ID:
                if not db.execute("SELECT 1 FROM player_ids WHERE public_id=?", (OWNER_ID,)).fetchone():
                    db.execute("UPDATE player_ids SET public_id=? WHERE account=?", (OWNER_ID,account))
                    for column in ("sender","recipient"):
                        db.execute(f"UPDATE OR IGNORE friend_links SET {column}=? WHERE {column}=?", (OWNER_ID,row[0]))
                    row=(OWNER_ID,)
            if row:
                self.id_cache[account]=row[0];return row[0]
            # Only operator binding may allocate the reserved number on an empty host.
            # An existing profile keeps its number even if environment settings change.
            candidate = None
            if owner_profile(account):
                candidate = self.owner_number
            elif re.fullmatch(r"Guest-[0-9a-f]{20}", account):
                candidate = str(1000000000 + int(account[6:14], 16))
            while True:
                ident=candidate or str(10000000+secrets.randbelow(90000000))
                candidate=None
                if ident==self.owner_number and not owner_profile(account):continue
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

    def disconnect(self, name):
        # Do not auto-resume a moderator's removal, even after a dropped close
        # frame. A manual login uses a fresh session and still checks bans.
        session = self.sessions.pop(name, None)
        if session:
            self.removed[name] = session
        if name in self.parked:
            self.leave(name)
        elif name in self.peers:
            self.peers[name].close()

    def leave(self, name):
        if name in self.parked:
            self.parked.pop(name)["timer"].cancel()
        self.console.leave(name)
        self.lab_flights.pop(name,None)
        self.throws.reset(name)
        self.monsters.forget(name)
        previous = self.lobbies.get(name)
        for table in (self.peers, self.sessions, self.poses, self.pose_times, self.slots,
                      self.lobbies, self.names, self.snow, self.audio, self.balances, self.preferred,
                      self.titles, self.wardrobes, self.carry, self.gear, self.originals,
                      self.badge_slots, self.outfits, self.wing):
            table.pop(name, None)
        self.refresh.discard(name)
        self.tick_room(previous)
        if previous not in self.lobbies.values():
            self.specimens.pop(previous, None)

    def peer_view(self, who, hunt, now, wing_cache):
        wire = self.wing.get(who, "")
        if wing_cache is not None and wire:
            old, sent = wing_cache.get(who, (None, 0))
            if wire == old and now - sent < 1:
                wire = ""
            else:
                wing_cache[who] = (wire, now)
        form = self.monsters.forms.get(who, 0)
        parcel=self.lab_flights.get(who)
        flight=parcel["flight"] if parcel and now-parcel["stamp"]<.85 and form==2 else self.throws.view(who)
        return dict(
            vital=self.monsters.snapshot(who, now), damage=self.monsters.damage(who, now),
            hidden=bool(self.console.flag(who, "hidden")), god=bool(self.console.flag(who, "god")),
            keeperOwner=self.console.owner(who), consoleAccess=self.console.allowed(who),
            spectator=bool(hunt and hunt.mode and not hunt.playing(who)), form=form, wing=wire,
            title=self.titles.get(who, ""), id=self.public_id(who), nick=self.names[who],
            snow=self.snow.get(who,0), p=self.poses.get(who), stamp=self.pose_times.get(who, 0), flight=flight,
            originals=self.originals.get(who, 0), carry=self.carry.get(who, 0),
            gear=self.gear.get(who, 0), equipped="" if form else self.outfits.get(who, ""),
            badge="" if form else self.badge_slots.get(who, ""))

    async def serve(self, reader, writer):
        name = None
        interrupted = False
        reason = "client closed"
        async def receive():
            data = await asyncio.wait_for(reader.readline(), 20 if name else 15)
            if not data:
                raise ConnectionError("End of stream")
            return json.loads(data)
        async def reply(**values):
            values["online"]=len(self.peers)-len(self.parked)
            writer.write((json.dumps(values, separators=(",",":"))+"\n").encode())
            await asyncio.wait_for(writer.drain(), 10)
        try:
            login = await receive()
            user = login.get("id","")
            a = self.accounts.get(user)
            key = hashlib.sha256(login.get("key","").encode()).hexdigest()
            guest=login.get("publicMatch") is True
            if guest and self.public and re.fullmatch(r"[0-9a-f]{64}",login.get("key","")):
                user="Guest-"+key[:20]
                allowed=True
            else:allowed=not guest and not user.startswith("Guest-") and a and secrets.compare_digest(a["hash"],key)
            if not allowed or not self.policy.may_join(user):
                await reply(error="Access denied"); return
            session = login.get("session", "")
            if not isinstance(session, str) or not re.fullmatch("[a-f0-9]{32}", session) or login.get("monsterVersion") != 12:
                session = None
            if session and session == self.removed.get(user):
                await reply(error="Removed by host")
                return
            resume = None
            if user in self.peers:
                same = session and session == self.sessions.get(user)
                if user not in self.parked:
                    # A socket can remain half-open when a headset changes networks.
                    if same:
                        self.peers[user].close()
                    await reply(error="Account already connected")
                    return
                if same:
                    resume = self.parked.pop(user)
                    resume["timer"].cancel()
                else:
                    self.leave(user)
            initial=self.lobbies[user] if resume else self.match(mode="hub")
            return_room=resume["return_room"] if resume else initial
            if not resume and sum(v==initial for v in self.lobbies.values())>=16:
                await reply(error="Room full"); return
            name=user
            self.sessions[name] = session
            wing_cache = {} if session else None
            self.monsters.pause(name)
            self.peers[name]=writer
            self.lobbies[name]=initial
            self.names[name]=("Fern"+key[:4] if guest else name); self.audio[name]=[]
            with sqlite3.connect(self.database) as db:
                saved=db.execute("SELECT nick FROM display_names WHERE account=?",(name,)).fetchone()
                self.names[name]=self.playtest.nick(name) or self.names[name]
            if not resume:
                self.slots[name]=next(i for i in range(16) if all(self.lobbies[k]!=initial or v!=i for k,v in self.slots.items()))
            last_keeper_jump=resume["jump"] if resume else 0
            guard=PoseGuard();arrival=None;seen_spec={};phase=None
            last_report=0
            tokens=8.
            last_command=time.monotonic()
            violations=0
            inventory=self.lockers.load(name)
            self.balances[name]=inventory["coins"]
            inventory["owned"]=self.lockers.load(name)["owned"]
            player_number=self.public_id(name)
            game_owner=guest and player_number==self.owner_number and owner_profile(name)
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
            recovery = {"winter": True,"labVersion":2}
            if resume:
                hunt = self.tick_room(initial)
                if hunt:
                    phase = hunt.phase(name)
                    recovery.update(hunt.state(name,time.monotonic()))
                recovery["resumed"] = True
                recovery["vital"] = self.monsters.snapshot(name,time.monotonic())
                recovery.update(self.console.take(name,initial))
                area = "field" if hunt and hunt.playing(name) else initial.split("/")[0]
                position = resume["guard"].position
                if phase == resume["phase"] and position and room_access(position, area, game_owner, allowed_titles):
                    guard, arrival = resume["guard"], resume["arrival"]
                    recovery["anchor"] = guard.position
                else:
                    self.poses.pop(name, None)
            await reply(paidStore=False,giftTools=False,**self.console.permissions(name),titles=allowed_titles,title=self.titles[name],monsterVersion=12,slot=self.slots[name],room=initial,id=player_number,owner=game_owner,nick=self.names[name],**inventory,**badge_state,**recovery)
            while True:
                req=await receive()
                if name not in self.sessions:
                    break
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
                    current_hunt = self.tick_room(self.lobbies[name])
                    if current_hunt and current_hunt.mode:
                        await reply(error="Wait until the round ends");continue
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
                    elif action=="mode" and current.startswith("SOLO-"):
                        code=return_room if return_room.startswith(selected+"/") else self.match(name,selected)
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
                    if code.startswith("hunt/") and (not session or login.get("build") not in (63,64)):
                        await reply(error="Update Apex to V63 to join monster rounds")
                        continue
                    taken={self.slots[k] for k in self.peers if k!=name and self.lobbies[k]==code}
                    if code!=self.lobbies[name] and self.console.state(code)["locked"] and not game_owner:
                        await reply(error="Lobby locked");continue
                    if len(taken)>=16:
                        await reply(error="Lobby full");continue
                    if code==self.lobbies[name]:
                        await reply(slot=self.slots[name],room=code,**self.console.permissions(name));continue
                    if code.startswith("sandbox/"):
                        return_room=self.lobbies[name]
                    guard=PoseGuard();arrival=None;seen_spec={};phase=None
                    self.throws.reset(name)
                    self.lab_flights.pop(name,None)
                    violations=0
                    if wing_cache is not None:
                        wing_cache.clear()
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
                if action == "bypass":
                    if (not hunt or hunt.map_index != 1 or not hunt.playing(name)
                            or req.get("mode") != room or req.get("roundNumber") != hunt.number
                            or (self.monsters.snapshot(name, now) or {}).get("down")
                            or not chase.near_release(self.poses.get(name), room)):
                        await reply(error="Touch a bypass switch in the Facility")
                        continue
                    chase.release_times.setdefault(room, now)
                    self.doors[room] = True
                    await reply(door=True)
                    continue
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
                    msg=self.lockers.buy(name,item,unlimited=True,price=price) if isinstance(item,str) else "Item unavailable"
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
                    if not self.lockers.equip(name,item,self.playtest.wardrobe(name,self.lockers,self.badge_store,game_owner)["owned"]):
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
                if action!="pose":
                    await reply(error="Unknown command")
                    continue
                p=req.get("p")
                if not isinstance(p,list) or len(p)!=33 or any(type(v) not in (int,float) or abs(v)>10000 or not math.isfinite(v) for v in p):break
                correction = None
                if hunt:
                    requested = req.get("selected")
                    self.preferred[name] = requested if type(requested) is int and 0 < requested < len(FORM_IDS) else 0
                    current = hunt.phase(name)
                    if current != phase:
                        guard = PoseGuard()
                        arrival = None
                        phase = current
                        violations = 0
                    # Wait for acknowledgment of the new spawn. Never sweep a hand
                    # between distant lobbies, even if an old pose crosses the deadline.
                    if current != (req.get("roundNumber"), req.get("playing"), req.get("assigned", 0)):
                        req["ready"] = False
                if req.get("ready") is True:
                    form=req.get("form",0)
                    form=form if type(form) is int and 0 < form < len(FORM_IDS) else 0
                    control=self.console.state(room)
                    if not room.startswith("sandbox/"):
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
                    if frozen:
                        # Keep the last tracked position, but always release
                        # grips. A frozen pose must never finish a squeeze.
                        p = self.poses.get(name, p)[:]
                        p[21] = p[22] = p[24] = p[25] = 0

                    if req.get("returning") is True and arrival and guard.position and math.dist(p[:3],arrival)<2 and math.dist(p[:3],guard.position)>2.5:guard=PoseGuard()
                    jump=req.get("keeperJump",0)
                    keeper_move=self.console.allowed(name) and type(jump) is int and jump>last_keeper_jump
                    area = "field" if hunt and hunt.playing(name) else room.split("/", 1)[0]
                    titles = self.wardrobes[name]["titles"]
                    if name in self.refresh:
                        titles = self.playtest.wardrobe(name, self.lockers, self.badge_store, game_owner)["titles"]
                    admitted = room_access(p, area, game_owner, titles)
                    pose_guard=PoseGuard() if keeper_move else guard
                    speed=max(self.console.flag(name,"speed"),self.console.flag(name,"jump"))
                    if admitted and pose_guard.accepts(p,time.monotonic(),pose_reach(form),speed):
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
                            blocked = req.get("blockedTargets")
                            if isinstance(blocked,list) and 0 < len(blocked) <= 16:
                                immune.update(k for k,area in self.lobbies.items()
                                              if k!=name and area==room and self.public_id(k) in blocked)
                            self.monsters.observe(name,room,p,form,time.monotonic(),enabled,immune,swings,
                                                  None if frozen else req.get("joints"))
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
                        snow = req.get("snow",0)
                        snow = snow & 3 if type(snow) is int and not frozen else 0
                        for side in (0,1):
                            if p[31+side]<.5 or p[22+side*3]<.25:
                                snow &= ~(1<<side)
                        self.snow[name]=snow
                        self.poses[name]=[round(x,4) for x in p]
                        self.pose_times[name]=round(guard.updated, 4)
                        if session and hunt and hunt.mode and name in hunt.hunters and not frozen and not keeper_move:
                            self.throws.input(name,form,p,room,guard.updated,req.get("toss"))
                        else:
                            self.throws.held.pop(name,None)
                        wire = req.get("wing")
                        self.wing[name] = wire if isinstance(wire,str) and len(wire)<=MAX_WING_LENGTH else ""
                        violations=0
                    elif (not admitted and guard.position and
                          not room_access(guard.position, area, game_owner, titles) and
                          guard.accepts(p, time.monotonic(), pose_reach(form), speed)):
                        # A role can be revoked inside. Follow the walk back out
                        # without publishing the pose or allowing interactions.
                        self.poses.pop(name, None)
                        self.monsters.pause(name)
                    else:
                        violations+=1
                        self.throws.held.pop(name,None)
                        self.monsters.pause(name)
                        if session and violations % 6 == 0:
                            # Reject the bad pose and restore the *last accepted*
                            # position. Keep all travel and room permission checks.
                            correction = guard.position or []
                        if violations >= (100 if session else 12):
                            reason = "repeated invalid movement"
                            await reply(error="Movement rejected by host")
                            break
                else:
                    self.throws.held.pop(name,None)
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
                self.throws.advance(room,hunt,time.monotonic())
                hunt=self.tick_room(room)
                state=hunt.state(name,time.monotonic()) if hunt else dict(mode="sandbox")
                if room.startswith("sandbox/"):
                    records=self.specimens.setdefault(room,{})
                    incoming=req.get("spec");rejected=[];retired=[]
                    now=time.monotonic()
                    if req.get("labTick"):
                        connected={self.public_id(member) for member in self.peers
                                   if self.lobbies.get(member)==room and member not in self.parked}
                        pose=self.poses.get(name)
                        if self.monsters.forms.get(name)==2 and pose and pose[32]>=.5:
                            flight=lab_gift(self.lab_flights.get(name),req.get("labFlight"),pose[14:17],now)
                            if flight:self.lab_flights[name]=flight
                        elif self.monsters.forms.get(name)!=2:self.lab_flights.pop(name,None)
                        claim=req.get("labClaim")
                        for record in records.values():
                            if record.get("writer") not in connected or record.get("id")==claim:
                                take_specimen(record,player_number,pose,connected,now)
                    if isinstance(incoming,list) and not self.console.state(room)["dummyfreeze"]:
                        for update in sorted((d for d in incoming[:16] if isinstance(d,dict)),key=lambda d:not d.get("gone")):
                            if update.get("writer")!=player_number:continue
                            ident=update.get("id")
                            if not isinstance(ident,str):continue
                            before=records.get(ident)
                            # Room members can reset a specimen. All other edits come from the
                            # headset currently simulating it, using the server's handoff revision.
                            if update.get("gone") is True and update.get("managed") is True:
                                if before and before.get("managed") and not before["gone"]:
                                    before.update(gone=True,v=before["v"]+1,writer=player_number)
                                retired.append(ident)
                                continue
                            if not specimen(records,update):
                                if ident not in records:rejected.append(ident)
                                elif before and before.get("managed"):seen_spec.pop(ident,None)
                    if rejected:state["rejected"]=rejected
                    if retired:state["retired"]=retired
                    if req.get("labTick"):
                        changed=[]
                        for ident,d in records.items():
                            revision=(d['v'],d['writer'])
                            if seen_spec.get(ident)!=revision:
                                if not d['gone'] or ident in seen_spec:changed.append({k:value for k,value in d.items() if not k.startswith('_')})
                                seen_spec[ident]=revision
                        state["spec"]=changed
                if time.monotonic()>=next_inventory or name in self.refresh:
                    state.update(self.console.permissions(name))
                    next_inventory=time.monotonic()+1;self.refresh.discard(name)
                    ward=self.playtest.wardrobe(name,self.lockers,self.badge_store,game_owner)
                    if self.wardrobes[name]!=ward:state.update(ward)
                    self.wardrobes[name]=ward
                    if self.outfits.get(name) and self.outfits[name] not in ward["owned"]:
                        self.outfits[name]=""
                        state["equipped"]=""
                    if self.titles.get(name) not in ward["titles"]:self.titles[name]=""
                    if self.badge_slots.get(name) not in ward["badges"]:self.badge_slots[name]=""
                    self.names[name]=self.playtest.nick(name) or ("Fern"+key[:4] if guest else name)
                    state.update(nick=self.names[name],title=self.titles[name],badge=self.badge_slots[name])
                state.update(self.console.take(name,room));state["vital"]=self.monsters.snapshot(name,time.monotonic());state["wallet"]=self.balances[name]+1
                now = time.monotonic()
                if correction is not None:
                    state.update(correct=True, anchor=correction)
                members = [k for k in self.peers if k != name and self.lobbies[k] == room]
                if wing_cache is not None:
                    for stale in wing_cache.keys()-set(members):
                        del wing_cache[stale]
                peers = [self.peer_view(k, hunt, now, wing_cache) for k in members]
                await reply(**state, door=self.doors.get(room, False), flight=self.throws.view(name),
                            damage=self.monsters.damage(name, now), peers=peers, audio=outgoing)
                await asyncio.sleep(.025)
        except (asyncio.TimeoutError, OSError, asyncio.IncompleteReadError) as exc:
            interrupted = True
            reason = type(exc).__name__
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            reason = "bad message (" + type(exc).__name__ + ")"
        finally:
            if name is not None:
                area = self.lobbies[name].split("/")[0]
                print(f"APEX {area} connection closed: {reason}", flush=True)
                if interrupted and self.sessions.get(name) and area != "sandbox":
                    self.throws.reset(name)
                    self.audio[name].clear()
                    self.monsters.suspend(name,time.monotonic()+RESUME_SECONDS)
                    pose = self.poses.get(name)
                    if pose:
                        pose[21:27] = [0]*6
                        pose[30] = 0
                    timer = asyncio.get_running_loop().call_later(RESUME_SECONDS,self.leave,name)
                    self.parked[name] = dict(timer=timer,guard=guard,arrival=arrival,phase=phase,
                                             return_room=return_room,jump=last_keeper_jump)
                else:
                    self.leave(name)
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
            if not owner_profile(row[0]):
                parser.error("That ID belongs to a different account than the verified owner profile")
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
        server=await asyncio.start_server(room.serve,args.host,args.port,ssl=ctx,limit=32768)
        async with server: await server.serve_forever()
    asyncio.run(run())
if __name__=="__main__": main()
