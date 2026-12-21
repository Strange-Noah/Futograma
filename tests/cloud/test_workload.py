import unittest
from squad_pipeline.workload import sources as s
from squad_pipeline.workload.resolve import decide


class ActorTest(unittest.TestCase):
    def test_partial(self):
        self.assertEqual(decide([s.actor("A", 3, "starters")]), ("STARTER", None, "unknown"))

    def test_conflict(self):
        a,b,c=[s.actor("A",1,"starters"),s.actor("B",2,"bench"),s.actor("C",3,"starters",minutes=90)]
        a["events"]=[("out",50)]
        b["events"]=[("in",51)]
        s.times([a,b,c],90)
        self.assertIsNone(decide([a])[1])
        self.assertIsNone(decide([b])[1])
        self.assertEqual(decide([c])[1],90)
