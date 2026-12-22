import unittest
from ops.cloud.phase3_ci_gate import verify


class ReviewedCI(unittest.TestCase):
    def setUp(self):
        self.env = dict(GITHUB_REPOSITORY='Strange-Noah/Futograma-data', GITHUB_REF='refs/heads/main',
                        GITHUB_EVENT_NAME='schedule')
        self.proof = dict(state='approved', sha='x', tree='y', python='3.14',
                          workflow='.github/workflows/ci.yml', run=20, conclusion='success')

    def test_expired_and_candidate(self):
        self.assertEqual(verify([], 'x','y',self.proof,self.env,'3.14'),(20,'reviewed-private-pin'))
        with self.assertRaisesRegex(ValueError,'SAME_COMMIT_CI_NOT_FOUND'):
            verify([], 'x','y',None,self.env,'3.14')

    def test_changed_or_revoked(self):
        for change in [dict(sha='z'),dict(tree='z'),dict(state='revoked'),dict(python='3.15'),
                       dict(run=None),dict(conclusion='failure')]:
            with self.assertRaises(ValueError):
                verify([], 'x','y',dict(self.proof,**change),self.env,'3.14')
        with self.assertRaises(ValueError):
            verify([], 'x','y',self.proof,dict(self.env,GITHUB_REF='refs/heads/test'),'3.14')

    def test_failure_wins(self):
        row = dict(id=21,head_sha='x',path=self.proof['workflow'],run_number=21,
                   event="push",head_branch="main",head_commit=dict(tree_id="y"),head_repository=dict(full_name='Strange-Noah/Futograma'),status='completed',conclusion='failure')
        with self.assertRaisesRegex(ValueError,'NOT_SUCCESSFUL'):
            verify([row], 'x','y',self.proof,self.env,'3.14')
        row['conclusion']='success'
        self.assertEqual(verify([row], 'x','y',self.proof,self.env,'3.14'),(21,'live'))

class PagesVisibility(unittest.TestCase):
    def test_unique_live_nonempty_artifact(self):
        from ops.cloud.pages_readiness import ready
        row = dict(name='github-pages',expired=False,size_in_bytes=4)
        self.assertFalse(ready([]))
        self.assertFalse(ready([dict(row,expired=True)]))
        self.assertTrue(ready([row]))
        with self.assertRaises(ValueError):
            ready([row,row])
