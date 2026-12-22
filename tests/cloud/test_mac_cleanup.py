import unittest,os
from pathlib import Path
from ops.cloud import mac_cleanup as c

class CleanupScope(unittest.TestCase):
    def test_no_other_tree(self):
        for path in (c.ROOT,c.ROOT/'.cloud',c.ROOT/'.cloud/cur-20261223-001-other',
                     c.OLD/'..'/'cur-20261223-001'):
            with self.assertRaises(ValueError):c.safe(path)

    def test_refuse_missing_destination(self):
        with self.assertRaises((FileNotFoundError,ValueError)):
            c.safe(c.NEW/'missing'/'must-not-create')
