"""Playtest inventory overrides and room-scoped practice specimens."""
import math
import re
import time
import sqlite3
from modes import FREE, PAID, FORMS
from player_badge_grants import PLAYER_TITLES
from badges import CATALOG, OWNER_BADGE

TITLES = {"content_creator", "beta_tester", "moderator", "staff", "admin", "owner", "og", "verified_creator"}
REVIEWED_AWARDS = {"bronze", "silver", "gold", "verified", "content_creator", "verified_creator", "beta_tester", "moderator", "staff", "admin", "og"}
TOOLS = {"kick_hammer", "ban_hammer"}
CATALOGUE = FREE | PAID | set(CATALOG) | TITLES | TOOLS | {OWNER_BADGE, "tide", "ember"}
BLOCKED = ("fuck", "shit", "bitch", "cunt", "nigger", "nigga", "faggot", "killyourself", "whore", "porn", "nazi")
def clean(value, code=False):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Z0-9]{1,12}" if code else r"[A-Za-z0-9 ]{1,16}",value) or not value.strip():
        return False
    folded=value.lower().translate(str.maketrans("0134578","oieastb")).replace(" ","")
    return all(word not in folded and re.sub(r"(.)\1+",r"\1",word) not in re.sub(r"(.)\1+",r"\1",folded) for word in BLOCKED)

class Playtest:
    def __init__(self,path):
        self.path=path
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS test_access(account TEXT,item TEXT,enabled INTEGER,expires REAL,PRIMARY KEY(account,item))")
            db.execute("CREATE TABLE IF NOT EXISTS owner_awards(account TEXT,item TEXT,enabled INTEGER,expires REAL,PRIMARY KEY(account,item))")
            db.execute("CREATE TABLE IF NOT EXISTS test_names(account TEXT PRIMARY KEY,nick TEXT,expires REAL)")
    def override(self,account,item,enabled,seconds):
        with sqlite3.connect(self.path) as db:
            table = "owner_awards" if item in REVIEWED_AWARDS else "test_access"
            db.execute(f"INSERT OR REPLACE INTO {table} VALUES (?,?,?,?)",(account,item,enabled,time.time()+seconds if seconds else 0))
    def wardrobe(self,account,locker,badges,owner):
        now=time.time()
        inventory=locker.load(account)
        owned=set(inventory['owned'])|TOOLS
        pins=set(badges.state(account,owner)['badges']);titles={'og'} if 'og_top_hat' in owned else set()
        owned.difference_update(REVIEWED_AWARDS)
        with sqlite3.connect(self.path) as db:
            number=db.execute("SELECT public_id FROM player_ids WHERE account=?",(account,)).fetchone()
            if number:titles.update(set(PLAYER_TITLES.get(number[0],())) & (TITLES-{"owner"}))
            query="SELECT item,enabled FROM {} WHERE account=? AND (expires=0 OR expires>?)"
            overrides=[row for row in db.execute(query.format("test_access"),(account,now)) if row[0] not in REVIEWED_AWARDS]
            overrides.extend(db.execute(query.format("owner_awards"),(account,now)))
            # Apply badge overrides before deriving the matching verified title.
            overrides.sort(key=lambda row: row[0] in TITLES)
            if "verified" in pins:titles.add("verified_creator")
            for item,enabled in overrides:
                if item=="verified":
                    if enabled:titles.add("verified_creator")
                    else:titles.discard("verified_creator")
                for group,applicable in ((owned,item not in TITLES),(pins,item in CATALOG or item==OWNER_BADGE),(titles,item in TITLES)):
                    if applicable:
                        if enabled:group.add(item)
                        else:group.discard(item)
        if owner:
            owned.update(FORMS);owned.update(TOOLS);pins.add(OWNER_BADGE);titles.update(("owner","staff","admin"))
        else:
            owned.difference_update(TOOLS|{OWNER_BADGE,"owner"});pins.discard(OWNER_BADGE);titles.discard("owner")
            if "staff" in titles or "admin" in titles:owned.add("kick_hammer")
            if "admin" in titles:owned.add("ban_hammer")
        owned.add("starter_monster")
        return dict(owned=sorted(owned),badges=sorted(pins),titles=sorted(titles))
    def nick(self,account):
        with sqlite3.connect(self.path) as db:
            row=db.execute("SELECT nick FROM test_names WHERE account=? AND (expires=0 OR expires>?)",(account,time.time())).fetchone()
            if not row:row=db.execute("SELECT nick FROM display_names WHERE account=?",(account,)).fetchone()
        return row[0] if row and clean(row[0]) else None

def specimen(records,update):
    if not isinstance(update,dict):return False
    key=update.get('id');v=update.get('v');who=update.get('writer');data=update.get('p')
    if not isinstance(key,str) or not re.fullmatch('[a-f0-9]{32}',key) or not isinstance(who,str) or len(who)>64 or type(v)!=int or not 0<v<2147483647:return False
    if not isinstance(data,list) or len(data)!=14 or any(type(x) not in (float,int) or not math.isfinite(x) or abs(x)>10000 for x in data):return False
    limbs=update.get('limbs') or []
    if not isinstance(limbs,list) or len(limbs)>280 or len(limbs)%7 or any(type(x) not in (int,float) or not math.isfinite(x) or abs(x)>10000 for x in limbs):return False
    vital=update.get("vital")
    if vital is not None:
        if not isinstance(vital,dict):return False
        vals=vital.get("values")
        if not isinstance(vals,list) or len(vals)!=4 or any(type(n)!=int or not 0<=n<=100 for n in vals):return False
        for k,maximum in (("seq",2147483647),("region",3),("blood",100),("force",1),("stretch",1)):
            n=vital.get(k)
            if type(n) not in (int,float) or not math.isfinite(n) or not 0<=n<=maximum:return False
        stability = vital.get("stability", 100)
        if type(stability) is not int or not 0 <= stability <= 100:
            return False
        contact = vital.get("contact") if vital.get("localized") is True else None
        if contact is not None and (not isinstance(contact, dict) or any(
                type(contact.get(k)) not in (float, int) or not -10000 <= contact[k] <= 10000 for k in "xyz")):
            return False
        vital=dict(values=vals,seq=int(vital["seq"]),region=int(vital["region"]),blood=int(vital["blood"]),stability=stability,force=vital["force"],stretch=vital["stretch"],down=vital.get("down") is True,dead=vital.get("dead") is True)
        if contact is not None:
            vital.update(localized=True, contact={k: contact[k] for k in "xyz"})
    old=records.get(key)
    if old and (old.get('gone') or (old['v'],old['writer']) >= (v,who)):return False
    heat = update.get('heat', 0)
    if type(heat) is not int or not 0 <= heat <= 100:
        return False
    if old and (heat < old.get('heat', 0) or old.get('crushed') and not update.get('crushed')):
        return False
    if not old and len(records)>=256:
        retired=next((k for k,d in records.items() if d['gone']),None)
        if retired:records.pop(retired)
    if not old and sum(not d['gone'] for d in records.values())>=8:return False
    records[key]=dict(id=key,v=v,vital=vital,writer=who,p=data,limbs=limbs,dead=update.get('dead') is True,opened=update.get('opened') is True,gone=update.get('gone') is True,cut=str(update.get('cut',''))[:512])
    records[key].update(heat=heat, crushed=update.get('crushed') is True)
    return True
