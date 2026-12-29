import sqlite3
import unittest
from contextlib import closing
from ops.cloud.historical_workload_export import SCHEMA, insert


class PublicFields(unittest.TestCase):
    def test_no_opaque_evidence(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(SCHEMA)
            for value in (b'bytes', '<html>', 'https://example.org/', '/Users/me/file',
                          '{"raw":1}', 'x'*256, 'f'*64):
                with self.assertRaisesRegex(ValueError,'UNEXPECTED_FIELD'):
                    insert(db,'players',1,value)
            self.assertEqual(db.execute('select count(*) from players').fetchone()[0],0)

    def test_supplementary_not_counted_and_zero_distinct_from_missing(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(SCHEMA)
            insert(db,'clubs',1,'Club')
            insert(db,'units','unit',1,'2024/25-H1',0)
            insert(db,'players',2,'Test')
            insert(db,'roster','unit',2)
            for mid,scope,n in [('A','included',None),('B','included',0),('C','supplementary',60),
                                ('D','unattributed',30)]:
                insert(db,'fixtures','N',mid,'2024-09-09',None,'Home','Away',None,None,None,None,None,None,None,None)
                insert(db,'appearances','unit',2,'N',mid,scope,'SUBSTITUTE_USED',n)
            self.assertEqual(db.execute('SELECT count(*),count(minutes) FROM workload').fetchone(),(2,1))
            self.assertEqual(db.execute('SELECT known_minutes,unknown_rows FROM totals').fetchone(),(0,1))
