import unittest
from squad_pipeline.workload.documents import academy,duty_statement,italian_fixture,publication
from squad_pipeline.workload.service_day import movement
from squad_pipeline.workload.offers import safe


class ServiceWindows(unittest.TestCase):
    def test_register_boundaries(self):
        body="""2026/27 Premier League squad lists 02 Sep 2026
        <h5>United</h5>King, Samuel<br/>U21 players (Contract and Scholars; *Home grown)<br/>
        King, Joseph John*<br/><h5>City</h5>U21 players (Contract and Scholars)<br/>King, Samuel John"""
        def listed(n,d='2026-10-04'):
            return academy(body,'United',n,d)
        self.assertTrue(listed('Joseph John King'))
        self.assertFalse(listed('Samuel King'))
        self.assertFalse(listed('Joseph Mark King'))
        self.assertFalse(listed('Joseph King','2026-08-02'))
        self.assertFalse(listed('Joseph King','2027-09-10'))

    def test_article_identity(self):
        self.assertFalse(publication('"datePublished":"2026-08-01" "datePublished":"2025-01-01"'))
        self.assertFalse(safe('https://www.test.com@elsewhere.invalid/story','www.test.com'))
        self.assertFalse(safe('https://www.test.com/api/data','www.test.com'))

    def test_opponent_and_paragraph(self):
        body='Squadra — 12 lug 2026 3 MIN<p>Italia Mondiale Francia. Tim Smith è subentrato.</p>'
        def run(b=body,d='2026-07-12',o='France'):
            return italian_fixture(b,'Tim Smith','World Cup','Italy',o,d)
        self.assertTrue(run())
        self.assertFalse(run(d='2026-07-10'))
        self.assertFalse(run(o='Germany'))
        self.assertFalse(run(body.replace('Francia.','Francia.</p><p>')))
        self.assertFalse(run(body.replace('Smith è','Smith. Fox è')))

    def test_competition_and_subject(self):
        body="World Cup. Dan Smith, who played all 100 of Norton's minutes at the tournament. NORTON - GROUP A Norton 2-0 Peak. Dan Smith was ever-present. CITY - GROUP B City 0-0 West."
        def run(opp='Peak',name='Dan Smith',competition='World Cup'):
            return duty_statement(name,competition,'Norton',opp,'2026-07-12',body,'2026-07-20')
        self.assertTrue(run())
        self.assertFalse(run('West'))
        self.assertFalse(run(competition='Euros'))
        self.assertFalse(run(name='Other Smith'))

    def test_loan_and_return(self):
        club=dict(club_id=9,name='United',canonical_slug='united')
        start='2026-07-01'
        entry=dict(participantId=4,teamId=9,teamGender='male',team='United',hasUncertainData=False,startDate=start,endDate='2026-08-01')
        data=dict(id=4,careerHistory=dict(careerItems=dict(senior=dict(teamEntries=[entry]))),
                  transfers=[dict(transferDate=start,toClubId=9,onLoan=True)])
        self.assertTrue(movement(data,club,start)[0]['onLoan'])
        self.assertRaises(ValueError,movement,data,club,'2026-08-01')
        data['transfers'].append(dict(transferDate='2026-08-01',toClubId=9,onLoan=False))
        entry['startDate']='2026-08-01'
        entry['endDate']=None
        self.assertFalse(movement(data,club,'2026-08-01')[0]['onLoan'])
        data['careerHistory']['careerItems']['senior']['teamEntries'].append(dict(entry,teamId=7,team='City'))
        self.assertRaises(ValueError,movement,data,club,'2026-08-01')
