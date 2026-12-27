import json
import unittest
from collections import defaultdict

from ops.cloud.historical_workload.report_links import report_rows, extend_index
from ops.cloud.historical_workload.routes import claim_matches
from ops.cloud.historical_workload.collect import directory_label
from ops.cloud.historical_workload.demand import cap_fields
from ops.cloud.historical_workload.discovery import calendar_ranges
from ops.cloud.historical_workload.online import choose
from ops.cloud.historical_workload.facts import match_context


class JumpTests(unittest.TestCase):
    def setUp(self):
        self.time = '2025-03-22T12:00:00Z'
        self.form = dict(linkToMatch='/matches/alpha-vs-beta/abc#93',
            home=dict(id=1, name='Alpha', isOurTeam=True), away=dict(id=2, name='Beta', isOurTeam=False),
            date=dict(utcTime=self.time), score='2 - 1', tooltipText=dict(
                utcTime=self.time, homeTeamId=1, awayTeamId=2, homeScore=2, awayScore=1))
        self.page = dict(general=dict(matchId=94, matchTimeUTCDate='2025-04-09T12:00:00Z', homeTeam=dict(id=1), awayTeam=dict(id=3),
                         homeTeamIsNationalTeam=True, awayTeamIsNationalTeam=True, finished=True),
                         header=dict(status=dict(finished=True), teams=[dict(id=1), dict(id=3)]),
                         content=dict(matchFacts=dict(teamForm=[[self.form], []])))
    def extract(self):
        return report_rows(('<script id="__NEXT_DATA__">'+json.dumps(
            dict(props=dict(pageProps=self.page)))+'</script>').encode(),'94')

    def test_disclosed_parent_and_independent_score(self):
        row, = self.extract()
        self.assertEqual((row['native'],row['score'],row['day']), ('93','2-1','2025-03-22'))
        self.assertNotIn('player', row)
        self.assertNotIn('minutes', row)
        self.form['tooltipText']['homeScore']=0
        self.assertFalse(self.extract())
        self.form['tooltipText']['homeScore']=2
        self.form['linkToMatch']='https://untrusted.invalid/matches/a/x#93'
        self.assertFalse(self.extract())
        self.form['linkToMatch']='/matches/a/x#93'
        self.page['general']['homeTeamIsNationalTeam']=False
        self.assertFalse(self.extract())

    def test_report_does_not_expand_rolling_window(self):
        row, = self.extract()
        class Source:
            paths={'a','b'}
            def read(self,kind,key,parser,native):
                return [dict(row,score='3-1' if key=='b' else '2-1')]
        stock={'captures':{'https://www.fotmob.com/match/94':'a','https://www.fotmob.com/match/95':'b'}}
        bindings={'alpha':[('1','','9999')],'beta':[('2','','9999')]}
        result=defaultdict(list)
        extend_index(result,stock,Source(),set(),bindings)
        self.assertFalse(result)
        extend_index(result,stock,Source(),{'b'},{'alpha':bindings['alpha']})
        self.assertFalse(result)
        extend_index(result,stock,Source(),{'b'},bindings)
        self.assertEqual(set(result),{'alpha','beta'})
        self.assertEqual(calendar_ranges(result),{})
        self.assertEqual(result['alpha'][0]['sha256'],'a')

    def test_panel_still_verifies_score_and_kickoff(self):
        row, = self.extract()
        g=dict(finished=True,homeTeamIsNationalTeam=True,awayTeamIsNationalTeam=True,gender='male',
               homeTeam=self.form['home'],awayTeam=self.form['away'],leagueId=91,matchTimeUTCDate=self.time)
        h=dict(teams=[dict(id=1,score=2),dict(id=2,score=1)],status=dict(finished=True,utcTime=self.time))
        panel=dict(native='93',general=g,header=h)
        self.assertEqual(match_context(panel,[row])['competition'],'91')
        for replacement in (dict(score='1-2'),dict(kickoff='2025-03-22T12:31:00Z'),dict(ids=['2','1'])):
            with self.assertRaises(ValueError):match_context(panel,[dict(row,**replacement)])

    def test_rank_a_known_minute_before_broad_report(self):
        def item(n, keys, focus):
            return dict(key=str(n),state='OPEN',route='report',url='https://www.fotmob.com/match/'+str(n),
                        targets={k:dict(primary=True,minutes=50,probability=.1) for k in keys},focus=focus,cost=[2,8])
        self.assertEqual(choose([item(1,'abc',[]),item(2,'d',['d'])],1)[0]['key'],'2')

    def test_alias_and_ambiguity(self):
        fixtures=[('',n,'') for n in ('snapshot','live')]
        ctx={('N',n):dict(kickoff=self.time) for _,n,_ in fixtures}
        claim={'kickoff':'2025-03-22T12:30:00Z'}
        self.assertEqual(len(claim_matches(ctx,{},fixtures,claim)),2)
        self.assertEqual(claim_matches(ctx,{'snapshot':'live'},fixtures,claim),{'live'})

    def test_directory_and_shootout(self):
        self.assertEqual(directory_label('DR Congo'),'Congo DR')
        self.assertEqual(directory_label('Cape Verde'),'Cape Verde Islands')
        page=b'<tr><td>22 Mar 2025</td><td><a href="/matches/alpha-v-beta-22-march-2025-93/">Alpha v Beta</a></td><td>1-1 (3-4)</td></tr>'
        self.assertEqual(cap_fields(page,'Alpha')['links'][0]['score'],'1-1')
        self.assertFalse(cap_fields(page.replace(b'(3-4)', b'3-4'),'Alpha')['links'])

    def test_shorten_or_stop_and_prefer_direct(self):
        from ops.cloud.historical_workload.report_links import route_backwards
        from ops.cloud.historical_workload.online import key
        game = {('N','m'):dict(sides=['alpha','delta'],day='2025-03-01')}
        case = dict(scope='MANAGED',domain='N',role='STARTER',level='SENIOR',conflict=False,
                    key='unknown',match='m',player='player')
        row, = self.extract()
        row.update(sha256='a',url='https://www.fotmob.com/match/94')
        pool={}
        def add(url,route,q,k,amount,chance,first,dependency,**kwargs):
            self.assertEqual(amount,0)
            pool[key(url)]=dict(targets={k:None},explore=True)
        def plan(reached):
            inputs={'_backlinks':{'alpha':[row,dict(row,native='98',day='2025-04-03')]}}
            ledger={'attempts':{'a':dict(backtrack=[dict(target='unknown',via_day=reached)])}}
            route_backwards([case],game,inputs,ledger,pool,add)
        plan('2025-04-01')
        self.assertEqual(list(pool),['report:93'])
        pool.clear()
        plan('2025-03-22')
        self.assertFalse(pool)
        pool['direct'] = dict(targets={'unknown':None},explore=False)
        plan('2025-04-01')
        self.assertEqual(list(pool),['direct'])

    def test_missing_opponent_needs_unique_existing_game(self):
        row, = self.extract()
        class Source:
            paths={'a'}
            def read(self,*args):
                return [row]
        inputs={'captures':{'https://www.fotmob.com/match/94':'a'}}
        bindings={'alpha':[('1','','9999')]}
        result=defaultdict(list)
        lookup={('alpha','beta','2-1'):[('one',self.time),('two',self.time)]}
        extend_index(result,inputs,Source(),set(),bindings,lookup)
        self.assertFalse(result)
        lookup['alpha','beta','2-1'].pop()
        extend_index(result,inputs,Source(),set(),bindings,lookup)
        self.assertEqual(set(result),{'alpha'})
        self.assertEqual(result['alpha'][0]['required_match'],'one')

    def test_legacy_missing_gender_requires_an_existing_fixture(self):
        row, = self.extract()
        g=dict(finished=True,homeTeamIsNationalTeam=True,awayTeamIsNationalTeam=True,
               homeTeam=self.form['home'],awayTeam=self.form['away'],leagueId=91,matchTimeUTCDate=self.time)
        h=dict(teams=[dict(id=1,score=2),dict(id=2,score=1)],status=dict(finished=True,utcTime=self.time))
        panel=dict(native='93',general=g,header=h)
        with self.assertRaisesRegex(ValueError,'NATIONAL_SCOPE'):
            match_context(panel,[row])
        row['required_match']='existing'
        self.assertEqual(match_context(panel,[row])['score'],'2-1')
        g['gender']='female'
        with self.assertRaises(ValueError):
            match_context(panel,[row])
        del g['gender']
        g['awayTeamIsNationalTeam']=False
        with self.assertRaises(ValueError):
            match_context(panel,[row])
