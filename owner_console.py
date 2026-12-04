"""Commands issued by the authenticated Apex owner. Account changes and their audit rows commit together."""
import os
import json
import re
import sqlite3
import time
from playtest import CATALOGUE, REVIEWED_AWARDS
from modes import PAID, FREE

ROLE_ITEMS = {"owner", "owner_badge", "kick_hammer", "ban_hammer"}
PLAYER_FLAGS = {"freeze", "mute", "god", "hidden", "fly", "noclip"}
OWNER_FLAGS = {"god", "hidden", "fly", "noclip", "speed", "jump", "gravity", "form"}
ROOM_FLAGS = {"locked", "damage", "music", "keeper", "ai", "keeperfreeze", "keeperspeed", "event", "dummyfreeze", "dummyidle"}
RANGES = {"speed": (1,3), "jump": (1,3), "gravity": (-1,2), "form": (0,2), "keeperspeed": (1,3)}
LIVE = {"bring", "visit", "heal", "revive", "respawn", "kick", "freeze", "mute"} | OWNER_FLAGS
TRAVEL = {"forward", "lobby", "shop", "mainmap", "sandbox", "checkpoint", "recall", "tokeep", "callkeep", "spawnpoint"}
PRIVATE_TEST = re.compile(r"(?:hub|sandbox)/ROOM-TEST[A-Z0-9]{4,8}")
# Every test action is temporary and self-targeted. A code never authorizes
# wallet, inventory, moderation, or room-wide changes.
TEST_ACTIONS = OWNER_FLAGS | (TRAVEL - {"callkeep"}) | {"heal", "revive", "respawn", "dspawn"}

