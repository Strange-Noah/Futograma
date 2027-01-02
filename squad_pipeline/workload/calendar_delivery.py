"""One private read model. Refresh it against the same parent as the production ledger."""
import base64
from contextlib import closing
from datetime import date
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3

from .calendar_current import current
from .calendar_status import compact, identity, project
from ..cloud.quality import sha

DATABASE = "database/Futograma.sqlite.gz"
MANIFEST = "database/manifest.json"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read_rows(db, sql):
    return [dict(r) for r in db.execute(sql)]


def insert(db, table, rows):
    cols = [r[1] for r in db.execute("PRAGMA table_info("+table+")")]
    db.executemany("INSERT INTO "+table+" VALUES ("+",".join("?" for _ in cols)+")",
                   ([r.get(k) for k in cols] for r in map(dict, rows)))


def replace_current(db, source, pending, sheets):
    destinations = dict(en_players="en_player_id_map",en_workload="source_workload",
                        en_matchday_squad="source_matchday_squad",en_appearances="source_appearances")
    db.execute("DELETE FROM en_squad_evidence WHERE match_id IN (SELECT match_id FROM en_fixtures WHERE dataset='current' AND domain='C')")
    insert(db,"en_squad_evidence",sheets)
    for view in ("en_players","en_fixtures","en_appearances","en_workload","en_management",
                 "en_eligibility","en_matchday_squad","en_participation"):
        table = destinations.get(view,view)
        db.execute("DELETE FROM "+table+" WHERE dataset='current'")
        insert(db,table,(dict(r,dataset="current") for r in source.execute("SELECT * FROM "+view)))
    db.execute("DELETE FROM en_scope_review WHERE dataset='current'")
    insert(db,"en_scope_review",pending)
    db.execute("DELETE FROM en_players")
    db.execute("""INSERT INTO en_players SELECT player_key,player_name FROM en_player_id_map
                  GROUP BY player_key HAVING count(distinct player_name)=1""")
    if db.execute("""SELECT player_key FROM en_player_id_map EXCEPT SELECT player_key FROM en_players""").fetchone():
        raise ValueError("calendar_player_alias_conflict")
    db.execute("DELETE FROM en_teams")
    db.execute("""INSERT INTO en_teams SELECT domain,match_type,home_level,home_team FROM en_fixtures
                  UNION SELECT domain,match_type,away_level,away_team FROM en_fixtures""")
    db.execute("DELETE FROM source_national_fixtures_without_rows")
    insert(db,"source_national_fixtures_without_rows",source.execute(
        "SELECT * FROM en_fixtures f WHERE domain='N' AND NOT EXISTS "
        "(SELECT 1 FROM international_appearances a WHERE a.match_id=f.match_id)"))


def check(db):
    from .calendar_keeper import check_keepers
    from .calendar_half import check_halves
    check_keepers(db)
    check_halves(db)
    if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok" or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("calendar_integrity")
    tests = {
        "role": """SELECT 1 FROM en_player_calendar WHERE role_code IS NULL OR status_code IS NULL
            OR (in_matchday_squad=1 AND status_code<>role_code)
            OR (played=0 AND minutes IS NOT 0)
            OR (in_matchday_squad=1 AND (suspended OR inferred_injury))
            OR (role_code='NOT_IN_MATCHDAY_SQUAD' AND (in_matchday_squad IS NOT 0 OR played IS NOT 0))
            OR (role_code IN ('STARTER','SUBSTITUTE_USED','APPEARED','PLAYED_ROLE_UNKNOWN') AND played IS NOT 1)
            OR (role_code='UNUSED_SUBSTITUTE' AND (in_matchday_squad IS NOT 1 OR played IS NOT 0))
            OR (role_code='UNKNOWN' AND (minutes IS NOT NULL OR played IS NOT NULL))
            OR (suspended AND injury_period!='NONE')
            OR (inferred_injury AND (role_code!='NOT_IN_MATCHDAY_SQUAD' OR scope!='managed'
                OR match_day<injury_start_anchor OR match_day>=return_exclusive))""",
        "workload": """SELECT 1 FROM en_workload w LEFT JOIN en_player_calendar c USING(domain,match_id,player_key)
            WHERE c.player_key IS NULL OR c.in_workload!=1 OR c.source_minutes IS NOT w.minutes
            OR c.source_role_code IS NOT w.role_code""",
        "interval": """SELECT 1 FROM en_injury_intervals e WHERE end_exclusive IS NOT
            (SELECT min(d) FROM (
                SELECT player_key,match_day d FROM en_player_calendar WHERE in_matchday_squad=1
                OR (reason_code='DEVELOPMENT_SQUAD' AND reason_basis='PARALLEL_SHEET')
                UNION ALL SELECT player_key,anchor_day FROM en_calendar_evidence
                WHERE evidence_type='EXTERNAL_SELECTION') s
             WHERE s.player_key=e.player_key AND s.d>e.start_anchor)""",
        "evidence": """SELECT 1 FROM en_player_calendar c,json_each(c.evidence_ids) j
            LEFT JOIN en_calendar_evidence e ON j.value=e.evidence_id
            WHERE e.player_key IS NOT c.player_key""",
        "missing_source": """SELECT 1 FROM en_player_calendar c WHERE c.reason_status='DIRECT'
            AND json_array_length(c.evidence_ids)=0""",
        "sheet": """SELECT 1 FROM en_player_calendar WHERE domain='C' GROUP BY match_id,club_id
            HAVING sum(started)>11 OR (sum(started)!=11 AND max(appearance_basis='COMPLETE_TEAM_SHEET'))""",
        "names": """SELECT 1 FROM en_fixtures WHERE home_team IS NULL OR away_team IS NULL OR
            competition_name IS NULL OR competition_name LIKE '%Under-%'""",
        "sum": """SELECT 1 WHERE (SELECT count(*) FROM en_workload) != (SELECT count(*) FROM en_workload_calendar)
            OR (SELECT count(*) FROM en_appearances) != (SELECT sum(observations) FROM en_player_calendar)"""
    }
    for name,sql in tests.items():
        if db.execute(sql).fetchone():
            raise ValueError("calendar_"+name)
    return dict(db.execute("SELECT status_code,count(*) FROM en_player_calendar GROUP BY status_code"))


