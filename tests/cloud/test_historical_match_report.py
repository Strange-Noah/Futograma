import unittest
from ops.cloud.historical_match_report import ledger, Hold, read_side


class MatchReport(unittest.TestCase):
    def setUp(self):
        self.match=dict(local_date='2025-02-01',result='2 - 0')
        self.cells=[(24,104,15,'Full Time Report'),(182,119,15,'Saturday 01 February 2025'),
                    (24,218,45,'2'),(547,218,45,'0'),(288,682,15,"90'"),(160,752,7.5,'Substitution'),
                    (282,371,7.5,"38'"),(195,368,7.5,'12 Incoming'),(195,375,7.5,'5 Player5')]
        self.icons=[(145,755,13,'/S'),(268,374,11,'/S'),(259,376,9,'/Pair')]
        self.roster={}
        for i in range(1,13):
            label='Incoming' if i==12 else 'Player'+str(i)
            self.roster[str(i)]=dict(role='starters' if i<=11 else 'bench',source_name=label)
            self.cells.extend([(36,221+i*10,8.2,str(i)),(56,221+i*10,8.2,label)])

    def parse(self):
        return ledger(self.cells,self.icons,'home',self.match,self.roster)

    def test_pair(self):
        self.assertEqual(self.parse(),[dict(type='sub',provider_key='12',out_key='5',clock=dict(base=38,added=0))])

    def test_missing_symbol_or_wrong_party(self):
        self.roster['5']['source_name']='Other person'
        with self.assertRaises(Hold):
            self.parse()
        self.setUp()
        self.icons.pop()
        with self.assertRaises(Hold):
            self.parse()

    def test_dismissal_or_score_mismatch(self):
        self.cells.append((271,420,7.8,'R'))
        with self.assertRaises(Hold):
            self.parse()
        self.cells.pop()
        self.match['result']='0 - 2'
        with self.assertRaises(Hold):
            self.parse()

    def test_digest(self):
        with self.assertRaisesRegex(ValueError,'DIGEST_CONFLICT'):
            read_side(None,'','',dict(report_sha256='a'*64),b'corrupt')

    def test_only_exact_starter_dismissal_counts(self):
        self.cells.extend([(270,413,7.8,'R'),(216,413,7.5,'7 Player7'),(282,413,7.5,"44'")])
        self.assertEqual(self.parse()[-1],dict(type='red',provider_key='7',clock=dict(base=44,added=0)))
        self.cells[-2]=(216,413,7.5,'5 Player5')
        with self.assertRaises(Hold):
            self.parse()
