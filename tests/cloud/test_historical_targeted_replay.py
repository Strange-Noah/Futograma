"""Historical queue and evidence regression tests. No live football inputs."""
import base64
import gzip
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops.cloud import historical_allocation as pool, historical_controller as ctl
from ops.cloud import historical_membership as membership, historical_uefa_sheet as sheets
from squad_pipeline.six_club_validation import CLUBS


class BoundedWork(unittest.TestCase):
    def test_spare_budget_only_if_routine_is_idle(self):
        profile={'1':[]}
        empty=pool.distribute([],11,5,profile,{'a'})
        self.assertEqual((empty['profile'],empty['review'],empty['routine']),(6,11,0))
        job=dict(task_type='ACQUIRE_SOURCE',status='READY',attempts=0,retry_after=0)
        busy=pool.distribute([job],11,5,profile,{'a'})
        self.assertEqual((busy['profile'],busy['review'],busy['routine']),(3,8,3))
        self.assertEqual(pool.distribute([],11,0,{},set())['review'],0)

    def test_management_before_nearest_history_without_duplicate_weight(self):
        item=dict(unit='far',date='2025-03-01',player=1)
        work={'3':[dict(unit='near',date='2025-01-01')],
              '1':[item]*12,'2':[item,dict(item,date='2025-03-02')]}
        self.assertEqual(pool.profile_order(work,{'near':1,'far':99}),['2','1','3'])

    def test_control_checkpoint_reuses_directory_without_network(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            path=root/'control'/'directory.json'
            path.parent.mkdir()
            task=dict(native='2',player=1,provider='DFB')
            cached={'2':dict(task=task,status='FOUND')}
            ctl.write(path,cached)
            prior=dict(control_folder='control',sidecars={'directory.json':ctl.sha(path)})
            with patch.object(ctl,'profile_tasks',return_value=[task]),patch.object(ctl,'fetch_profile') as call:
                result,calls=ctl.acquire(None,{}, {},root,root,prior)
                call.assert_not_called()
                self.assertEqual((result,calls),(cached,0))
                path.write_bytes(b'{}')
                with self.assertRaises(ValueError):ctl.acquire(None,{}, {},root,root,prior)

    def test_accepted_profile_cannot_reopen_a_different_half(self):
        rows=[dict(unit='old',player='3'),dict(unit='active',player='3'),dict(unit='unexpected',player='4')]
        active,retired=ctl.partition_profiles(rows,{'old':dict(data_accepted=True),
            'active':dict(data_accepted=False)},{'old':{'sha256':'pinned'}})
        self.assertEqual(active,rows[1:])
        self.assertEqual(retired,{'old':1})
        self.assertEqual(ctl.partition_profiles(rows,{'old':dict(data_accepted=True)},{}), (rows,{}))


class TextSheet(unittest.TestCase):
    def test_long_away_and_combining_mark(self):
        for away in (386,391,415):
            data=[(134,175,'Türki'),(171,172,'\u0307'),(171,175,'ye'),(away,175,'Beta Club'),
                  (24,219,'1'),(547,219,'2'),(258,200,'20:45CET'),(285,620,"90'")]
            with patch.object(sheets,'sheet',return_value={}),patch.object(sheets,'timeline',return_value={}), \
                 patch.object(sheets,'substitutions',return_value=[]),patch.object(sheets,'dismissals',return_value=[]):
                parsed=sheets.parse([dict(text=data)])
                self.assertEqual(parsed['teams'],['Türkiye','Beta Club'])
                self.assertEqual(sheets.ordered_header(data[:5]+[(547,221,'2')])[1],[1,2])
                for wrong in (data[1:],data+[(412,175,'Another')],data[:-4]+data[-3:],
                              data+[(24,220,'0')], [v for v in data if v[0]!=away]):
                    with self.assertRaises(ValueError):sheets.parse([dict(text=wrong)])

    def test_card_annotation_does_not_erase_roster(self):
        cells=[(30,490,'Coach:')]+[(32,240+i*10,str(i+1)+' Player') for i in range(12)]
        cells.remove((32,280,'5 Player'))
        cells.extend([(32,280,'5'),(56,280,'Player')])
        cells.remove((32,250,'2 Player'))
        cells.extend([(32,250,'2'),(56,250,'Other Player')])
        note=(179,280,'2 Other Player')
        with self.assertRaises(ValueError):sheets.sheet(cells+[(179,280,'2 Unknown'),(271,280,'Y')],True)
        with self.assertRaises(ValueError):sheets.sheet(cells+[note],True)
        self.assertEqual(sheets.sheet(cells+[note,(271,280,'Y')],True),sheets.sheet(cells,True))


class CareerWindows(unittest.TestCase):
    def test_only_uncontested_days_survive(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
            INSERT INTO verified_identity_links VALUES(1,'FotMob','21');
            CREATE TABLE players(player_id,display_name);
            INSERT INTO players VALUES(1,'Test Name');""")
        club=next(iter(CLUBS))
        row=dict(participantId=21,teamId=club,teamGender='male',hasUncertainData=False,active=False,
                 appearances='1',startDate='2024-01-01',endDate='2024-12-31')
        other=dict(row,teamId=99,startDate='2024-04-01',endDate='2024-07-01')
        def run():
            data=dict(id=21,name='Test Name',gender='male',careerHistory=dict(careerItems=dict(senior=dict(teamEntries=[row,other]))))
            raw=('<script id="__NEXT_DATA__">'+json.dumps(dict(props=dict(pageProps=dict(data=data))))+'</script>').encode()
            record=dict(task=dict(native='21',player=1),url='https://www.fotmob.com/players/21',observed='2025-01-01',
                        body=base64.b64encode(gzip.compress(raw)).decode(),sha256=hashlib.sha256(raw).hexdigest())
            return [(x.effective_from,x.end_exclusive) for x in membership.senior_periods(db,record,club)]
        # A distinct receiving club requires explicit return evidence.
        self.assertEqual(run(),[('2024-01-02','2024-04-01')])
        other['teamId']=club
        # The second row also overlaps completely, so hold the ambiguous history.
        from ops.cloud.historical_match_report import Hold
        with self.assertRaisesRegex(Hold,'OVERLAPPING_CLUB_PERIOD'):run()
        other['teamId']=99
        other['endDate']=None
        self.assertEqual(run(),[('2024-01-02','2024-04-01')])
        other['startDate']='2023-01-01'
        with self.assertRaisesRegex(Hold,'OVERLAPPING_CLUB_PERIOD'):run()


    def test_unrelated_overlapping_spell_does_not_hide_an_independent_later_registration(self):
        from squad_pipeline import managed_roster
        from ops.cloud.historical_match_report import Hold
        db=sqlite3.connect(':memory:')
        db.row_factory=sqlite3.Row
        self.addCleanup(db.close)
        managed_roster.migrate(db)
        db.executescript("""CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
            INSERT INTO verified_identity_links VALUES(1,'FotMob','21');
            CREATE TABLE players(player_id,display_name);
            INSERT INTO players VALUES(1,'Test Name');""")
        club=next(iter(CLUBS))
        first=dict(participantId=21,teamId=club,teamGender='male',hasUncertainData=False,active=False,
                   appearances='1',startDate='2022-01-01',endDate='2022-06-01')
        other=dict(first,teamId=99,startDate='2021-12-01',endDate='2022-12-01')
        later=dict(first,startDate='2024-01-01',endDate='2024-12-31')
        def apply(day):
            data=dict(id=21,name='Test Name',gender='male',careerHistory=dict(
                careerItems=dict(senior=dict(teamEntries=[first,other,later]))))
            raw=('<script id="__NEXT_DATA__">'+json.dumps(dict(props=dict(pageProps=dict(data=data))))+'</script>').encode()
            record=dict(task=dict(native='21',player=1,provider='FotMob'),url='https://www.fotmob.com/players/21',
                        observed='2025-01-01',body=base64.b64encode(gzip.compress(raw)).decode(),
                        sha256=hashlib.sha256(raw).hexdigest())
            return membership.apply_periods(db,record,[dict(unit=str(club)+':window',date=day)])
        with self.assertRaisesRegex(Hold,'OVERLAPPING_CLUB_PERIOD'):apply('2022-05-01')
        self.assertEqual([v['day'] for v in apply('2024-06-01')],['2024-06-01'])
        self.assertEqual(apply('2024-06-01'),[])
        self.assertFalse(managed_roster.decision(db,club,1,'2024-06-02')['included'])
        other['endDate']=None
        with self.assertRaisesRegex(Hold,'OVERLAPPING_CLUB_PERIOD'):apply('2024-07-01')
        self.assertEqual(db.execute('SELECT count(*) FROM club_management_events').fetchone()[0],1)


class OperationalReceipts(unittest.TestCase):
    def test_scope_baseline_survives_club_detail_admission(self):
        prior={'unit':dict(missing=[['MANAGEMENT_INTERVAL',1]],conflicts=[])}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'test.sqlite'
            db=sqlite3.connect(path)
            db.executescript('CREATE TABLE matches(id);CREATE TABLE player_match_minutes(minutes);'
                             'INSERT INTO player_match_minutes VALUES(10);')
            db.close()
            additions=[]
            def consume(conn,items):
                self.assertEqual(items,{'fresh':True})
                conn.executescript('INSERT INTO matches VALUES(1);INSERT INTO player_match_minutes VALUES(80);')
                additions.append(dict(new_player_match_rows=1,numeric_rows=1,unused_verified=0,minutes=80))
            _,delta,counts=ctl.admit_fresh_details(path,additions,consume,{'fresh':True,'old':True},{'old':True})
            self.assertEqual((delta,counts),([1,1,80],(2,2,90)))
            self.assertEqual(ctl.workload_delta(prior,prior)['missing']['before'],1)

    def test_exact_delta_preserves_multiplicity_and_retired_units(self):
        old=dict(a=dict(missing=[['X',1],['X',1],['Y',2]],conflicts=[['Z',3]]),
                 archived=dict(missing=[['X',4]],conflicts=[]))
        new=dict(a=dict(missing=[['X',1],['Y',5]],conflicts=[]),
                 discovered=dict(missing=[['X',7]],conflicts=[]))
        delta=ctl.workload_delta(old,new)
        self.assertEqual(delta['missing'],dict(before=3,after=2,removed={'X':1,'Y':1},added={'Y':1}))
        self.assertEqual(delta['left'],['archived'])
        self.assertEqual(delta['entered'],['discovered'])
        self.assertEqual(delta['conflicts']['removed'],{'Z':1})

    def test_skip_stale_comparison(self):
        from pathlib import Path
        h=dict(latest_delivery=dict(run='runs/5',output_sha256='a',graded_scope={'k':1}))
        self.assertEqual(ctl.previous_scope(h,{'epoch':'5'},Path('.'),'a'),{'k':1})
        self.assertEqual(ctl.previous_scope(h,{'epoch':'5'},Path('.'),'b'),{})
        self.assertEqual(ctl.previous_scope(h,{'epoch':'6'},Path('.'),'a'),{})

    def test_same_match_target_both_sides(self):
        def row(pid,team,mid):
            return ['CALLUP_OR_COMPLETE_SHEET',[pid,team,mid,'2025-01-01']]
        a=row(-123456789012345678,'home','x')
        targets=ctl.match_targets({'u':dict(missing=[a,a,row(2,'away','x'),row(3,'home','a')])})
        self.assertEqual([x['match'] for x in targets],['x','a'])
        self.assertEqual(len(targets[0]['requests']),2)
        self.assertIn(('2025-01-01','home','-123456789012345678','u'),targets[0]['requests'])

    def test_conflict_columns_preserve_rejection(self):
        from ops.cloud.historical_national import check_fixture_columns
        data=dict(match_id='m',home_team_key='a',away_team_key='b',duration_minutes=90,
                  kickoff_utc='2025-06-01T18:15:00+00:00',score='1 : 1',match_state='FINISHED',competition_key='cup')
        event=dict(score='1-1',competition='cup',duration=90,kickoff='2025-06-01T20:15:00+02:00')
        check_fixture_columns(data,['a','b'],event,True)
        with self.assertRaisesRegex(ValueError,'PHYSICAL_MATCH_CONFLICT') as ctx:
            check_fixture_columns(data,['a','c'],event,False)
        self.assertEqual(ctx.exception.differences['fields'],['away_team_key','competition_key'])
        with self.assertRaisesRegex(ValueError,'TIME_OR_DURATION_CONFLICT') as ctx:
            check_fixture_columns(data,['a','b'],dict(event,duration=120),True)
        self.assertEqual(ctx.exception.differences['fields'],['duration_minutes'])

    def test_verified_payload_reused_after_data_delivery(self):
        with tempfile.TemporaryDirectory() as td,patch.object(ctl,'ROOT',Path(td)):
            path=Path(td)/'.cloud'/'previous'/'directory.json'
            path.parent.mkdir(parents=True)
            ctl.write(path,{'key':1})
            ref=dict(path=str(path.relative_to(td)),sha256=ctl.sha(path))
            self.assertEqual(ctl.directory_cache(Path(td),dict(dfb_directory=ref)),{'key':1})
            path.write_bytes(b'changed')
            with self.assertRaises(ValueError):ctl.directory_cache(Path(td),dict(dfb_directory=ref))


    def test_scheduled_end_on_receiving_side_is_not_a_return(self):
        from squad_pipeline import managed_roster
        from ops.cloud.historical_match_report import Hold
        db=sqlite3.connect(':memory:')
        db.row_factory=sqlite3.Row
        self.addCleanup(db.close)
        managed_roster.migrate(db)
        managed_roster.add_event(db,2,3,'LOAN_IN','2024-07-01','2024-07-01',[{'proof':'registered'}],
                                 'signed',end_exclusive='2025-01-01')
        proof=membership.MembershipEvidence(3,1,'FIRST_TEAM','2024-01-01','2026-01-01','url','hash')
        with patch.object(membership,'senior_periods',return_value=[proof]):
            with self.assertRaisesRegex(Hold,'MANAGEMENT_CONFLICT'):
                membership.apply_periods(db,dict(task=dict(provider='FotMob'),observed='2026-01-01'),
                                         [dict(unit='1:window',date='2025-02-01')])
        self.assertEqual(db.execute('SELECT COUNT(*) FROM club_management_events').fetchone()[0],1)