class Console:
    def __init__(self,host):
        self.h=host
        self.rooms={}
        self.private_tests=os.environ.get("APEX_PRIVATE_TESTS","1").strip().lower() in ("1","true","yes","on")
        self.event_owners={}
        self.flags={}
        self.inbox={}
        self.landings={}
        with sqlite3.connect(host.database) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS apex_action_log(
                sender TEXT NOT NULL, nonce TEXT NOT NULL, at INTEGER NOT NULL, room TEXT NOT NULL,
                op TEXT NOT NULL, target TEXT NOT NULL, detail TEXT NOT NULL, PRIMARY KEY(sender,nonce))""")

    def owner(self,account):
        return (account in self.h.peers and account==self.h.policy.owner
                and (os.environ.get("APEX_OWNER_PROFILE") or account)==account
                and self.h.public_id(account)==self.h.owner_number)

    def testing(self,room):
        return self.private_tests and PRIVATE_TEST.fullmatch(room) is not None

    def allowed(self,account):
        return self.owner(account) or (
            account in self.h.peers and self.testing(self.h.lobbies.get(account,"")))

    def permissions(self,account):
        return dict(consoleVersion=3, consoleAccess=self.allowed(account),
                    testRoom=self.testing(self.h.lobbies[account]))

    def default_damage(self,room):
        return int(room.startswith("sandbox/") or self.testing(room))

    def state(self,room):
        if room not in self.rooms:
            self.rooms[room]=dict(locked=0,damage=self.default_damage(room),music=1,keeper=1,ai=1,
                keeperfreeze=0,keeperspeed=1,event=0,dummyfreeze=0,dummyidle=1,round=0)
        return self.rooms[room]

    def flag(self,account,key):
        return self.flags.get(account,{}).get(key,1 if key in {"speed","jump","gravity"} else 0)

    def leave(self,account):
        for room,owner in list(self.event_owners.items()):
            if owner!=account:continue
            del self.event_owners[room]
            state=self.state(room);state["event"]=0;state["damage"]=self.default_damage(room)
            for who,place in self.h.lobbies.items():
                if place==room and who!=account:self.signal(who,"announce","Monster event ended")
        self.flags.pop(account,None);self.inbox.pop(account,None);self.landings.pop(account,None)

    def take(self,account,room):
        flags=self.flags.get(account,{})
        control=dict(self.state(room));control.update(speed=1,jump=1,gravity=2,form=0);control.update(flags)
        control["eventOn"]=control.pop("event")
        return dict(control=control, notices=self.inbox.pop(account,[]))

    def signal(self,who,op,item="",pos=None):
        queue=self.inbox.setdefault(who,[])
        queue.append(dict(op=op,item=item,pos=pos))
        del queue[:-32]

    def run(self,sender,room,req):
        h=self.h
        if room!=h.lobbies.get(sender) or not self.allowed(sender):
            raise ValueError("Owner access required")
        if req.get("mode") and req["mode"]!=room:
            raise ValueError("Room changed. Select the action again")
        op=req.get("op");ident=req.get("text") or h.public_id(sender)
        value=req.get("seconds",0);item=req.get("item") or "";nonce=req.get("nonce","")
        if not all(isinstance(v,str) for v in (op,ident,item,nonce)) or not re.fullmatch(r'[a-f0-9]{32}',nonce) or type(value)!=int or len(item)>120:
            raise ValueError("Invalid command")
        if not self.owner(sender) and (op not in TEST_ACTIONS or ident!=h.public_id(sender)):
            raise ValueError("Only the authenticated owner can do that")
        if op=="logs":
            with sqlite3.connect(h.database) as db:
                rows=db.execute("SELECT op,target,detail FROM apex_action_log ORDER BY rowid DESC LIMIT 6").fetchall()
            return dict(message="Recent owner actions",history=[" ".join(str(s) for s in row if s) for row in rows])
        if op=="bans":
            with sqlite3.connect(h.database) as db:
                rows=db.execute("SELECT p.public_id FROM fern_bans b JOIN player_ids p ON p.account=b.account WHERE b.expiry=-1 OR b.expiry>? ORDER BY p.public_id",(time.time(),)).fetchall()
            return dict(message="Active bans",banned=[row[0] for row in rows])
        members=[k for k,v in h.lobbies.items() if v==room]
        roomstate=self.state(room)
        flags=None;effect=None;refresh=False;balance=None
        with sqlite3.connect(h.database) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM apex_action_log WHERE sender=? AND nonce=?",(sender,nonce)).fetchone():
                return dict(message="Already applied")
            row=db.execute("SELECT account FROM player_ids WHERE public_id=?",(ident,)).fetchone()
            if not row:raise ValueError("Unknown permanent ID")
            target=row[0]
            if op in LIVE and target not in members:raise ValueError("Player is outside this room")
            if op in OWNER_FLAGS and target!=sender:raise ValueError("Self control only")
            if op in {"ban","kick","mute","freeze"} and target==sender:raise ValueError("Select another player")
            if op in PLAYER_FLAGS|OWNER_FLAGS|ROOM_FLAGS:
                low,high=RANGES.get(op,(0,1))
                if not low<=value<=high:raise ValueError("Value outside the allowed range")
                if op in {"dummyidle","dummyfreeze"} and not room.startswith("sandbox/"):raise ValueError("Enter Sandbox first")
                if op=="event" and room.startswith("sandbox/"):raise ValueError("Start the event in the main lobby")
                flags=roomstate if op in ROOM_FLAGS else self.flags.setdefault(target,{})
            elif op in {"grant","remove"}:
                if item in ROLE_ITEMS:raise ValueError("Reserved for the owner")
                if item not in CATALOGUE or not 0<=value<=31536000:raise ValueError("Unavailable award")
                table="owner_awards" if item in REVIEWED_AWARDS else "test_access"
                db.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?,?,?)",(target,item,int(op=="grant"),time.time()+value if value else 0));refresh=True
            elif op=="coins":
                if value==0 or abs(value)>1000000:raise ValueError("Choose a valid coin amount")
                db.execute("INSERT OR IGNORE INTO wallets(player) VALUES(?)",(target,))
                db.execute("UPDATE wallets SET coins=MAX(0,MIN(2147483600,coins+?)) WHERE player=?",(value,target))
                balance=db.execute("SELECT coins FROM wallets WHERE player=?",(target,)).fetchone()[0]
            elif op=="ban":
                if value!=-1 and not 60<=value<=31536000:raise ValueError("Invalid ban duration")
                db.execute("""INSERT INTO fern_bans VALUES(?,?) ON CONFLICT(account) DO UPDATE SET
                    expiry=CASE WHEN expiry=-1 OR excluded.expiry=-1 THEN -1 ELSE MAX(expiry,excluded.expiry) END""",
                    (target,-1 if value==-1 else int(time.time())+value))
                effect='disconnect'
            elif op=="unban":db.execute("DELETE FROM fern_bans WHERE account=?",(target,))
            elif op=="kick":effect='disconnect'
            elif op in {"heal","revive","respawn"}:effect='recover'
            elif op in {"bring","visit"}:
                other=sender if op=="bring" else target
                position=h.poses.get(other)
                if not position:raise ValueError("Player position unavailable")
                effect='relocate'
            elif op in TRAVEL:effect='travel'
            elif op in {"dspawn","dclear","dreset","physics"}:
                if not room.startswith("sandbox/"):raise ValueError("Enter Sandbox first")
                effect='dummy'
            elif op=="restart":effect='restart'
            elif op=="announce":
                if not item.strip() or any(ord(ch)<32 for ch in item):raise ValueError("Enter announcement text")
                effect='announce'
            elif op=="equipany":
                if target!=sender or item not in CATALOGUE:raise ValueError("Unknown item")
                if h.monsters.forms.get(sender):raise ValueError("Return to monkey form to equip")
                if item not in ROLE_ITEMS:
                    table="owner_awards" if item in REVIEWED_AWARDS else "test_access"
                    db.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?,1,0)",(sender,item))
                refresh=True;effect='equip'
            else:raise ValueError("Unknown owner action")
            db.execute("INSERT INTO apex_action_log VALUES(?,?,?,?,?,?,?)",(sender,nonce,int(time.time()),room,op,ident,item or str(value)))
        if flags is not None:
            flags[op]=value
            if op=="event":
                previous=self.event_owners.pop(room,None)
                if previous and previous!=sender:self.flags.setdefault(previous,{})["form"]=0
                if value:self.event_owners[room]=sender
                roomstate["damage"]=1 if value else self.default_damage(room)
                self.flags.setdefault(sender,{})["form"]=1 if value else 0
                for k in members:self.signal(k,"announce","Monster event started" if value else "Monster event ended")
            if op=="mute" and value:
                for queue in h.audio.values():queue[:]=[entry for entry in queue if entry["id"]!=ident]
        if refresh and target in h.peers:h.refresh.add(target)
        if balance is not None and target in h.peers:h.balances[target]=balance
        if effect=='disconnect' and target in h.peers:h.peers[target].close()
        if effect=='recover':
            h.monsters.wounds.pop(target,None);h.monsters.vitals.pop(target,None);self.signal(target,op)
        if effect=='relocate':
            recipient=target if op=="bring" else sender;anchor=position[:3]
            self.landings[recipient]=(anchor,time.monotonic()+4)
            self.signal(recipient,'locate',pos=anchor)
        if effect=='travel':self.signal(sender,op)
        if effect=='equip':self.signal(sender,'equipany',item)
        if effect=='announce':
            for k in members:self.signal(k,op,item)
        if effect=='dummy':
            if op!="dspawn":
                for record in h.specimens.get(room,{}).values():record.update(gone=True,v=record["v"]+1)
                for k in members:self.signal(k,'dclear')
            if op in ('dspawn','dreset'):self.signal(sender,'dspawn')
        if effect=='restart':
            roomstate['round']+=1;h.doors[room]=False
            for k in members:
                h.monsters.forget(k);self.signal(k,'restart')
        if op in ("grant","remove"):
            label=item.replace("_"," ").upper()
            if op=="grant":
                if target in h.peers and target!=sender:self.signal(target,"announce","Received "+label)
                return dict(message="Gave "+label+" to "+ident)
            return dict(message="Removed "+label+" from "+ident)
        if op=="coins":
            return dict(message=ident+" now has "+str(balance)+" coins")
        return dict(message="Applied "+op)
