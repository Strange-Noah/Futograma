import hashlib
import json
import unittest
from pages_samples import sample
from squad_pipeline.cloud.release_gate import verify_frontend


class Interface(unittest.TestCase):
    def test_separate_release_axes(self):
        for app,ui in [('a','a'), ('c','a'), ('a','c')]:
            m,p,b=sample(app*40)
            proof=verify_frontend(m,p,'b'*40,ui*40,b)
            self.assertEqual(proof['export_code_commit'],app*40)
            self.assertEqual(proof['frontend_commit'],ui*40)
            self.assertEqual(proof['windows'],36)
            for k in m['version']:
                changed=dict(m,version={**m['version'],k:'x'})
                with self.assertRaisesRegex(ValueError,'VERSION_MISMATCH'):
                    verify_frontend(changed,p,'b'*40,ui*40,b)

    def test_rehashed_invalid_data(self):
        for change in (
            lambda d,r:d.update(schema_version=4),lambda d,r:d['clubs'].pop(),
            lambda d,r:d['players'].pop('2'),lambda d,r:d['clubs'][0].update(managed_count=True),
            lambda d,r:r.update(minutes=None),lambda d,r:r.update(minutes=True),
            lambda d,r:r.update(minutes=-1),lambda d,r:r.update(minutes=121),
            lambda d,r:r.update(participation_status='UNUSED_SUBSTITUTE'),
            lambda d,r:r.update(minutes=0,minute_state='CONFIRMED_ZERO'),
            lambda d,r:r.update(match_id='other'),lambda d,r:r.update(home_score=5),
            lambda d,r:r.update(club_id=None),lambda d,r:r.update(date='2026-10-02'),
            lambda d,r:r.update(pending=True),lambda d,r:r.pop('team_level'),
            lambda d,r:d.update(rolling_windows={}),lambda d,r:d['records']['1'].append(r)):
            m,p,b=sample()
            data=json.loads(b)
            change(data,data['records']['1'][0])
            raw=json.dumps(data).encode()
            m['browser_sha256']=hashlib.sha256(raw).hexdigest()
            with self.assertRaises(ValueError):
                verify_frontend(m,p,'b'*40,'c'*40,raw)

    def test_zero_unknown_distinct(self):
        m,p,b=sample()
        data=json.loads(b)
        outputs=[]
        for state,value in [('CONFIRMED_ZERO',0),('UNKNOWN',None)]:
            data['records']['1'][0].update(participation_status='SUBSTITUTE_USED',minutes=value,minute_state=state)
            raw=json.dumps(data).encode()
            m['browser_sha256']=hashlib.sha256(raw).hexdigest()
            outputs.append(verify_frontend(m,p,'b'*40,'a'*40,raw)['window_sha256'])
        self.assertNotEqual(*outputs)
