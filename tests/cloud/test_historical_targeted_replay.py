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
        self.assertEqual(run(),[('2024-01-02','2024-04-01'),('2024-07-02','2024-12-31')])
        other['endDate']=None
        self.assertEqual(run(),[('2024-01-02','2024-04-01')])
        other['startDate']='2023-01-01'
        from ops.cloud.historical_match_report import Hold
        with self.assertRaisesRegex(Hold,'OVERLAPPING_CLUB_PERIOD'):run()
