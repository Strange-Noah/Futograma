import sqlite3
import unittest
from types import SimpleNamespace
from squad_pipeline.club_side import classify, check
from squad_pipeline.canonical_revalidation import replayable
from ops.cloud.club_identity_review import distinct


class SideReview(unittest.TestCase):
    def test_side(self):
        a = [(1,'STARTER',90),(2,'UNUSED_SUBSTITUTE',0)]
        for rows,registered,want in [([],False,'NEW_MATCH'),([],True,'MISSING_SIDE'),
                (a[:1],True,'PARTIAL'),(a,True,'COMPLETE'),([(1,'STARTER',85)],True,'CONFLICT')]:
            self.assertEqual(classify(rows,a,registered=registered),want)
        self.assertEqual(classify([],[(1,'UNKNOWN',None)],registered=True),'INSUFFICIENT')

    def test_atomic_partial_recheck(self):
        db=sqlite3.connect(':memory:')
        db.execute('CREATE TABLE player_match_minutes(match_id,club_id,player_id,participation_status,minutes)')
        roster=[(1,'STARTER',90),(2,'UNUSED_SUBSTITUTE',0)]
        for row in roster:
            db.execute('INSERT INTO player_match_minutes VALUES(1,2,?,?,?)',row)
            if row==roster[0]:
                db.commit()
        self.assertEqual(check(db,1,2,roster),'COMPLETE')
        db.rollback()
        self.assertEqual(check(db,1,2,roster),'PARTIAL')
        self.assertEqual(check(db,1,3,roster),'MISSING_SIDE')

    def test_different_ids_alone_insufficient(self):
        def rec(n,dob):
            return SimpleNamespace(provider_ids={'FotMob':n},birth_date=dob)
        first=rec('1','2001-01-01')
        self.assertFalse(distinct(first,rec('2',None)))
        self.assertFalse(distinct(first,rec('2',first.birth_date)))
        self.assertFalse(distinct(first,rec('1','2002-01-01')))
        self.assertTrue(distinct(first,rec('2','2002-01-01')))

    def test_only_scoped_diagnostic(self):
        row=dict(provider='FotMob',failure_classification='ROSTER_IDENTITY_CONFLICT',
                 last_error='ValueError:POSSIBLE_EXISTING_CANONICAL_IDENTITY;VERIFY_PROVIDER_BRIDGE_BEFORE_CREATE')
        self.assertTrue(replayable(row))
        self.assertFalse(replayable(dict(row,provider='Other')))
        self.assertFalse(replayable(dict(row,last_error='PROVIDER_ID_CONFLICT')))
