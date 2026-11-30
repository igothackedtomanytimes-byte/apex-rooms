"""Server-side policy for a Python multiplayer host with authenticated sessions."""
import sqlite3
import time
from contextlib import closing

DURATIONS = {0, 3600, 86400, 604800, 2592000, 31536000, -1}


class OwnerModeration:
    def __init__(self, database_path, owner_account_id):
        if not owner_account_id:
            raise ValueError("Configure the authenticated owner's permanent account ID")
        self.owner = owner_account_id
        self.path = database_path
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS fern_bans (account TEXT PRIMARY KEY, expiry INTEGER NOT NULL)")

    def may_join(self, verified_account_id):
        if not verified_account_id:
            return False
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT expiry FROM fern_bans WHERE account=?", (verified_account_id,)).fetchone()
        return row is None or (row[0] != -1 and row[0] <= time.time())

    def moderate(self, verified_sender, target, seconds, disconnect_account):
        # Derive sender from the authenticated connection. Resolve target from the host roster.
        if verified_sender != self.owner:
            raise PermissionError("Owner required")
        if not target or target == self.owner or type(seconds) is not int or not (seconds in (0,-1) or 60<=seconds<=31536000):
            raise ValueError("Invalid target or duration")
        if seconds:
            expiry = -1 if seconds < 0 else int(time.time()) + seconds
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("""INSERT INTO fern_bans VALUES (?,?) ON CONFLICT(account) DO UPDATE SET
                    expiry=CASE WHEN expiry=-1 OR excluded.expiry=-1 THEN -1 ELSE MAX(expiry,excluded.expiry) END""",
                           (target, expiry))
        disconnect_account(target)
