"""Checkpoint updates must keep the original JSON and hash contract."""
import hashlib
import sqlite3
import unittest

from ops.cloud.historical_workload import engine


class StateWriteCost(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.execute('CREATE TABLE historical_workload_state(name TEXT PRIMARY KEY,checksum TEXT,value TEXT)')

    def test_wire_compatibility_and_new_objects_on_each_read(self):
        for name,value,wire in [('nested',{'z':['É',False],'a':3},'{"a":3,"z":["É",false]}'),
                                ('string','équipe','"équipe"'),('empty',None,'null')]:
            engine.persist(self.db,name,value)
            raw=value if isinstance(value,str) else wire
            expected=hashlib.sha256(raw.encode()).hexdigest()
            row=self.db.execute('SELECT value,checksum FROM historical_workload_state WHERE name=?',(name,)).fetchone()
            self.assertEqual(tuple(row),(wire,expected))
            self.assertEqual(engine.resume(self.db,name),value)
        engine.resume(self.db,'nested')['z'].clear()
        self.assertEqual(engine.resume(self.db,'nested')['z'],['É',False])
        self.assertEqual(engine.resume(self.db,'missing'),{})

    def test_unchanged_state_binds_no_payload_and_rollback_still_restores(self):
        records={'pages':['payload'*1024],'count':1}
        engine.persist(self.db,'http',records)
        self.db.commit()
        self.db.execute('BEGIN IMMEDIATE')
        trace=[]
        self.db.set_trace_callback(trace.append)
        engine.persist(self.db,'http',dict(count=1,pages=records['pages']))
        self.db.set_trace_callback(None)
        self.assertFalse(any('payload' in sql or sql.lstrip().upper().startswith(('INSERT','UPDATE')) for sql in trace))
        self.assertEqual(self.db.total_changes,1)
        records['count']=2
        engine.persist(self.db,'http',records)
        self.assertEqual(engine.resume(self.db,'http')['count'],2)
        self.assertEqual(self.db.total_changes,2)
        self.db.rollback()
        self.assertEqual(engine.resume(self.db,'http')['count'],1)

    def test_altered_body_fails_both_read_and_checkpoint_verification(self):
        engine.persist(self.db,'online',{'records':[1]})
        self.db.execute("UPDATE historical_workload_state SET value='{}'")
        for check in (engine.resume,engine._verified_state):
            with self.assertRaisesRegex(ValueError,'RESUME_DIGEST'):
                check(self.db,'online')
