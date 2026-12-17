"""Synthetic only. Keys live for this test class in a disposable directory."""
from dataclasses import replace
from hashlib import sha1, sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from ops.cloud import controlled_release as gate


def blob(data):
    return ("100644", "blob", sha1(b"blob %d\0" % len(data) + data).hexdigest())


class ReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.key = Path(temp.name) / "test"
        cls.trust = Path(temp.name) / "signers"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(cls.key)], check=True)
        cls.trust.write_bytes(b"release-owner " + cls.key.with_suffix(".pub").read_bytes())
        cls.digest = sha256(cls.trust.read_bytes()).hexdigest()

    def setUp(self):
        self.req = dict(schema=gate.NAMESPACE, repo=gate.REPO, ref=gate.CONTROL, before="a"*40,
                        operation="promote", issued=100, expires=200, production="c"*40,
                        base_sqlite="1"*64, source="acceptance/verified", source_head="d"*40,
                        sqlite="2"*64, software="e"*40, tree="f"*40, ci=123, pages_code="e"*40,
                        site_before="4"*40, active_before="5"*40)
        self.event = gate.Push(gate.REPO, gate.CONTROL, "push", 1, "a"*40, "b"*40,
                               "b"*40, ("a"*40,), False, False, False)
        self.old = dict(code_commit="3"*40, database=dict(sha256="1"*64))
        self.new = dict(code_commit="e"*40, database=dict(sha256="2"*64),
                        parent_head="c"*40, version="fixture")
        self.base = dict(generation=9, current=self.old, previous=self.new)
        self.pub = dict(generation=10, current=self.new, previous=self.old)
        self.run = dict(head_sha="e"*40, path=".github/workflows/ci.yml",
                        head_repository=dict(full_name="Strange-Noah/Futograma"),
                        status="completed", conclusion="success", id=123, run_number=1)
        self.context = dict(consumed=set(), event=self.event, before_tree={}, now=101, production=("c"*40, self.base),
                            source=("d"*40, self.pub), site_head="4"*40, active_head="5"*40,
                            software="e"*40, tree="f"*40, ci_response=dict(workflow_runs=[self.run], total_count=1))
        self.raw = gate.canonical(self.req)
        self.sig = self.sign(self.raw)

    def sign(self, data, namespace=gate.NAMESPACE):
        return subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(self.key), "-n", namespace],
                              input=data, capture_output=True, check=True).stdout

    def run_plan(self, raw=None, signature=None, **overrides):
        data = self.raw if raw is None else raw
        sig = self.sig if signature is None else signature
        kwargs = dict(self.context, after_tree={gate.REQUEST: blob(data), gate.SIGNATURE: blob(sig)})
        kwargs.update(overrides)
        return gate.plan(data, sig, self.trust, self.digest, **kwargs)

    def test_promote(self):
        args = self.run_plan()
        self.assertEqual(args[:5], ("python", "-m", "ops.cloud.release_ops", "--operation", "promote"))
        self.assertEqual(args[-1], self.req["sqlite"])

    def test_rollback_and_site(self):
        for op in ("rollback", "site"):
            override = dict(operation=op, source="main", source_head=self.req["production"])
            if op == "site":
                override.update(sqlite="1"*64, software="3"*40, pages_code="3"*40)
                self.context["software"] = self.run["head_sha"] = "3"*40
            data = gate.canonical(dict(self.req, **override))
            result = self.run_plan(data, self.sign(data), source=self.context["production"])
            if op == "site":
                self.assertIsNone(result)
            else:
                self.assertEqual(result[4], "rollback")

    def test_independent_authority(self):
        for raw, sig in [(self.raw, b""), (self.raw, b"PROMOTE_REVIEWED_PHASE3"),
                         (self.raw, self.sign(self.raw, "other")),
                         (gate.canonical(dict(self.req, expires=210)), self.sig)]:
            with self.assertRaises(ValueError):
                self.run_plan(raw, sig)
        with self.assertRaises(ValueError):
            gate.verify_signed(self.raw, self.sig, self.trust, "0"*64)

    def test_no_implicit_inputs(self):
        for edit in [dict(ci=True), dict(repo="other"), dict(ref="refs/heads/main"),
                     dict(source="acceptance/../main"), dict(operation="update"), dict(approval=True),
                     dict(expires=4000), dict(pages_code="2"*40), dict(source_head="d"*7)]:
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                gate.parse(gate.canonical(dict(self.req, **edit)))
        with self.assertRaises(ValueError):
            gate.parse(b'{"ci":123,' + self.raw[1:])

    def test_event_ancestry(self):
        for edit in [dict(event="schedule"), dict(ref="refs/heads/main"), dict(attempt=2),
                     dict(forced=True), dict(created=True), dict(deleted=True),
                     dict(parents=("a"*40, "9"*40)), dict(live_control="9"*40),
                     dict(before="9"*40, parents=("9"*40,))]:
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                self.run_plan(event=replace(self.event, **edit))

    def test_tree_controls(self):
        for edit in [{".github/workflows/release.yml": blob(b"other")},
                     {gate.REQUEST: blob(b"other")}, {gate.SIGNATURE: ("120000", *blob(self.sig)[1:])}]:
            with self.assertRaises(ValueError):
                self.run_plan(after_tree={gate.REQUEST: blob(self.raw), gate.SIGNATURE: blob(self.sig), **edit})

    def test_changed_inputs(self):
        for change in [dict(now=99), dict(now=200), dict(site_head="7"*40), dict(active_head="9"*40),
                       dict(production=("1"*40, self.base)), dict(source=("8"*40, self.pub)),
                       dict(source=("d"*40, dict(self.pub, previous=None))), dict(tree="2"*40)]:
            with self.assertRaises(ValueError):
                self.run_plan(**change)

    def test_ci_history(self):
        for run in [dict(id=124), dict(conclusion="failure"), dict(head_sha="9"*40),
                    dict(status="in_progress"), dict(path=".github/workflows/other.yml")]:
            with self.assertRaises(ValueError):
                self.run_plan(ci_response=dict(workflow_runs=[dict(self.run, **run)], total_count=1))
        with self.assertRaises(ValueError):
            self.run_plan(ci_response=dict(workflow_runs=[self.run], total_count=2))

    def test_activation_and_new_daily_snapshot(self):
        activation = ("6"*40, self.pub, ("c"*40,), self.base)
        version = dict(data_commit="7"*40, data_version="daily", sqlite_sha256="8"*64, code_commit="e"*40)
        browser = gate.canonical(dict(version=version, schema_version=3))
        current = dict(version="daily", database=dict(sha256="8"*64), code_commit="e"*40)
        kwargs = dict(activation=activation, pointer_head="7"*40, pointer=dict(current=current),
                      manifest=dict(version=version, browser_sha256=sha256(browser).hexdigest(), schema_version=3),
                      browser=browser, is_ancestor=lambda a, b: (a, b) == ("6"*40, "7"*40))
        def pin(**edits):
            return gate.pages_pin(self.raw, self.sig, self.trust, self.digest, **{**kwargs, **edits})
        self.assertEqual(pin(), self.req["pages_code"])
        for edit in [dict(browser=b"{}"), dict(is_ancestor=lambda a, b: False),
                     dict(activation=("6"*40, dict(self.pub, previous=None), ("c"*40,), self.base)),
                     dict(pointer=dict(current=dict(current, code_commit="f"*40)))]:
            with self.assertRaises(ValueError):
                pin(**edit)

    def test_control_commit_from_git_objects(self):
        with TemporaryDirectory() as root:
            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", root, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                     "-c", "commit.gpgsign=false", *args], text=True).strip()
            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "trusted fixture")
            before = git("rev-parse", "HEAD")
            data = gate.canonical(dict(self.req, before=before))
            (Path(root) / "release").mkdir()
            (Path(root) / gate.REQUEST).write_bytes(data)
            (Path(root) / gate.SIGNATURE).write_bytes(self.sign(data))
            git("add", "release")
            git("commit", "-qm", "review")
            event = dict(repository=dict(full_name=gate.REPO), ref=gate.CONTROL, before=before,
                         created=False, deleted=False, forced=False)

            def read():
                head = git("rev-parse", "HEAD")
                return gate.read_control_objects(Path(root), dict(event, after=head),
                                                 event_name="push", attempt=1, runner_sha=head, live_control=head)
            raw, sig, facts = read()
            self.assertEqual(self.run_plan(raw, sig, **facts)[4], "promote")
            (Path(root) / "unexpected").write_text("extra file")
            git("add", "unexpected")
            git("commit", "--amend", "-qm", "different tree")
            with self.assertRaisesRegex(ValueError, "request-only"):
                read()

    def test_offline_publication_roundtrip(self):
        """Same release CLI and storage checks. No real approval, token or remote."""
        import os
        import shutil
        import sqlite3
        import sys
        from unittest.mock import patch
        from fixtures import database
        from ops.cloud import release_ops
        from squad_pipeline.cloud.storage import LocalStore, StaleWriter
        from squad_pipeline.cloud.quality import sha, pack
        from squad_pipeline.cloud.hosted_guard import require_hosted

        class FixtureStore(LocalStore):
            def head(self):
                digest, obj = super().head()
                # Fixture IDs use git blob syntax in place of remote commit IDs.
                return (blob((self.root / "current.json").read_bytes())[2] if digest else None, obj)

        try:
            workspace = require_hosted()
        except RuntimeError as e:
            self.skipTest(str(e))
        (workspace / ".cloud").mkdir(exist_ok=True)
        with TemporaryDirectory(dir=workspace / ".cloud") as temp:
            root = Path(temp)
            prod = FixtureStore(root / "production")
            code, tree = subprocess.check_output(["git", "rev-parse", "HEAD", "HEAD^{tree}"], text=True).split()
            first, second = root / "v1.sqlite", root / "v2.sqlite"
            database(first)
            pack(first, root / "v1.gz")
            original = prod.publish(first, root / "v1.gz", None, code)
            shutil.copytree(prod.root, root / "source")
            source = FixtureStore(root / "source")
            shutil.copyfile(first, second)
            with sqlite3.connect(second) as db:
                db.execute("CREATE TABLE rehearsal_marker(id INTEGER PRIMARY KEY)")
            pack(second, root / "v2.gz")
            selected = source.publish(second, root / "v2.gz", original[0], code)
            self.run["head_sha"] = code

            def perform(action, base, target, version, before, after):
                self.run["head_sha"] = version
                request = dict(self.req, operation=action, before=before, production=base[0],
                               base_sqlite=base[1]["current"]["database"]["sha256"],
                               source="main" if action == "rollback" else self.req["source"],
                               source_head=target[0], sqlite=sha(first if action == "rollback" else second),
                               software=version, pages_code=version, tree=tree)
                raw = gate.canonical(request)
                sig = self.sign(raw)
                event = replace(self.event, before=before, after=after, live_control=after, parents=(before,))
                args = self.run_plan(raw, sig, event=event, production=base, source=target,
                                     software=version, tree=tree)
                with self.assertRaisesRegex(ValueError, "already claimed"):
                    self.run_plan(raw, sig, event=event, production=base, source=target,
                                  software=version, tree=tree, consumed={sha256(raw).hexdigest()})
                stores = {"main": prod, self.req["source"]: source}
                env = dict(GITHUB_TOKEN="offline-test-only", GITHUB_RUN_ID=action,
                           FUTOGRAMA_APPROVED_CODE_SHA=code, FUTOGRAMA_RELEASE_APPROVAL=action.upper()+"_REVIEWED_PHASE3")
                with patch.object(release_ops, "GitHubStore", side_effect=lambda repo, token, ref: stores[ref]), \
                     patch.object(release_ops, "ROOT", root), patch.dict(os.environ, env), \
                     patch.object(sys, "argv", ["release_ops", *args[3:]]):
                    release_ops.main()
                result = prod.head()
                gate.verify_transition(request, base[1], result, (base[0],))
                return result, raw, sig

            published, raw, sig = perform("promote", original, selected, code, "a"*40, "b"*40)
            pin = dict(version=published[1]["current"]["version"], head=published[0])
            version = dict(code_commit=code, data_commit=pin["head"], data_version=pin["version"],
                           sqlite_sha256=sha(second))
            browser = gate.canonical(dict(version=version, schema_version=3))
            manifest = dict(version=version, schema_version=3, browser_sha256=sha256(browser).hexdigest())
            activation = (*published, (original[0],), original[1])
            values = dict(pointer_head=pin["head"], pointer=published[1], manifest=manifest, browser=browser,
                          activation=activation, is_ancestor=lambda x,y: x == y)
            self.assertEqual(gate.pages_pin(raw, sig, self.trust, self.digest, **values), code)
            import json
            bundle = dict(request=json.loads(raw), signature=sig.decode("ascii"), activated=published[0])
            history = {published[0]: (published[1], (original[0],)), original[0]: (original[1], ())}
            def resolve(record, transport=None):
                return gate.read_active(gate.canonical(record), self.trust, self.digest, pointer_head=published[0],
                                        pointer=published[1], load_snapshot=history.__getitem__,
                                        is_ancestor=lambda x,y: x == y, transport=transport)
            self.assertEqual(resolve(bundle), code)
            self.assertEqual(resolve(bundle, (manifest, browser)), code)
            with self.assertRaises(ValueError):
                resolve(dict(bundle, activated=original[0]))
            with self.assertRaises(ValueError):
                resolve(bundle, (manifest, b"{}"))
            with self.assertRaises(StaleWriter):
                prod.publish(second, root / "v2.gz", original[0], code)
            self.assertEqual(prod.head(), published)
            restored, _, _ = perform("rollback", published, published, code, "b"*40, "c"*40)
            prod.restore(root / "readback")
            self.assertEqual(sha(root / "readback"), sha(first))
            self.assertEqual(restored[1]["previous"], published[1]["current"])
