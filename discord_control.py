"""Discord slash commands for the authoritative APEX WebSocket host."""
import asyncio
import contextlib
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, web
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from owner_console import BUNDLES, DISCORD_PLAYER_ACTIONS, DISCORD_ROOM_FLAGS, ROLE_ITEMS, ROLES
from playtest import CATALOGUE

LOG = logging.getLogger(__name__)
ID = re.compile(r"[0-9]{17,20}")
RELEASE = Path(__file__).with_name("RELEASE").read_text().strip()
ROOT = "apex"
DISCORD_API = "https://discord.com/api/v10"
ALIASES = {"og_monster": "Santa", "brute_monster": "Pipe monster", "listener_monster": "Long-necked Listener"}

def option(name, description, kind=3, required=True, **settings):
    return dict(name=name, description=description, type=kind, required=required, **settings)

def choices(keys):
    return [dict(name=key.replace("_"," "), value=key) for key in sorted(keys)]

PLAYER = option("player_id", "Permanent APEX player ID from the Y leaderboard")
ITEM = option("item", "Game item, monster, title or badge", autocomplete=True)
PAGE = option("page", "Page number", 4, False, min_value=1)
ROLE_OPS = {name: op for op, name in ROLES.items()}
BUNDLE_OPS = {op.removeprefix("give_"): op for op in BUNDLES}

def command_schema():
    defs = [
        ("status","Show the game server release and player count",[]),
        ("players","List connected players and their permanent IDs",[PAGE]),
        ("inspect","Look up a registered APEX player",[PLAYER]),
        ("inventory","Show a player's current items, badges and titles",[PLAYER,PAGE]),
        ("catalog","Browse awards available in this server release",[PAGE]),
        ("give","Grant an item, monster, title or badge",[PLAYER,ITEM,option("minutes","Optional grant duration in minutes",4,False,min_value=1,max_value=525600)]),
        ("remove","Revoke an award",[PLAYER,ITEM]),
        ("bundle","Grant a group of game items",[PLAYER,option("group","Award bundle",choices=choices(BUNDLE_OPS))]),
        ("grantmenu","Grant timed menu access",[PLAYER,option("menu","Menu",choices=choices({"owner","moderator"})),option("minutes","Minutes, zero for permanent",4,min_value=0,max_value=525600)]),
        ("revokemenu","Revoke menu access",[PLAYER,option("menu","Menu",choices=choices({"owner","moderator"}))]),
        ("role","Set an in-game moderation rank",[PLAYER,option("rank","Game rank",choices=choices(ROLE_OPS)),option("minutes","Optional duration",4,False,min_value=0,max_value=525600)]),
        ("coins","Add or subtract APEX coins from the stored wallet",[PLAYER,option("amount","Signed coin amount",4,min_value=-1000000,max_value=1000000)]),
        ("kick","Disconnect an online player",[PLAYER]),
        ("ban","Ban an APEX player, including offline players",[PLAYER,option("minutes","Duration in minutes, or 0 for permanent",4,min_value=0,max_value=525600)]),
        ("unban","Lift an APEX game ban",[PLAYER]),
        ("bans","List active bans",[PAGE]),
        ("logs","Show recent audited game-owner actions",[]),
        ("live","Apply a live player control",[PLAYER,option("action","Player action",choices=choices(DISCORD_PLAYER_ACTIONS)),option("enabled","For freeze or mute, false turns it off",5,False)]),
        ("announce","Send a notice to a connected player's room",[PLAYER,option("message","Notice shown in APEX",max_length=120)]),
        ("room","Set a room control using a connected player's ID",[PLAYER,option("setting","Room setting",choices=choices(DISCORD_ROOM_FLAGS)),option("value","Usually 0 or 1, keeper speed 1 to 3",4,min_value=0,max_value=3)]),
        ("restart","Run the game owner's room restart action",[PLAYER]),
    ]
    return dict(name=ROOT,type=1,description="APEX game owner controls",default_member_permissions="0",
                options=[dict(type=1,name=n,description=d,options=opts) for n,d,opts in defs])

def available():
    return sorted(CATALOGUE - ROLE_ITEMS - {"staff","admin","delegated_owner","co_owner"})

