import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from backup_store import archive, recover


class MemoryBucket:
    def put_object(self, **request):
        self.data=request['Body'].read()
        self.metadata=request['Metadata']
    def get_object(self, **request):
        return dict(Body=io.BytesIO(self.data),Metadata=self.metadata)


class RestoreTest(unittest.TestCase):
    def test_restore_and_reject_overwrite_or_corruption(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            source=root/'fern.sqlite3'
            db=sqlite3.connect(source)
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE wallets(id TEXT, coins INTEGER)')
            db.execute("INSERT INTO wallets VALUES('example',500)")
            db.commit()
            store=MemoryBucket()
            key=archive(store,'test',source)
            db.close()
            restored=recover(store,'test',key,root/'recovery')
            copy=sqlite3.connect(restored)
            self.assertEqual(copy.execute('SELECT * FROM wallets').fetchall(),[('example',500)])
            copy.close()
            with self.assertRaises(FileExistsError):
                recover(store,'test',key,root)
            store.data+=b'corruption'
            with self.assertRaises(ValueError):
                recover(store,'test',key,root/'bad')
