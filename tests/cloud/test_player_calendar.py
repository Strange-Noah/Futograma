"""Regression tests for the private calendar and the exclusive production commit."""
import json
import unittest

from squad_pipeline.workload.authority import GitAuthority, LEDGER
from squad_pipeline.workload.calendar_status import OUT, project
from squad_pipeline.workload.calendar_delivery import DATABASE, MANIFEST, blob

LABELS = {s:s for s in ("STARTER", "UNUSED_SUBSTITUTE", "UNKNOWN", "APPEARED",
                        OUT, "INJURY", "INJURY_INFERRED", "SUSPENSION")}


def row(day, role=OUT, domain="C"):
    return dict(match_id=str(day),match_day=f"2000-01-{day:02}",kickoff=None,player_key="1",
                domain=domain,role_code=role,scope="managed",minutes=0 if role==OUT else None,
                reason_code="UNKNOWN",reason_basis="UNSPECIFIED")


def event(day, code="INJURY"):
    return dict(evidence_id=day,anchor_day=row(day)["match_day"],player_key="1",
                match_id=str(day),code=code,evidence_type="DATABASE")


class CalendarTests(unittest.TestCase):
    def test_next_selection_crosses_units_and_excludes_return(self):
        rows=[row(1),row(3),row(5,"UNUSED_SUBSTITUTE","N"),row(6)]
        spans=project(rows,[event(1)],LABELS)
        self.assertEqual([x["status_code"] for x in rows],
                         ["INJURY","INJURY_INFERRED","UNUSED_SUBSTITUTE",OUT])
        self.assertEqual(spans[0]["return_match"],"5")
        original=json.dumps(rows)
        self.assertEqual(spans,project(rows,[event(1)],LABELS))
        self.assertEqual(json.dumps(rows),original)

    def test_open_is_not_a_confirmed_injury(self):
        rows=[row(1),row(2),row(3),row(4)]
        project(rows,[event(1),event(3)],LABELS)
        self.assertEqual([r["reason_status"] for r in rows],["DIRECT","INFERRED","DIRECT","OPEN"])
        self.assertEqual(rows[-1]["inferred_injury"],0)

    def test_conflict_suspension_and_unmanaged_are_excluded(self):
        rows=[row(x) for x in range(1,6)]+[row(6,"STARTER")]
        rows[3]["scope"]="pending"
        rows[4]["domain"]="N"
        project(rows,[event(1),event(2,"SUSPENSION"),event(3),event(3,"SUSPENSION")],LABELS)
        self.assertEqual(rows[1]["suspended"],1)
        self.assertEqual(rows[2]["reason_basis"],"CONFLICT")
        self.assertFalse(any(r["inferred_injury"] for r in rows))

    def test_unknown_selection_and_unknown_start(self):
        rows=[row(1,"UNKNOWN"),row(2,"APPEARED")]
        project(rows,[],LABELS)
        self.assertIsNone(rows[0]["in_matchday_squad"])
        self.assertIsNone(rows[0]["played"])
        self.assertIsNone(rows[1]["started"])
        self.assertEqual(rows[1]["played"],1)

    def test_bench_revision_overrides_prior_absence(self):
        rows=[row(1),row(2)]
        project(rows,[event(1)],LABELS)
        rows[0]["role_code"]="UNUSED_SUBSTITUTE"
        self.assertFalse(project(rows,[event(1)],LABELS))
        self.assertEqual(rows[0]["reason_status"],"NOT_APPLICABLE")
        self.assertEqual(rows[1]["reason_status"],"UNSPECIFIED")


class Store:
    base="/repos/test"
    repository="Strange-Noah/Futograma-data"
    ref="main"

    def __init__(self):
        self.refs=[]
        self.staged={DATABASE:"a"*40,MANIFEST:"b"*40}

    def api(self,verb,path,obj=None):
        if verb=="GET":
            if "/contents/" in path:
                return {"sha":self.staged[path.split("/contents/")[1].split("?")[0]]}
            if "/git/blobs/" in path:
                return dict(sha="a"*40,content="YQ==",size=2)
            return {"tree":{"sha":"parent-tree"}}
        if path.endswith("/git/trees"):
            self.paths={r["path"] for r in obj["tree"]}
            return {"sha":"tree"}
        if path.endswith("/git/commits"):
            self.parents=obj["parents"]
            return {"sha":"next"}
        if verb=="PATCH":
            self.refs.append(obj)
            return {}
        raise AssertionError(verb)


class CommitTests(unittest.TestCase):
    def test_single_tree_with_and_without_new_generation(self):
        for child in (None,{"generation":2}):
            store=Store()
            GitAuthority(store).swap("head",{},child,calendar=store.staged)
            self.assertEqual(store.paths,{LEDGER,DATABASE,MANIFEST}|({"current.json"} if child else set()))
            self.assertEqual(store.parents,["head"])
            self.assertEqual(store.refs,[{"sha":"next","force":False}])

    def test_no_publication_without_complete_readback(self):
        store=Store()
        for calendar in (None,{DATABASE:"a"*40},dict(store.staged,**{DATABASE:"c"*40})):
            with self.assertRaises(ValueError):
                GitAuthority(store).swap("head",{},{"generation":2},calendar=calendar)
        self.assertFalse(store.refs)
        with self.assertRaises(ValueError):
            blob(store,"a"*40)
