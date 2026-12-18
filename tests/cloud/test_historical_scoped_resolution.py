from ops.cloud.historical_allocation import scoped_proof
import unittest


class TestResolution(unittest.TestCase):
    def test_incomplete_provider_can_have_one_verified_side(self):
        url='https://www.fotmob.com/match/57'
        token='f'*64
        req=dict(url=url,expected_ids=dict(match='57'),provider='FotMob',category='match')
        hint=dict(match='A',units=['one'],url=url,provider_match_id='57')
        task=dict(task_type='ACQUIRE_SOURCE',status='BLOCKED',entity=url,inputs=[req,[hint]],
                  result=dict(details=dict(parser='INCOMPLETE',outcome='FOUND')))
        child=dict(task_type='PARSE_EVIDENCE',task_id='proof',status='DONE',unit='one',
                   capture=dict(request=req,content_sha256=token),
                   result=dict(details=dict(reason='ROSTER_IDENTITIES_MATCH',source=token,match='A',
                                            missing=[],unexpected=[])))
        self.assertEqual(scoped_proof(task,[child]),['proof'])
        self.assertFalse(scoped_proof(task,[dict(child,status='CONFLICT')]))
        self.assertFalse(scoped_proof(task,[dict(child,capture=dict(request=req,content_sha256='a'*64))]))
        hint['units'].append('two')
        self.assertFalse(scoped_proof(task,[child]))