def label(item):
    return f"{ALIASES[item]} ({item})" if item in ALIASES else item

def paged(lines, page, title):
    if type(page)!=int or page<1:
        raise ValueError("Choose a positive page number")
    pages=max(1,(len(lines)+11)//12)
    if page>pages:
        raise ValueError(f"Last page is {pages}")
    return f"{title} • {page}/{pages}\n" + ("\n".join(lines[(page-1)*12:page*12]) or "None")

def reply(message):
    return web.json_response({"type":4,"data":{"flags":64,"content":message[:2000],"allowed_mentions":{"parse":[]}}})

class DiscordControl:
    def __init__(self, room, app_id, guild, owner, public_key):
        self.room=room
        self.app_id, self.guild, self.owner = app_id, guild, owner
        if not all(ID.fullmatch(x) for x in (app_id,guild,owner)) or not re.fullmatch(r"[0-9a-fA-F]{64}",public_key):
            raise ValueError("Check the Discord application, server, user IDs and public key")
        self.key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key))

    def dispatch(self, sub, args, interaction_id):
        h=self.room
        ident=args.get("player_id","")
        page=args.get("page",1)
        if sub=="status":
            return f"APEX {RELEASE} • {len(h.peers)-len(h.parked)} online • {len(available())} grantable awards"
        if sub=="players":
            rows=sorted(f"{h.public_id(p)}  {h.names[p]}  ({h.lobbies[p]})" for p in h.peers if p not in h.parked)
            return paged(rows,page,"Online players")
        if sub=="catalog":
            return paged([label(k) for k in available()],page,f"APEX {RELEASE} awards")
        if sub=="inventory":
            if not isinstance(ident,str) or not re.fullmatch(r"[0-9]{6,10}",ident):
                raise ValueError("Use the permanent APEX player ID")
            with sqlite3.connect(h.database) as db:
                row=db.execute("SELECT account FROM player_ids WHERE public_id=?",(ident,)).fetchone()
            if not row:raise ValueError("Unknown permanent ID on this host")
            account=row[0]
            inventory=h.playtest.wardrobe(account,h.lockers,h.badge_store,account==h.policy.owner and ident==h.owner_number)
            lines=[group+" / "+label(key) for group in ("owned","badges","titles") for key in inventory[group]]
            return paged(lines,page,f"Inventory for {ident}")
        op=sub
        item=""
        value=0
        if sub in ("give","remove"):
            op="grant" if sub=="give" else "remove"
            item=args["item"]
            minutes=args.get("minutes",0)
            if type(minutes)!=int or not 0<=minutes<=525600 or item not in available():
                raise ValueError("Choose an item from the current catalog and a valid duration")
            value=minutes*60
            if sub=="remove" and item=="starter_monster":
                raise ValueError("The starter monster is included for every player")
        elif sub=="role":op,value=ROLE_OPS[args["rank"]],args.get("minutes",0)*60
        elif sub in ("grantmenu","revokemenu"):item,value=args["menu"],args.get("minutes",0)*60
        elif sub=="bundle":op=BUNDLE_OPS[args["group"]]
        elif sub=="coins":value=args["amount"]
        elif sub=="ban":
            minutes=args["minutes"]
            if type(minutes)!=int or not 0<=minutes<=525600:raise ValueError("Enter 0 to 525600 minutes")
            value=minutes*60 if minutes else -1
        elif sub=="live":
            op=args["action"]
            if op not in DISCORD_PLAYER_ACTIONS:raise ValueError("Unknown player control")
            enabled=args.get("enabled",True)
            if type(enabled)!=bool or ("enabled" in args and op not in {"freeze","mute"}):raise ValueError("Enabled is for freeze or mute")
            value=int(enabled) if op in {"freeze","mute"} else 0
        elif sub=="room":
            op=args["setting"]
            if op not in DISCORD_ROOM_FLAGS:raise ValueError("Unknown room control")
            value=args["value"]
        elif sub=="announce":item=args["message"]
        elif sub not in {"inspect","bans","logs","kick","unban","restart"}:
            raise ValueError("Unknown APEX command")
        nonce=f"{int(interaction_id):032x}"
        result=h.console.discord(self.owner,nonce,op,ident,value,item)
        if sub=="logs":return "\n".join(result["history"]) or "No owner actions recorded"
        if sub=="bans":return paged(result["banned"],page,"Active game bans")
        return result["message"]

    async def handle(self, request):
        stamp=request.headers.get("X-Signature-Timestamp","")
        signature=request.headers.get("X-Signature-Ed25519","")
        if not re.fullmatch(r"[0-9]{1,12}",stamp) or abs(time.time()-int(stamp))>300 or not re.fullmatch(r"[0-9a-fA-F]{128}",signature):
            raise web.HTTPUnauthorized()
        raw=await request.read()
        try:
            self.key.verify(bytes.fromhex(signature),stamp.encode("ascii")+raw)
        except InvalidSignature:
            raise web.HTTPUnauthorized() from None
        try: event=json.loads(raw)
        except (ValueError,UnicodeError):raise web.HTTPBadRequest() from None
        if not isinstance(event,dict) or event.get("application_id")!=self.app_id:raise web.HTTPForbidden()
        kind=event.get("type")
        if kind==1:return web.json_response({"type":1})
        data=event.get("data",{})
        member=event.get("member") or {}
        if not isinstance(member,dict) or not isinstance(data,dict) or kind not in (2,4) or data.get("name")!=ROOT:raise web.HTTPBadRequest()
        if event.get("guild_id")!=self.guild or (member.get("user") or {}).get("id")!=self.owner:
            return web.json_response({"type":8,"data":{"choices":[]}}) if kind==4 else reply("Only the configured APEX Discord owner can use this command in the configured server.")
        iid=event.get("id","")
        if not isinstance(iid,str) or not ID.fullmatch(iid):raise web.HTTPBadRequest()
        try:
            (entry,)=data["options"]
            name=entry["name"];opts=entry.get("options",[])
            if kind==4:
                focused=next((p for p in opts if p.get("focused") and p["name"]=="item"),None)
                query=str(focused["value"]).casefold() if focused else ""
                items=[x for x in available() if query in label(x).casefold()] if focused and name in {"give","remove"} else []
                return web.json_response({"type":8,"data":{"choices":[dict(name=label(x),value=x) for x in items[:25]]}})
            msg=self.dispatch(name,{p["name"]:p["value"] for p in opts},iid)
        except (KeyError,TypeError,ValueError) as exc:
            return reply(str(exc) if isinstance(exc,ValueError) else "Invalid APEX command options")
        except sqlite3.OperationalError:
            LOG.exception("APEX Discord database unavailable")
            return reply("The game database is busy or unavailable. Check /apex logs before retrying.")
        return reply(msg)

    async def register(self, token):
        url=f"{DISCORD_API}/applications/{self.app_id}/guilds/{self.guild}/commands"
        delay=2
        async with ClientSession(timeout=ClientTimeout(total=15)) as session:
            while True:
                try:
                    # Discord upserts by name. Registering /apex leaves other commands alone.
                    async with session.post(url,json=command_schema(),headers={"Authorization":"Bot "+token}) as res:
                        if 200<=res.status<300:
                            LOG.info("APEX Discord command registered");return
                        if res.status==429:
                            retry=float((await res.json()).get("retry_after",delay))
                        elif res.status>=500:
                            retry=delay
                        else:
                            LOG.error("Discord rejected /apex registration (HTTP %d). Check the app installation and token, then restart.",res.status)
                            return
                except (ClientError,asyncio.TimeoutError,ValueError):
                    retry=delay
                await asyncio.sleep(max(1,retry))
                delay=min(120,delay*2)

def install(app, room):
    env=[os.environ.get("APEX_DISCORD_"+key,"").strip() for key in ("APP_ID","GUILD_ID","OWNER_ID","PUBLIC_KEY")]
    if not any(env):return
    try: control=DiscordControl(room,*env)
    except ValueError as exc:
        LOG.error("APEX Discord controls disabled: %s",exc);return
    app.router.add_post("/discord/interactions",control.handle)
    token=os.environ.get("APEX_DISCORD_BOT_TOKEN","").strip()
    if token:
        async def registration(_):
            task=asyncio.create_task(control.register(token))
            try:yield
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):await task
        app.cleanup_ctx.append(registration)
