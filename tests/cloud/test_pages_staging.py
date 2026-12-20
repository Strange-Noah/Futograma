import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ops.cloud.build_pages import stage_data, verify_frontend


class StagingTest(unittest.TestCase):
    def test_verified_bytes_and_failed_gate(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / 'source'
            source.mkdir()
            from pages_samples import sample
            obj, pointer, browser = sample()
            manifest = json.dumps(obj).encode()
            (source / 'browser.json').write_bytes(browser)
            (source / 'manifest.json').write_bytes(manifest)
            (source / 'extra.json').write_bytes(b'{}')
            out = Path(tmp) / 'out'
            with self.assertRaisesRegex(ValueError, 'VERSION_MISMATCH:data_commit'):
                stage_data(source, out, pointer, 'wrong', 'code')
            self.assertFalse(out.exists())

            def verify(*args):
                receipt = verify_frontend(*args)
                for name in ['browser.json', 'manifest.json']:
                    (source / name).write_bytes(b'changed')
                return receipt

            with patch('ops.cloud.build_pages.verify_frontend', side_effect=verify):
                receipt = stage_data(source, out, pointer, 'b'*40, 'a'*40)
            self.assertEqual(receipt['sqlite_sha256'], 'd'*64)
            self.assertEqual((out / 'data/browser.json').read_bytes(), browser)
            self.assertEqual((out / 'data/manifest.json').read_bytes(), manifest)
            self.assertFalse((out / 'data/extra.json').exists())
