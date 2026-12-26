"""Hand-labelled contracts. No replacement of acquisition, decisions or routing."""
from pathlib import Path
import tempfile
import hashlib
import unittest
from ops.cloud.historical_workload.demand import dated_targets
from ops.cloud.historical_workload.adapters import Fields
from ops.cloud.historical_workload.plan import dispatch


def decode(data,expected):
    if data.decode()!=expected:raise ValueError('identity')
    return dict(name=expected)


class Scope(unittest.TestCase):
    def test_all_kinds_same_boundary_and_conflict(self):
        spans=[['2025-01-01','2025-01-10']]
        external={'1':[[31,'2025-01-02','2025-01-08','LOAN_IN','verified']]}
        low=[]
        trim=dated_targets({},external,[[7,'1','2025-01-05','2025-01-06','p','FIRST_TEAM']],[],low)
        tasks={kind:[['unit','1',1,10,spans,'claim']] for kind in ('calendar','lineup','history','minutes','management')}
        trim(tasks)
        self.assertEqual(len(tasks),5)
        for items in tasks.values():
            self.assertEqual(items[0][4],[['2025-01-01','2025-01-03'],['2025-01-05','2025-01-07'],['2025-01-08','2025-01-10']])
        self.assertEqual(low[0]['windows'],[['2025-01-03','2025-01-05'],['2025-01-07','2025-01-08']])

    def test_cache_has_arguments_and_negative_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'body';p.write_bytes(b'name')
            t=hashlib.sha256(p.read_bytes()).hexdigest()
            f=Fields({t:p},{})
            with self.assertRaises(ValueError):f.read('demo',t,decode,'other')
            self.assertEqual(f.read('demo',t,decode,'name'),{'name':'name'})
            p.unlink()
            self.assertEqual(f.read('demo',t,decode,'name'),{'name':'name'})
            with self.assertRaises(ValueError):f.read('demo',t,decode,'other')
            self.assertEqual([x[-1] for x in f.trace],['READ','READ','REUSE','REUSE'])

    def test_changed_dependency_opens_only_one(self):
        jobs=[[1,1,['minutes',m],[['u','p',0,1,[['2024-08-01','2024-08-02']],'q']]] for m in 'ab']
        deps=dict(by_task={'minutes:a':'old','minutes:b':'no_body'})
        stamps={}
        dispatch(jobs,{},stamps,deps,True)
        old=dict(tasks={n:dict(processed=v) for n,v in stamps.items()})
        deps['by_task']['minutes:b']='body'
        self.assertEqual(dispatch(jobs,old,{},deps,True)[0],[jobs[1]])

    def test_edition_can_cross_july_without_a_previous_match(self):
        import json,sqlite3
        from ops.cloud.historical_workload.demand import calendars
        f=dict(id='99',home=dict(id='9847',name='Home'),away=dict(id='9',name='Away'),
               status=dict(utcTime='2025-07-09T19:10:00Z',finished=True,scoreStr='4 - 0'))
        page=dict(details=dict(id='78',name='Cup',gender='male',selectedSeason='2025'),fixtures={'allMatches':[f]})
        body=('<script id="__NEXT_DATA__" type="application/json">'+json.dumps({'props':{'pageProps':page}})+'</script>').encode()
        t=hashlib.sha256(body).hexdigest()
        inp=dict(matrix=dict(units=[dict(club_id=9847,unit=u,data_accepted=False) for u in ['2024/25-H2','2025/26-H1']]),
            inventory=dict(catalogues={'edition':dict(content_sha256=t,request=dict(expected_ids={'competition':'78'},
              context={'season':'2025'},url='https://www.fotmob.com/leagues/78/overview'))}))
        db=sqlite3.connect(':memory:')
        try:
            db.execute('create table matches(competition_id,home_id,away_id,local_date,match_id,kickoff)')
            db.execute('create table canonical_fixture_sources(match_id,domain,provider,provider_match_id)')
            with tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp)/'page';p.write_bytes(body)
                fields=Fields({t:p},{})
                z=calendars(db,inp,fields,set())
                self.assertEqual([x['unit'] for x in z['leads']['https://www.fotmob.com/match/99']],['9847:2025/26-H1'])
                self.assertFalse(calendars(db,inp,fields,{t})['leads'])
        finally:db.close()

    def test_age_level_is_preserved_in_player_reports(self):
        import json
        from ops.cloud.historical_workload.collect import national_rows
        game=dict(teamId=21,teamName='A U21',opponentTeamId=22,opponentTeamName='B U21',
            isHomeTeam=True,id=123,matchDate={'utcTime':'2025-10-01T15:00:00Z'},homeScore=1,awayScore=0,
            playedInMatch=True,minutesPlayed=85,leagueId=10437,leagueName='EURO U-21 Qualification')
        team=dict(participantId=7,teamId=21,team='A U21',startDate='2025-08-01',hasUncertainData=False)
        data=dict(id=7,gender='male',recentMatches=[game],careerHistory={'careerItems':{'national team':{'teamEntries':[team]}}})
        raw=('<script id="__NEXT_DATA__" type="application/json">'+json.dumps(dict(props=dict(pageProps=dict(data=data))))+'</script>').encode()
        a=national_rows(raw,'7',7,dict(observed='2025-12-01',sha256='t',url='p'))
        self.assertEqual((a[0]['games'][0]['level'],a[0]['games'][0]['result']['homeScore']),('U21',1))

    def test_friendly_frozen_and_personal_join_same_game(self):
        from ops.cloud.historical_discovery import physical
        a=dict(domain='N',teams=['A','B'],level='SENIOR',score='4-1',kickoff='2026-05-31T13:00:00Z',competition='INTERNATIONAL_FRIENDLY')
        self.assertEqual(physical(a,dict(a,competition='OFFICIAL_COMPETITION:SENIOR_FRIENDLY')),'ALIAS')
        self.assertEqual(physical(a,dict(a,level='U21')),'DISTINCT')

    def test_same_clock_alias_keeps_known_role_in_either_order(self):
        from ops.cloud.historical_workload.view import separate_overlaps
        a=['2025-10-01','N','profile',45,'PLAYED_ROLE_UNKNOWN']
        b=[*a[:2],'sheet',45,'SUBSTITUTE_USED']
        ctx=dict(time=a[0]+'T12:00:00Z',kickoff=a[0]+'T12:00:00Z',duration=90,
                 competition='INTERNATIONAL_FRIENDLY',sides=['A','B'],score='1-0')
        info={('N',x[2]):dict(ctx) for x in (a,b)}
        for rows in ([a,b],[b,a]):
            keep,review=separate_overlaps(rows,set(),info,{})
            self.assertEqual((keep,review[0]['other'],review[0]['retained']),([b],a,b))
        info['N','sheet']['score']='2-1'
        self.assertEqual(separate_overlaps([a,b],set(),info,{})[0],[a])
