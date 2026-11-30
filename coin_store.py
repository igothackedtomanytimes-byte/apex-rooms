"""Meta-backed consumable fulfillment for a single Apex room host."""
import asyncio
import json
import os
import sqlite3
from urllib.parse import urlencode
from urllib.request import Request, urlopen

PACKS = {"apex_coins_500":500, "apex_coins_5000":5000,
         "apex_coins_25000":25000, "apex_coins_50000":50000}

class CoinStore:
    def __init__(self,path):
        self.path=path
        self.app=os.environ.get("META_APP_ID","")
        self.secret=os.environ.get("META_APP_SECRET","")
        self.enabled=bool(self.app.isdecimal() and self.secret and os.environ.get("APEX_PAID_STORE")=="1")
        self.lock=asyncio.Lock()
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS meta_link(uid TEXT PRIMARY KEY,account TEXT NOT NULL UNIQUE)")
            db.execute("CREATE TABLE IF NOT EXISTS coin_receipts(receipt TEXT PRIMARY KEY, uid TEXT NOT NULL, sku TEXT NOT NULL, coins INTEGER NOT NULL)")
    def graph(self,path,data,read=False):
        data=dict(data,access_token=f"OC|{self.app}|{self.secret}")
        body=urlencode(data);url="https://graph.oculus.com/"+path
        req=Request(url+"?"+body if read else url,data=None if read else body.encode())
        with urlopen(req,timeout=5) as response:return json.load(response)
    def fulfill(self,account,uid,proof):
        if not self.enabled or not isinstance(uid,str) or not uid.isdecimal() or len(uid)>25 or not isinstance(proof,str) or not 1<=len(proof)<=2048:raise ValueError("Store unavailable")
        if self.graph("user_nonce_validate",dict(user_id=uid,nonce=proof)).get("is_valid") is not True:raise ValueError("Quest account verification failed")
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR IGNORE INTO meta_link VALUES (?,?)",(uid,account))
            if not db.execute("SELECT 1 FROM meta_link WHERE uid=? AND account=?",(uid,account)).fetchone():raise ValueError("This headset account is linked to another Apex player")
        cursor=None;pages=set();purchases=[]
        while True:
            args=dict(user_id=uid,fields="id,expiration_time,item{sku}")
            if cursor:args["after"]=cursor
            result=self.graph(self.app+"/viewer_purchases",args,True);purchases.extend(result["data"])
            paging=result.get("paging",{})
            if not paging.get("next"):break
            cursor=paging["cursors"]["after"]
            if cursor in pages:raise ValueError("Store pagination unavailable")
            pages.add(cursor)
        for row in purchases:
            sku=row.get("item",{}).get("sku");rid=row.get("id")
            if sku not in PACKS or not isinstance(rid,str) or not rid or row.get("expiration_time",0):continue
            with sqlite3.connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                added=db.execute("INSERT OR IGNORE INTO coin_receipts VALUES (?,?,?,?)",(rid,uid,sku,PACKS[sku])).rowcount
                if added:
                    changed=db.execute("UPDATE wallets SET coins=coins+? WHERE player=? AND coins<=?",(PACKS[sku],account,2147483600-PACKS[sku])).rowcount
                    if not changed:raise ValueError("Wallet cannot accept this pack yet")
            # Durable credit precedes consumption. Retrying the same purchase cannot credit it twice.
            if not self.graph(self.app+"/consume_entitlement",dict(user_id=uid,sku=sku)).get("success"):raise ValueError("Wallet credited. Retry store sync")
        with sqlite3.connect(self.path) as db:return db.execute("SELECT coins FROM wallets WHERE player=?",(account,)).fetchone()[0]
    async def sync(self,*args):
        async with self.lock:return await asyncio.to_thread(self.fulfill,*args)