def refresh(db, source, pointer, as_of, parent):
    """The raw tables keep all original rows. Only the calendar carries reviewed exceptions."""
    date.fromisoformat(as_of)
    if source.execute("SELECT 1 FROM en_unmapped LIMIT 1").fetchone():
        raise ValueError("calendar_missing_translation")
    if dict(source.execute("SELECT * FROM en_clubs")) != dict(db.execute("SELECT * FROM en_clubs")):
        raise ValueError("calendar_club_scope_changed")
    history, old = [], {}
    for row in read_rows(db,"SELECT * FROM en_player_calendar"):
        if row["dataset"] == "history":
            history.append(row)
        else:
            old[identity(row)] = row
    sheets = {(r["club_id"],r["match_id"]):dict(r) for r in db.execute("SELECT * FROM en_squad_evidence")}
    events = read_rows(db,"SELECT * FROM en_calendar_evidence ORDER BY evidence_id")
    active,pending,proofs = current(source,old,sheets,events)
    rows = history+active
    labels = dict(db.execute("SELECT * FROM en_calendar_labels"))
    from .calendar_review import review_sheets, protect
    with db:
        db.execute("DELETE FROM en_player_calendar")
        replace_current(db,source,pending,proofs)
        review_sheets(db,rows)
        protect(old,rows)
        spans = project(rows,events,labels)
        for table,batch in [("en_calendar_evidence",events),("en_injury_intervals",spans),
                            ("en_player_calendar",rows)]:
            db.execute("DELETE FROM "+table)
            insert(db,table,batch)
        meta = pointer["current"]
        db.execute("""UPDATE inputs SET current=?,generation=?,version=?,current_sha256=?,application=?,as_of=?""",
                   (parent,str(pointer["generation"]),meta["version"],meta["database"]["sha256"],meta["code_commit"],as_of))
        from .calendar_keeper import apply_keepers
        from .calendar_roles import apply_roles, check_cuts
        from .calendar_half import apply_halves
        apply_keepers(db)
        apply_halves(db)
        check_cuts(db)
        apply_roles(db)
        summary=check(db)
    return summary


def opened(raw):
    db=sqlite3.connect(":memory:")
    db.deserialize(gzip.decompress(raw))
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA foreign_keys=ON")
    return db


