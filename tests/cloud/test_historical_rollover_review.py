"""Independent challenges to international occurrence and search binding."""
import hashlib
import json
import sqlite3
import unittest

from ops.cloud import historical_national as nt, historical_secondary as sec
from ops.cloud.historical_international_results import season


class CalendarReplay(unittest.TestCase):
    def setUp(self):
        db=self.db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE football_teams(team_key,display_name,team_type,level);
        INSERT INTO football_teams VALUES ('h','Italy','NATIONAL','SENIOR'),('a','Japan','NATIONAL','SENIOR');
        CREATE TABLE international_matches(match_id,madrid_date,kickoff_utc,home_team_key,away_team_key,
            score,competition_key,duration_minutes,stage,match_state);
        INSERT INTO international_matches VALUES
          ('x','2025-04-01','2025-04-01T23:00:00Z','h','a','2-1','INTERNATIONAL_FRIENDLY',90,NULL,'COMPLETED'),
          ('y','2025-04-02','2025-04-01T23:00:00+00:00','a','h','1-2','INTERNATIONAL_FRIENDLY',90,NULL,'FINISHED');
        CREATE TABLE international_match_provider_ids(match_id,provider,evidence_id);
        INSERT INTO international_match_provider_ids VALUES ('x','one','1'),('y','two','2');
        CREATE TABLE international_appearances(match_id,player_id,represented_team_key,participation_status,minutes);
        INSERT INTO international_appearances VALUES ('x',1,'h','STARTER',78),('y',1,'h','STARTER',79);
        """)

    def aliases(self):
        return nt.calendar_aliases(self.db,'2025-01-01','2025-07-01')

    def test_same_instant_reverse_order(self):
        self.assertEqual(self.aliases(),{'x':'y'})
        self.assertEqual(self.db.execute('SELECT sum(minutes) FROM international_appearances').fetchone(),(157,))
        self.assertFalse(nt.calendar_aliases(self.db,'2025-04-02','2025-04-03'))

    def test_invalid_pair(self):
        for change in ("score='2-1'","duration_minutes=120","kickoff_utc='2025-04-01T22:59Z'",
                       "kickoff_utc='2025-04-01T23:00'","stage='Final'","match_state='CANCELLED'"):
            with self.subTest(change=change):
                self.db.execute('UPDATE international_matches SET '+change+" WHERE match_id='y'")
                self.assertFalse(self.aliases())
                self.db.rollback()
        self.db.execute("UPDATE international_match_provider_ids SET provider='one'")
        self.assertFalse(self.aliases())

    def test_person_conflict(self):
        self.db.execute("UPDATE international_appearances SET minutes=84 WHERE match_id='y'")
        self.assertFalse(self.aliases())
        self.db.execute("UPDATE international_appearances SET minutes=83 WHERE match_id='y'")
        self.assertEqual(self.aliases(),{'x':'y'})
        self.db.execute("UPDATE international_appearances SET participation_status='SUBSTITUTE_USED' WHERE match_id='y'")
        self.assertFalse(self.aliases())

    def test_entry_despite_rounding(self):
        self.db.execute("""UPDATE international_appearances SET participation_status='SUBSTITUTE_USED',
                        minutes=CASE match_id WHEN 'x' THEN 0 ELSE 1 END""")
        self.assertEqual(self.aliases(),{'x':'y'})
        self.db.execute("UPDATE international_appearances SET participation_status='UNUSED_SUBSTITUTE' WHERE match_id='x'")
        self.assertFalse(self.aliases())

    def test_existing_append_once(self):
        self.db.executescript("""
        CREATE TABLE international_fact_evidence(match_id,player_id,evidence_id,field_name,claim_json,accepted,status);
        CREATE TABLE persistent_source_evidence(evidence_id,provider,source_url,acquired_at,body_sha256,
            asset,location,scope,verification,unresolved_hold,payload_json);
        """)
        proof=dict(provider='UEFA',url='https://example.org/report',sha256='b'*64,location='p.2')
        def confirm(n):
            nt.write_fact(self.db,'x',1,'h','2025-04-01','10','STARTER',n,proof,'PLAYER_EVENT_TIMELINE')
        confirm(79)
        confirm(79)
        with self.assertRaises(ValueError):confirm(84)
        self.assertEqual(self.db.execute('SELECT count(*) FROM international_fact_evidence').fetchone(),(1,))
        self.assertEqual(self.db.execute("SELECT minutes FROM international_appearances WHERE match_id='x'").fetchone(),(78,))

    def test_unbound_candidate(self):
        key=[9,'h','x','2025-04-01']
        a=dict(team='h',match='x',day=key[-1],player=9,name='Fiction Person',role='LISTED',source='one',sha256='a'*64)
        b=dict(a,player=None,candidates=[9],source='two',sha256='b'*64,unambiguous=True)
        review=lambda *r:sec.compatible_listings(key,r,a['name'])
        self.assertIsNone(review(b))
        self.assertEqual(review(a,b),[a,b])
        for other in (dict(b,events=[1]),dict(b,candidates=[9,10]),dict(b,role='STARTER'),
                      dict(b,sha256=a['sha256']),dict(b,day='2025-04-02')):
            self.assertIsNone(review(a,other))

    def test_graphic_clock(self):
        proof=dict(provider='UEFA',sha256='e'*64,entry_clock=[90,90])
        self.assertTrue(nt.zero_entry('SUBSTITUTE_USED',0,proof))
        self.assertFalse(nt.zero_entry('SUBSTITUTE_USED',0,dict(proof,entry_clock=[89,90])))
        self.assertFalse(nt.zero_entry('LISTED',0,proof))

    def test_unverified_season(self):
        raw=json.dumps(dict(team=dict(id='45',displayName='France'),status='success',
                       requestedSeason=dict(year=2024,name='2024 International Friendly'),events=[])).encode()
        u=sec.BASE+'fifa.friendly/teams/45/schedule?season=2024'
        page='https://www.espn.com/soccer/team/results/_/id/45/season/2024'
        body=b'France 2024 Results - ESPN France Results All Competitions International Friendly <div></div>'
        ref=dict(sha256=hashlib.sha256(raw).hexdigest(),url=u,final=u,start='2024-07-01',
                 end_exclusive='2025-01-01',observed='2025-02-01',status=200,
                 results=dict(url=page,final=page,status=200,observed='2025-02-02',
                              sha256=hashlib.sha256(body).hexdigest()))
        with self.assertRaisesRegex(ValueError,'RESULTS_COVERAGE'):season(ref,raw,body)
        with self.assertRaisesRegex(ValueError,'RESULTS_SEASON'):season(ref,raw,body+b'x')


class TournamentCoverage(unittest.TestCase):
    def run_feed(self,*,duration=120,team_id='45',title='Africa Cup of Nations',display='AET',extra=''):
        def capture(url,body):
            return dict(sha256=hashlib.sha256(body).hexdigest(),url=url,final=url,status=200,observed='2026-07-18')
        data=dict(status='success',team=dict(id='45',displayName='Testland'),
                  requestedSeason=dict(year=2026,name='2026 International Friendly'),events=[])
        schedule=json.dumps(data).encode()
        header='Testland 2026 Results - ESPN Testland Results All Competitions '
        row='<tr><td><a href="/gameId/8">Sun, Jan 4 Testland 2 - 1 Away '+display+' Africa Cup of Nations</a></td></tr>'
        body=(header+'<div class="Table__Title">January, 2026</div><table>'+row+extra+'</table>').encode()
        comp=dict(id='8',date='2026-01-04T17:00Z',status=dict(clock=duration*60,
                 type=dict(name='STATUS_FINAL_AET',completed=True)),competitors=[
                     dict(homeAway='away',team=dict(id='56',displayName='Away'),score=dict(displayValue='1')),
                     dict(homeAway='home',team=dict(id='45',displayName='Testland'),score=dict(displayValue='2'))])
        edition=dict(year=2025,displayName='2025 '+title)
        event=dict(id='8',date=comp['date'],season=edition,competitions=[comp])
        cup=json.dumps(dict(data,team=dict(id=team_id,displayName='Testland'),
                            requestedSeason=edition,events=[event])).encode()
        ref=capture(sec.BASE+'fifa.friendly/teams/45/schedule?season=2026',schedule)
        ref.update(start='2026-01-01',end_exclusive='2026-07-01',
                   results=capture('https://www.espn.com/soccer/team/results/_/id/45/season/2026',body),
                   tournaments={'caf.nations':capture(sec.BASE+'caf.nations/teams/45/schedule?season=2025',cup)})
        return season(ref,schedule,body,tournaments={'caf.nations':cup})[1]

    def test_next_calendar_year_is_not_next_edition(self):
        self.assertEqual(self.run_feed()['8'][1:],(['Testland','Away'],(2,1),'2026-01-04','Africa Cup of Nations',120))

    def test_unbound_schedule_rows(self):
        for extra in ['<tr><td><a href="/gameId/7">Other</a></td></tr>','<tr><td>Incomplete</td></tr>']:
            with self.assertRaises(ValueError):self.run_feed(extra=extra)

    def test_competition_and_team_cannot_be_borrowed(self):
        with self.assertRaises(ValueError):self.run_feed(team_id='3')
        with self.assertRaises(ValueError):self.run_feed(title='International Friendly')

    def test_extra_time_requires_both_reports(self):
        with self.assertRaises(ValueError):self.run_feed(display='FT')
        with self.assertRaises(ValueError):self.run_feed(duration=90)


class BenchProof(unittest.TestCase):
    def replay(self,sub=12,second=12,person=13,order='Testland - Deutschland'):
        from ops.cloud.historical_dfb import unused_bench
        from datetime import datetime
        url='https://datencenter.dfb.de/datencenter/laenderspiel/2023-2024/saison/testland-deutschland-212'
        def anchor(i):return f'<a href="https://datencenter.dfb.de/profil/{i}">Player {i}</a>'
        def group(values):
            return '<div class="m-MatchDetails-lineup-table"><div class="m-MatchDetails-lineup-person--away">'+''.join(map(anchor,values))+'</div></div>'
        def ledger(title,i):
            return (f'<div class="m-MatchDetails-history"><div class="m-MatchDetails-history-title">{title}</div>'
                    '<div class="m-MatchDetails-history-item"><div class="m-MatchDetails-history-minute">81\'</div>'
                    f'<div class="m-MatchDetails-history-event--away">{anchor(i)} für {anchor(10)}</div></div></div>')
        html=(f'<html><head><link rel="canonical" href="{url}"><title>{order}, 0:2, Länderspiel 2023/24 Saison - DFB Datencenter</title></head>'
              '<body><div class="m-MatchDetails-subline">Dienstag, 02. April 2024, 20:00 Uhr, Test</div>'+
              group(range(1,12))+group(range(12,17))+ledger('Wechsel',sub)+ledger('Spielverlauf',second)+'</body></html>')
        return unused_bench(html.encode(),url,'away',['Testland','Germany'],'0-2',
                            datetime.fromisoformat('2024-04-02T18:00Z'),str(person),'Player 13')

    def test_complete_bench(self):
        self.assertEqual(self.replay(),(16,1))

    def test_substitution_precludes_unused(self):
        with self.assertRaises(ValueError):self.replay(13,13)
        with self.assertRaises(ValueError):self.replay(12,13)

    def test_order_and_identity(self):
        with self.assertRaises(ValueError):self.replay(order='Deutschland - Testland')
        with self.assertRaises(ValueError):self.replay(person=14)
