"""Behavior at the boundary between observations, tasks and subsequent offers."""
from datetime import datetime,timezone
from types import SimpleNamespace
import sqlite3
import unittest
from squad_pipeline.workload import dump,gaps,repository,sources
from squad_pipeline.workload.offers import links,plan


class OrdinaryFeedback(unittest.TestCase):
    def test_distinct_keys_and_shared_document(self):
        k=dump(["CLUB","m",3,9007199254740993])
        def need(n):
            return dict(first_seen="2000",field="management",
                        affected=dump({k:[[n],0]}))
        inventory={"a":need(48),"b":need(48),"c":need(70)}
        jobs=plan(inventory,[("x","day","dir",["a","b"]),("x","sheet","dir",["a"]),
                             ("y","day","dir",["c"])])
        self.assertEqual([(u,j["impact"]) for u,j in jobs],[("y",70),("x",48)])
        self.assertEqual(set(jobs[1][1]["bindings"]),{"day","sheet"})

    def test_directory_requires_same_origin(self):
        u="https://club.test/sitemap.xml"
        raw='<loc>https://fake.test/file</loc><a href="/news/a"><a href="/api/m"><a href="//fake.test/b">'
        self.assertEqual(list(links(u,raw)),["https://club.test/news/a"])
        self.assertFalse(list(links(u,"")))

    def test_explicit_and_uncertain(self):
        self.assertTrue(sources.explicit_absence("J. Runner suspended","J. Runner",True))
        self.assertIsNone(sources.explicit_absence("Runner suspended","J. Runner",False))
        self.assertIsNone(sources.explicit_absence("Runner may miss out","J. Runner",True))
        self.assertIsNone(sources.explicit_absence("Runner is not suspended","J. Runner",True))

    def test_two_sides_one_match(self):
        sides=[]
        for team in (11,12):
            sides.append((team,{},{"m":"2000-01-01"},{},{},[],
                {"m":dict(targets=[dict(field="duration_or_event_sheet",player=None)],
                day="2000-01-01",duration=None,reds=None,difference=None,identity_review=[],starters=0)}))
        tasks=list(gaps.derive(sides,[]))
        self.assertEqual({tuple(obj[:3]) for obj,_,_ in tasks if obj[-1]=="duration_or_event_sheet"},
                         {("CLUB","m",11),("CLUB","m",12)})

    def test_route_retry_does_not_hide_alternative(self):
        with sqlite3.connect(":memory:") as db:
            db.executescript(repository.DDL+gaps.DDL)
            at=datetime(2000,1,1,tzinfo=timezone.utc)
            s=SimpleNamespace(stamp=at.isoformat(),until=at)
            t=[("task","proof",s.stamp)]
            gaps.attempted(db,s,t,"one")
            gaps.attempted(db,s,t,"one")
            self.assertEqual(list(db.execute("select id,url,dependency from wl_path_retry")),[("task","one","proof")])
            self.assertFalse(list(db.execute("select * from wl_retry")))
            gaps.attempted(db,s,[("task","new",s.stamp)],"one")
            self.assertEqual(db.execute("select dependency from wl_path_retry").fetchone()[0],"new")

    def test_retained_inventory_independent_of_unrelated_catalogues(self):
        from squad_pipeline.workload.offers import retained_ready
        self.assertFalse(retained_ready(set()))
        self.assertTrue(retained_ready({"https://www.inter.it/sitemap.xml"}))
