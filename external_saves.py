"""Durable recovery points for the single-writer APEX room server."""
import asyncio
import hashlib
import logging
import os
import sqlite3
import tempfile
import threading
import uuid
import zlib
from contextlib import closing
from pathlib import Path

LOG = logging.getLogger(__name__)
REQUIRED = {"player_ids", "wallets", "locker_items", "fern_bans"}


def inspect_database(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid player database")
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED <= tables:
            raise ValueError("Missing player save tables")


def save_image(source):
    with tempfile.TemporaryDirectory() as folder:
        image = Path(folder) / "save.sqlite3"
        with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            with closing(sqlite3.connect(image)) as copy:
                db.backup(copy)
                copy.execute("PRAGMA journal_mode=DELETE")
        inspect_database(image)
        data = image.read_bytes()
    return hashlib.sha256(data).hexdigest(), zlib.compress(data, 3)


def install_image(digest, payload, path):
    data = zlib.decompress(payload)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Player save checksum mismatch")
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        candidate = Path(folder) / "verified.sqlite3"
        candidate.write_bytes(data)
        inspect_database(candidate)
        # Boot uses a new local directory. An operator's restore never overwrites a database.
        os.link(candidate, path)


class PostgresStore:
    def __init__(self, dsn):
        self.dsn = dsn

    def connect(self):
        import psycopg
        db = psycopg.connect(self.dsn, connect_timeout=12, sslmode="verify-full",
                             application_name="apex-saves",
                             sslrootcert=str(Path(__file__).with_name("prod-ca-2021.crt")))
        try:
            db.execute("SET LOCAL search_path TO apex_private, pg_catalog")
            db.execute("SET LOCAL statement_timeout TO '20s'")
        except Exception:
            db.close()
            raise
        return db

    def acquire(self, writer):
        with self.connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(21409384)")
            db.execute("""CREATE TABLE IF NOT EXISTS apex_save_head (
                slot smallint PRIMARY KEY CHECK (slot=1), writer text NOT NULL,
                revision bigint NOT NULL, checksum text, payload bytea, updated_at timestamptz)""")
            db.execute("""CREATE TABLE IF NOT EXISTS apex_save_daily (
                day date PRIMARY KEY, revision bigint NOT NULL, checksum text NOT NULL,
                payload bytea NOT NULL)""")
            row = db.execute("""INSERT INTO apex_save_head(slot,writer,revision) VALUES(1,%s,0)
                    ON CONFLICT(slot) DO UPDATE SET writer=EXCLUDED.writer
                    RETURNING revision,checksum,payload""", (writer,)).fetchone()
            if row[0] and (not row[1] or not row[2]):
                raise ValueError("Missing contents in existing player save")
            if row[0]:
                # Check recovery inside the takeover transaction. A bad save must
                # not displace a healthy writer on the preceding deployment.
                with tempfile.TemporaryDirectory() as temp:
                    install_image(row[1],row[2],Path(temp)/"validated.sqlite3")
            return row

    def commit(self, writer, revision, checksum, image):
        with self.connect() as db:
            row = db.execute("""UPDATE apex_save_head SET revision=revision+1,checksum=%s,
                    payload=%s,updated_at=now() WHERE slot=1 AND writer=%s AND revision=%s
                    RETURNING revision""", (checksum,image,writer,revision)).fetchone()
            if not row:
                old = db.execute("SELECT writer,revision,checksum FROM apex_save_head WHERE slot=1").fetchone()
                # A connection may fail just after PostgreSQL has committed.
                if old == (writer,revision+1,checksum):
                    return old[1]
                raise RuntimeError("Another server owns the current player save")
            self.daily(db)
            return row[0]

    @staticmethod
    def daily(db):
        db.execute("""INSERT INTO apex_save_daily(day,revision,checksum,payload)
            SELECT (now() AT TIME ZONE 'UTC')::date,revision,checksum,payload
            FROM apex_save_head WHERE slot=1 AND revision>0 ON CONFLICT(day) DO NOTHING""")
        db.execute("DELETE FROM apex_save_daily WHERE day < (now() AT TIME ZONE 'UTC')::date-31")

    def daily_backup(self):
        with self.connect() as db:
            self.daily(db)

    def restore_day(self, day, target):
        with self.connect() as db:
            row = db.execute("SELECT checksum,payload FROM apex_save_daily WHERE day=%s",(day,)).fetchone()
        if not row:
            raise ValueError("No backup for that UTC date")
        install_image(row[0],row[1],target)


class PlayerSaves:
    def __init__(self, store, path):
        self.store, self.path = store, path
        self.writer = uuid.uuid4().hex
        self.revision, checksum, data = store.acquire(self.writer)
        if self.revision:
            install_image(checksum, data, path)
        self.monitor = sqlite3.connect(path, check_same_thread=False)
        self.saved_version = -1
        self.lock = asyncio.Lock()
        self.read_lock = threading.Lock()
        self.local_checksum = checksum

    def version(self):
        with self.read_lock:
            return self.monitor.execute("PRAGMA data_version").fetchone()[0]

    def checkpoint(self, version):
        checksum, image = save_image(self.path)
        if checksum != self.local_checksum:
            self.revision = self.store.commit(self.writer,self.revision,checksum,image)
            self.local_checksum = checksum
        self.saved_version = version

    async def flush(self):
        if self.version() == self.saved_version:
            return
        async with self.lock:
            version = self.version()
            if version != self.saved_version:
                # Cancellation must not unlock while the background checkpoint is still writing.
                pending = asyncio.create_task(asyncio.to_thread(self.checkpoint,version))
                try:
                    await asyncio.shield(pending)
                except asyncio.CancelledError:
                    await pending
                    raise
                except Exception as exc:
                    LOG.error("Player checkpoint unavailable (%s)",type(exc).__name__)
                    raise OSError("Durable player saving is unavailable") from None

    async def lifecycle(self, app):
        await self.flush()
        async def backups():
            while True:
                try:
                    await asyncio.to_thread(self.store.daily_backup)
                except Exception as exc:
                    LOG.error("Daily player backup unavailable (%s)",type(exc).__name__)
                await asyncio.sleep(3600)
        task=asyncio.create_task(backups())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            try:
                await self.flush()
            finally:
                self.monitor.close()


if __name__=="__main__":
    import argparse
    from datetime import date
    parser=argparse.ArgumentParser(description="Restore one daily backup into a separate file")
    parser.add_argument("day",type=date.fromisoformat)
    parser.add_argument("new_file",type=Path)
    args=parser.parse_args()
    PostgresStore(os.environ["APEX_SAVE_DATABASE_URL"]).restore_day(args.day,args.new_file)
