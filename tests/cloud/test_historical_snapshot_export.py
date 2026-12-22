import unittest,sqlite3,json,tempfile
from pathlib import Path
from fixtures import database
from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import inspect
from squad_pipeline.live_ingest import connect
from squad_pipeline.managed_roster import migrate as management_migrate
from squad_pipeline.international_store import migrate
from squad_pipeline.cloud.all_match_export import export_all_matches
class HistoricalSnapshotExportTests(unittest.TestCase):
 def test_old_snapshot_without_retry_queue_exports_readonly(self):
  try:require_hosted()
  except RuntimeError as e:raise unittest.SkipTest(str(e))
  folder=ROOT/'.cloud/test-historical-export';folder.mkdir(parents=True,exist_ok=True)
  with tempfile.TemporaryDirectory(dir=folder) as directory:
   path=Path(directory)/'fixture.sqlite';database(path);db=connect(path);management_migrate(db);db.execute('DROP TABLE match_retry_queue');db.commit();migrate(db);db.close();before=inspect(path);pointer=dict(current=dict(database=before,version='synthetic-only',code_commit='a'*40));out=Path(directory)/'site';manifest=export_all_matches(path,out,'b'*40,pointer,'2026-10-29',True);data=json.loads((out/'data/browser.json').read_text());self.assertEqual(data['club_retry_queue_status'],'NOT_INITIALIZED;NO_COMPLETENESS_CLAIM');self.assertEqual(before['sha256'],inspect(path)['sha256']);self.assertEqual(manifest['schema_version'],3)

class IndependentProjection(unittest.TestCase):
    def test_no_partial_result(self):
        from ops.cloud.historical_promotion import install_local
        from squad_pipeline.international_store import digest
        from unittest.mock import patch
        key='1:2024/25-H1'
        matrix=dict(units=[dict(club_id=1,unit='2024/25-H1',source_ready=True,data_accepted=False)])
        def attempt(previous,expected):
            return install_local(matrix,previous,key,{},None,{},dict(unit=key),None,None,expected=expected)
        with self.assertRaisesRegex(ValueError,'STALE_PARENT'):
            attempt({},'stale')
        old={key:{'sha256':'old'}}
        with self.assertRaisesRegex(ValueError,'FROZEN_CHANGED'):
            attempt(old,digest([matrix,old]))
        with patch('ops.cloud.historical_promotion.build_local',side_effect=OSError),self.assertRaises(OSError):
            attempt({},digest([matrix,{}]))
        self.assertFalse(matrix['units'][0]['data_accepted'])
