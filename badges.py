"""Award host-reviewed creator milestones and the moderator badge."""
import argparse
import sqlite3
from player_badge_grants import PLAYER_BADGES

CATALOG=("bronze","silver","gold","verified","bod","og_badge","sprout_pin")
OWNER_BADGE="owner_badge"

class Badges:
    def __init__(self,path):
        self.path=path
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS badge_grants(player TEXT, badge TEXT, PRIMARY KEY(player,badge))")
            db.execute("CREATE TABLE IF NOT EXISTS badge_slots(player TEXT PRIMARY KEY, badge TEXT NOT NULL)")
    def grant(self,player,badges):
        with sqlite3.connect(self.path) as db:
            db.executemany("INSERT OR IGNORE INTO badge_grants VALUES (?,?)",((player,b) for b in badges))
    def review(self,player,views=None,moderator=None):
        if views is not None and views<0:raise ValueError("Views must be nonnegative")
        changes={}
        if views is not None:
            changes.update({badge:views>=threshold for badge,threshold in zip(CATALOG, (100000,250000,500000,1000000))})
        if moderator is not None:changes["bod"]=moderator
        with sqlite3.connect(self.path) as db:
            for badge,eligible in changes.items():
                if eligible:db.execute("INSERT OR IGNORE INTO badge_grants VALUES (?,?)",(player,badge))
                else:
                    db.execute("DELETE FROM badge_grants WHERE player=? AND badge=?",(player,badge))

    def state(self,player,owner=False):
        with sqlite3.connect(self.path) as db:
            row=db.execute("SELECT badge FROM badge_slots WHERE player=?",(player,)).fetchone()
            owned={"og_badge",OWNER_BADGE} | {r[0] for r in db.execute("SELECT badge FROM badge_grants WHERE player=?",(player,))}
            owned.update(r[0] for r in db.execute("SELECT item FROM locker_items WHERE player=?",(player,)) if r[0] in ("og_badge","sprout_pin"))
            ident=db.execute("SELECT public_id FROM player_ids WHERE account=?",(player,)).fetchone()
            for badge,enabled in PLAYER_BADGES.get(ident[0] if ident else "",{}).items():
                if badge in CATALOG:
                    if enabled is True:owned.add(badge)
                    elif enabled is False:owned.discard(badge)
            if not ident or PLAYER_BADGES.get(ident[0],{}).get("bod") is not False:owned.add("bod")
            if not owner:owned.discard(OWNER_BADGE)
            owned=sorted(owned)
            return dict(badge=row[0] if row and row[0] in owned else "",badges=owned)
    def wear(self,player,item,owner=False):
        if item and item not in self.state(player,owner)["badges"]:return False
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO badge_slots(player,badge) VALUES (?,?)",(player,item))
            return True


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("account",nargs="?",help="Existing account key (legacy usage)")
    p.add_argument("--id",dest="public_id",help="Permanent player number shown in the locker")
    p.add_argument("--grant",choices=CATALOG,help="Record a badge award")
    p.add_argument("--views",type=int,help="Host-reviewed view total")
    role=p.add_mutually_exclusive_group()
    role.add_argument("--moderator",dest="moderator",action="store_true")
    role.add_argument("--no-moderator",dest="moderator",action="store_false")
    p.set_defaults(moderator=None)
    p.add_argument("--database",default="fern.sqlite3");a=p.parse_args()
    if bool(a.account)==bool(a.public_id):p.error("Specify either --id PLAYER_NUMBER or an account key")
    with sqlite3.connect(a.database) as db:
        if a.public_id:
            if not (a.public_id.isascii() and a.public_id.isdigit() and 6<=len(a.public_id)<=10):
                p.error("Enter the player number shown in the locker")
            record=db.execute("SELECT account FROM player_ids WHERE public_id=?",(a.public_id,)).fetchone()
            if record is None:p.error("Unknown player number in this host database")
            account=record[0]
        else:
            account=a.account
            if not db.execute("SELECT 1 FROM locker_outfits WHERE player=?",(account,)).fetchone():p.error("Unknown account key")
    store=Badges(a.database)
    store.review(account,a.views,a.moderator)
    if a.grant:store.grant(account,[a.grant])
    with sqlite3.connect(a.database) as db:
        awarded=db.execute("SELECT badge FROM badge_grants WHERE player=? ORDER BY badge",(account,))
        print("Recorded awards:",", ".join(row[0] for row in awarded) or "none")
