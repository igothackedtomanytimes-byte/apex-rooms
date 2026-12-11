"""Online SQLite snapshots and verified off-host copies. Restore into an empty directory."""
import argparse
import asyncio
import hashlib
import logging
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def verify(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Backup failed integrity check")
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "wallets" not in names:
            raise ValueError("Missing APEX wallet table")


def snapshot(source, destination):
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(destination)) as copy:
            db.backup(copy, pages=256)
    verify(destination)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def recover(client, bucket, key, directory):
    directory.mkdir(parents=True, exist_ok=True)
    result = directory / "fern.sqlite3"
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        copy = Path(temp) / "download"
        response = client.get_object(Bucket=bucket, Key=key)
        with closing(response["Body"]) as body, copy.open("xb") as out:
            while block := body.read(1048576):
                out.write(block)
        if response["Metadata"].get("sha256") != digest(copy):
            raise ValueError("Backup checksum mismatch")
        verify(copy)
        os.link(copy, result)
    return result


def archive(client, bucket, source):
    key = datetime.now(timezone.utc).strftime("apex/%Y/%m/%d/") + uuid.uuid4().hex + ".sqlite3"
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        copy = folder / "snapshot"
        snapshot(source,copy)
        with copy.open("rb") as body:
            client.put_object(Bucket=bucket,Key=key,Body=body,ServerSideEncryption="AES256",
                              Metadata={"sha256":digest(copy)})
        recover(client,bucket,key,folder/"restore-check")
    return key


async def daily(app):
    bucket = os.getenv("APEX_BACKUP_BUCKET")
    if not bucket:
        yield
        return
    import boto3
    source = app["backup_source"]
    async def run():
        while True:
            try:
                await asyncio.to_thread(lambda: archive(boto3.client("s3"),bucket,source))
            except Exception:
                logging.exception("APEX external backup failed")
                await asyncio.sleep(3600)
            else:
                await asyncio.sleep(86400)
    task = asyncio.create_task(run())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)


if __name__ == "__main__":
    import boto3
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action",required=True)
    sub.add_parser("backup").add_argument("database",type=Path)
    restore = sub.add_parser("restore")
    restore.add_argument("key")
    restore.add_argument("directory",type=Path)
    args = parser.parse_args()
    client = boto3.client("s3")
    bucket = os.environ["APEX_BACKUP_BUCKET"]
    print(archive(client,bucket,args.database) if args.action=="backup" else
          recover(client,bucket,args.key,args.directory))
