import hashlib
import sqlite3
import unittest
from ops.cloud.historical_membership import replay_profiles
from ops.cloud.historical_scope_replay import equivalent,check_delta
from ops.cloud.historical_sheet_scope import roster_review


class PhysicalMatch(unittest.TestCase):
    def setUp(self):
        self.row=dict(home_id=1,away_id=2,match_state='COMPLETED',competition_id=7,
                      result='1 - 0',kickoff='2024-07-12T21:00:00+02:00',local_date='2024-07-12')
        self.players={p:('STARTER',90) for p in range(11)}

    def test_two_boundaries(self):
        other=dict(self.row,kickoff='2024-07-12T19:30:00+00:00')
        b={**self.players,1:('STARTER',85),13:('UNUSED_SUBSTITUTE',0)}
        self.assertTrue(equivalent(self.row,other,self.players,b))
        self.assertFalse(equivalent(self.row,dict(other,kickoff='2024-07-12T19:30:01+00:00'),self.players,b))
        for change in ({1:('STARTER',84)},{13:('SUBSTITUTE_USED',0)},{1:('STARTER',None)},
                       {13:('SUBSTITUTE_USED',3)},{1:('SUBSTITUTE_USED',90)}):
            self.assertFalse(equivalent(self.row,other,self.players,{**b,**change}))

    def test_doubt_keeps_events_separate(self):
        for modified in (dict(home_id=2,away_id=1),dict(result='1-1'),dict(competition_id=4),
                         dict(match_state='CANCELLED'),dict(local_date='2024-07-13'),dict(kickoff=None)):
            self.assertFalse(equivalent(self.row,dict(self.row,**modified),self.players,self.players))
        x=dict(self.row,away_id=None,metadata_json='{"away_team":"Red"}')
        y=dict(x,metadata_json='{"away_team":"Red FC"}')
        self.assertFalse(equivalent(x,y,self.players,self.players))
        self.assertTrue(equivalent(x,y,self.players,self.players,[['Red','Red FC']]))

    def test_projection_changes_no_minutes(self):
        def sample(m,n):
            return {'u':{'1':dict(included=[['2025-01-01','C',m,n,'STARTER']],supplementary=[],unattributed=[])}}
        links=[dict(other='old',primary='new')]
        self.assertEqual(check_delta(sample('old',78),sample('new',78),links,[])['retained'],1)
        for n in (79,0,None):
            with self.assertRaisesRegex(ValueError,'WORKLOAD_REGRESSION'):
                check_delta(sample('old',78),sample('new',n),links,[])


class RosterCoverage(unittest.TestCase):
    def test_retained_identity(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('create table verified_identity_links(provider,provider_player_id,player_id)')
        db.execute("insert into verified_identity_links values ('FotMob','314',-456)")
        url='https://www.fotmob.com/players/314'
        token=hashlib.sha256(b'x').hexdigest()
        def review(pid,body=b'x'):
            return replay_profiles(db,{url:['2026-05-01',None,pid,token]},lambda _:body)
        self.assertEqual(review('-456')['-456']['task']['native'],'314')
        self.assertFalse(review('314'))
        with self.assertRaisesRegex(ValueError,'PROFILE_DIGEST'):
            review('-456',b'y')
        db.execute("insert into verified_identity_links values ('FotMob','314',456)")
        self.assertFalse(review('-456'))

    def test_investigation_not_inference(self):
        panel={str(p):('First Other'+str(p),'STARTER') for p in range(11)}
        panel['15']=('Sample Person','LISTED')
        evidence=dict(source='11v11',role='LISTED',closed_side=True,unambiguous=True,native='15',player='23')
        def check(handle,claims,records=panel):
            return roster_review(records,{'Sample Person' if handle=='15' else 'Unique Example'},
                                 {handle},claims,23)
        self.assertEqual(check('15',[evidence]),'VERIFIED_LISTING_AND_SUBSTITUTIONS')
        self.assertEqual(check('16',[]),'VERIFIED_SHEET_NOT_LISTED')
        self.assertIsNone(check('15',[]))
        self.assertIsNone(check('16',[evidence]))
        self.assertIsNone(check('16',[dict(evidence,player=None,candidates=['23'])]))
        self.assertIsNone(check('15',[evidence,dict(evidence,role='STARTER')]))
        self.assertIsNone(check('16',[],{**panel,'15':('Someone Example','LISTED')}))
        self.assertIsNone(check('16',[],{k:v for k,v in panel.items() if k!='10'}))
