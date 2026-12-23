"""Local-only replay of synthetic cases skipped by the hosted test harness."""
import os
import re
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from squad_pipeline.core import ROOT
from ops.cloud.historical_local_state import safe


def main():
    root=ROOT.parent
    if (root.parent!=Path('/Users/strangenoah/Desktop/Futbol') or
            not root.name.startswith('.hist-local-') or ROOT.name!='code' or
            not re.fullmatch(r'HIST-\d{8}-\d{3}',safe(root,root/'.owner').read_text().strip()) or
            not root.name.startswith('.hist-local-'+safe(root,root/'.owner').read_text().strip()[5:]+'-') or
            os.getenv('GITHUB_ACTIONS') or safe(root,ROOT/'.cloud').exists()):
        raise RuntimeError('REQUIRE_CLEAN_LOCAL_TEST_CHECKOUT')
    sys.path.insert(0,str(ROOT/'tests/cloud'))
    import test_cloud, test_phase2, test_historical_snapshot_export
    from squad_pipeline.cloud import hosted_guard
    modules=(test_cloud,test_phase2,test_historical_snapshot_export)
    suite=unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromModule(m) for m in modules)
    # This fixture adapter lives only during the named synthetic tests. No runner
    # variables, production modes or remote services are enabled.
    with tempfile.TemporaryDirectory(dir=root/'tmp') as scratch:
        def fixture_only():
            if ROOT!=safe(root,root/'code') or not Path(scratch).is_dir():
                raise RuntimeError('TEST_SCOPE')
            return ROOT
        with (patch.object(hosted_guard,'require_hosted',fixture_only),
              patch.object(test_phase2,'require_hosted',fixture_only),
              patch.object(test_historical_snapshot_export,'require_hosted',fixture_only),
              patch('socket.create_connection',side_effect=AssertionError('NETWORK_IN_FIXTURE'))):
            result=unittest.TextTestRunner(verbosity=2).run(suite)
    for folder in ('tests-phase2','portable-tests','test-historical-export'):
        p=safe(ROOT,ROOT/'.cloud'/folder)
        if p.exists():
            p.rmdir()
    (ROOT/'.cloud').rmdir()
    if not result.wasSuccessful() or result.skipped or result.testsRun!=59:
        raise SystemExit(1)


if __name__=='__main__':
    main()
