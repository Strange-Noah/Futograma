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
            version = dict(code_commit='code', data_commit='head', data_version='v', sqlite_sha256='db')
            pointer = dict(current=dict(code_commit='code', database=dict(sha256='db'), version='v'))
            payload = dict(version=version, schema_version=3)
            browser = json.dumps(payload).encode()
            manifest = json.dumps(dict(payload, browser_sha256=hashlib.sha256(browser).hexdigest())).encode()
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
                receipt = stage_data(source, out, pointer, 'head', 'code')
            self.assertEqual(receipt['sqlite_sha256'], 'db')
            self.assertEqual((out / 'data/browser.json').read_bytes(), browser)
            self.assertEqual((out / 'data/manifest.json').read_bytes(), manifest)
            self.assertEqual((out / 'data/extra.json').read_bytes(), b'{}')

    def test_readback_checks_all_club_links(self):
        from ops.cloud.public_readback import check_site
        version = dict(code_commit="code", data_commit="head", data_version="v", sqlite_sha256="db")
        data = dict(version=version, schema_version=3,
                    clubs=[dict(club_id=i, players=[dict(player_id=i)]) for i in range(6)],
                    players={str(i): {} for i in range(6)})

        def verify():
            body = json.dumps(data).encode()
            manifest = dict(version=version, schema_version=3, acceptance_dataset=False,
                            browser_sha256=hashlib.sha256(body).hexdigest())
            return check_site(json.dumps(manifest).encode(), body)

        self.assertEqual(verify()["clubs"], 6)
        del data["players"]["2"]
        with self.assertRaisesRegex(ValueError, "TEAM_REFERENCES"):
            verify()
        data["clubs"].pop()
        with self.assertRaisesRegex(ValueError, "PUBLIC_SCOPE"):
            verify()
