import sqlite3
from modes import FORMS, PAID

STARTER_ITEMS = ("tide", "ember")

class Locker:
    def __init__(self, path):
        self.path = path
        with sqlite3.connect(path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS wallets(player TEXT PRIMARY KEY, coins INTEGER NOT NULL DEFAULT 500);
                CREATE TABLE IF NOT EXISTS locker_items (
                    player TEXT NOT NULL, item TEXT NOT NULL, PRIMARY KEY(player,item));
                CREATE TABLE IF NOT EXISTS locker_outfits (
                    player TEXT PRIMARY KEY, equipped TEXT NOT NULL DEFAULT '');
            """)

    def load(self, player):
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR IGNORE INTO locker_outfits(player) VALUES (?)", (player,))
            db.executemany("INSERT OR IGNORE INTO locker_items VALUES (?,?)",
                           [(player, item) for item in STARTER_ITEMS])
            equipped = db.execute("SELECT equipped FROM locker_outfits WHERE player=?", (player,)).fetchone()[0]
            owned = [row[0] for row in db.execute("SELECT item FROM locker_items WHERE player=? ORDER BY item", (player,))]
            db.execute("INSERT OR IGNORE INTO wallets(player) VALUES (?)",(player,))
            coins=db.execute("SELECT coins FROM wallets WHERE player=?",(player,)).fetchone()[0]
            return {"owned": owned, "equipped": equipped, "coins":coins}

    def equip(self, player, item, effective_owned=None):
        if not isinstance(item, str) or len(item)>40:
            return False
        if effective_owned is not None:
            if item and item not in effective_owned:
                return False
            with sqlite3.connect(self.path) as db:
                return db.execute("UPDATE locker_outfits SET equipped=? WHERE player=?",(item,player)).rowcount==1
        with sqlite3.connect(self.path) as db:
            return db.execute("""UPDATE locker_outfits SET equipped=? WHERE player=?
                AND (?='' OR EXISTS(SELECT 1 FROM locker_items WHERE player=? AND item=?))""",
                (item, player, item, player, item)).rowcount == 1

    def buy(self, player, item, unlimited=False, price=500):
        price = FORMS.get(item, price)
        if item not in PAID or type(price) is not int or not 0<=price<=2147483647:
            return "Item unavailable"
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM locker_items WHERE player=? AND item=?",(player,item)).fetchone():
                return "Already owned"
            if not unlimited and not db.execute("UPDATE wallets SET coins=coins-? WHERE player=? AND coins>=?",(price,player,price)).rowcount:
                return f"Need {price} Apex Coins"
            db.execute("INSERT INTO locker_items VALUES (?,?)",(player,item))
            return "Purchased"