def build(raw, path, before, pointer, as_of, parent):
    if sha(path)!=pointer["current"]["database"]["sha256"]:
        raise ValueError("calendar_snapshot_changed")
    with closing(opened(raw)) as db, closing(sqlite3.connect(
            Path(path).resolve().as_uri()+"?immutable=1&mode=ro",uri=True)) as source:
        source.row_factory=sqlite3.Row
        baseline=db.execute("SELECT current_sha256,generation,as_of FROM inputs").fetchone()
        if (baseline[0]!=before["current"]["database"]["sha256"] or int(baseline[1])!=before["generation"]
                or baseline[2]>as_of):
            raise ValueError("calendar_parent_changed")
        summary=refresh(db,source,pointer,as_of,parent)
        db.execute("VACUUM")
        buf=db.serialize()
    packed=gzip.compress(buf,compresslevel=6,mtime=0)
    with closing(opened(packed)) as test:
        if check(test)!=summary:
            raise ValueError("calendar_restore")
    return packed,dict(path=DATABASE,version=pointer["current"]["version"],generation=pointer["generation"],
                       as_of=as_of,source_sha256=pointer["current"]["database"]["sha256"],
                       sqlite_sha256=digest(buf),archive_sha256=digest(packed),
                       entry="en_player_calendar",status_counts=summary,rows=sum(summary.values()))


def blob(store, oid):
    obj=store.api("GET",store.base+"/git/blobs/"+oid)
    data=base64.b64decode(obj["content"])
    if obj["sha"]!=oid or obj.get("truncated") or len(data)!=obj["size"]:
        raise ValueError("calendar_blob_incomplete")
    return data


def parent_calendar(store, head, before, as_of):
    """Read a verified prior archive once per immutable parent and blob."""
    def at(key):
        return store.api("GET",store.base+"/contents/"+key+"?ref="+head)
    manifest=json.loads(base64.b64decode(at(MANIFEST)["content"]))
    previous=at(DATABASE)["sha"]
    cache = getattr(store, "_calendar_cache", None)
    if cache is None or cache[:2] != (head, previous):
        raw = blob(store,previous)
        if hasattr(store, "__dict__"):
            store._calendar_cache = (head, previous, raw)
    else:
        raw = cache[2]
    if (manifest["path"]!=DATABASE or digest(raw)!=manifest["archive_sha256"]
            or manifest["source_sha256"]!=before["current"]["database"]["sha256"]
            or manifest["version"]!=before["current"]["version"]
            or manifest["generation"]!=before["generation"]
            or date.fromisoformat(as_of)<date.fromisoformat(manifest.get("checked_through",manifest["as_of"]))):
        raise ValueError("calendar_unbound")
    return previous, raw, manifest


def intake(store, head, before, as_of):
    from .calendar_review import scheduled_targets, queue
    _, raw, meta = parent_calendar(store, head, before, as_of)
    if digest(gzip.decompress(raw)) != meta["sqlite_sha256"]:
        raise ValueError("calendar_intake_digest")
    with closing(opened(raw)) as db:
        if tuple(db.execute("SELECT version,current_sha256,generation FROM inputs").fetchone()) != (
                meta["version"], meta["source_sha256"], str(meta["generation"])):
            raise ValueError("calendar_intake_version")
        return scheduled_targets(db, queue(db))


def stage(store, head, path, before, pointer, as_of):
    """No reference mutation. Only verified blob IDs go to the ledger transaction."""
    previous, raw, manifest = parent_calendar(store, head, before, as_of)
    if before == pointer:
        # A routine check without new facts must not rewrite the entire SQLite archive.
        with closing(opened(raw)) as db:
            version,source,generation,day=db.execute(
                "SELECT version,current_sha256,generation,as_of FROM inputs").fetchone()
            if (version!=manifest["version"] or source!=manifest["source_sha256"] or
                    int(generation)!=pointer["generation"] or manifest["generation"]!=pointer["generation"]
                    or day!=manifest["as_of"] or as_of<manifest.get("checked_through",day)
                    or sha(path)!=source or digest(gzip.decompress(raw))!=manifest["sqlite_sha256"]
                    or check(db)!=manifest["status_counts"]):
                raise ValueError("calendar_baseline")
            from .calendar_half import configured, period
            rollover = configured(db) and period(day) != period(as_of)
        if rollover:
            data,meta=build(raw,path,before,pointer,as_of,head)
            meta["checked_through"]=as_of
        else:
            data,meta=raw,dict(manifest,checked_through=as_of)
    else:
        data,meta=build(raw,path,before,pointer,as_of,head)
        meta["checked_through"]=as_of
    from .calendar_review import report
    with closing(opened(data)) as verified:
        meta["absence_review"] = report(verified)
    files={}
    for key,value in ((DATABASE,data),(MANIFEST,(compact(meta)+"\n").encode())):
        if key==DATABASE and value==raw:
            files[key]=previous
            continue
        item=store.api("POST",store.base+"/git/blobs",dict(
            encoding="base64",content=base64.b64encode(value).decode("ascii")))
        if blob(store,item["sha"])!=value:
            raise ValueError("calendar_readback")
        files[key]=item["sha"]
    return files
