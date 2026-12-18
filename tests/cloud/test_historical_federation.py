import unittest
from ops.cloud import historical_national as nt


class TestDatedCareer(unittest.TestCase):
    def test_calendar_sequence(self):
        records=[['2024-12-12',None],['2025-01-15',1],['2025-04-30',None],['2025-07-01',2]]
        self.assertEqual(nt.bounded_caps(records,'2025-01-01','2025-07-01'),['2025-01-15'])
        for bad in [records[1:],records[:-1],records+records,[*records[:3],['2025-07-01',3]]]:
            self.assertRaises(ValueError,nt.bounded_caps,bad,'2025-01-01','2025-07-01')
