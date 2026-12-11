import secrets
import sqlite3
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
from external_saves import PlayerSaves, install_image
from render_room import application
from room import Room


class ExternalStore:
    def __init__(self):
        self.revision=0
        self.checksum=self.image=self.writer=None
        self.unavailable=False

    def acquire(self, writer):
        self.writer=writer
        return self.revision,self.checksum,self.image

    def commit(self,writer,revision,checksum,image):
        if self.unavailable or writer!=self.writer or revision!=self.revision:
            raise OSError("write rejected")
        self.checksum=checksum
        self.image=bytes(image)
        self.revision+=1
        return self.revision

    def daily_backup(self):
        pass


class ExternalSaveIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_two_separate_instances_restore_identity_and_game_database(self):
        storage=ExternalStore()
        key=secrets.token_hex(32)
        login=dict(publicMatch=True,id="guest",key=key,session=secrets.token_hex(16),monsterVersion=12,build=63)
        with tempfile.TemporaryDirectory() as temp:
            for run in range(2):
                path=Path(temp)/str(run)
                async with TestClient(TestServer(application(path,"localhost",storage))) as client:
                    ws=await client.ws_connect("/room")
                    await ws.send_json(login)
                    reply=await ws.receive_json()
                    self.assertNotIn("error",reply)
                    self.assertTrue(storage.revision)
                    health=await (await client.get("/healthz")).json()
                    self.assertEqual(health,dict(release="V67",storage="external",checkpointed=True))
                    if not run:
                        permanent=reply["id"]
                        self.assertTrue(permanent.isdigit())
                        dbpath=next(path.glob("live-*/fern.sqlite3"))
                        with sqlite3.connect(dbpath) as db:
                            account=db.execute("SELECT account FROM player_ids WHERE public_id=?",(permanent,)).fetchone()[0]
                            db.execute("UPDATE wallets SET coins=9876 WHERE player=?",(account,))
                            db.execute("INSERT OR IGNORE INTO locker_items(player,item) VALUES(?,?)",(account,"brute_monster"))
                            db.execute("INSERT INTO fern_bans(account,expiry) VALUES('integration-other',9876543210)")
                            db.execute("INSERT OR REPLACE INTO owner_awards VALUES(?,?,?,?)",(account,"co_owner",1,0))
                        await ws.send_json(dict(type="pose",ready=False,p=[0]*33))
                        await ws.receive_json()
                    else:
                        self.assertEqual(reply["id"],permanent)
                        self.assertEqual(reply["coins"],9876)
                        self.assertIn("brute_monster",reply["owned"])
                        self.assertIn("co_owner",reply["titles"])
                        dbpath=next(path.glob("live-*/fern.sqlite3"))
                        with sqlite3.connect(dbpath) as db:
                            self.assertEqual(db.execute("SELECT expiry FROM fern_bans WHERE account='integration-other'").fetchone()[0],9876543210)
                    await ws.close()
                self.assertFalse(list(path.glob("live-*")))

    async def test_unavailable_storage_and_superseded_writer_cannot_confirm_save(self):
        storage=ExternalStore()
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)
            original=PlayerSaves(storage,base/"first")
            self.addCleanup(original.monitor.close)
            Room({},str(original.path),public=True)
            await original.flush()
            with sqlite3.connect(original.path) as db:
                db.execute("INSERT INTO wallets VALUES('player',42)")
            earlier=storage.revision
            storage.unavailable=True
            with self.assertRaises(OSError):await original.flush()
            self.assertEqual(storage.revision,earlier)
            storage.unavailable=False
            await original.flush()
            new=PlayerSaves(storage,base/"next")
            self.addCleanup(new.monitor.close)
            with sqlite3.connect(original.path) as db:
                db.execute("UPDATE wallets SET coins=1")
            with self.assertRaises(OSError):await original.flush()
            with sqlite3.connect(new.path) as db:
                self.assertEqual(db.execute("SELECT coins FROM wallets WHERE player='player'").fetchone()[0],42)
            with self.assertRaises(ValueError):
                install_image("0"*64,storage.image,base/"corrupt")
            self.assertFalse((base/"corrupt").exists())
