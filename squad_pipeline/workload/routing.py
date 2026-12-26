"""Independent controls for network access, retained observations and disputed actors."""
from collections import defaultdict
import json,re
from urllib.parse import urlsplit
from .sources import norm,payload
from . import dump

PERSON=re.compile(r"IdentityError:NEW_SOURCE_IDENTITY_UNRESOLVED:([^:]+):NEW_SOURCE_PLAYER_REQUIRES_REAL_STABLE_PROVIDER_KEY")
def restricted(state):
    return any(x in state.upper() for x in ("QUARANT","MANUAL","HUMAN","ESCALAT","FORBID","BLOCK","DENIED"))

class Routes:
    def __init__(self,db):
        self.db=db
        self.network=set()
        self.legacy=set()
        self.held=set()
        self.local=defaultdict(set)
        self.people=defaultdict(set)
        self.allowed=set()
        tables={t for t, in db.execute("select name from sqlite_master where type='table'")}
        self.profiles={}
        if {"wl_progress","wl_response"}<=tables:
            for pid,url,h in db.execute("""SELECT substr(p.id,9),r.url,r.digest FROM wl_progress p
                    JOIN wl_response r ON p.detail=r.digest WHERE p.id LIKE 'profile:%'"""):
                m=re.fullmatch(r'https://www.fotmob.com/players/([0-9]+)(?:/[^/?#]+)?',url)
                if m and pid.lstrip('-').isdigit():
                    self.profiles[int(pid),m[1]]=h
        self.history=set()
        self.squads=set()
        parsed={u.split('/squad/')[0]+'/squad' for u, in db.execute("""SELECT DISTINCT r.url FROM wl_response r JOIN wl_claim c
            ON c.response=r.id WHERE c.locator LIKE 'squad/%' AND r.url LIKE 'https://www.fotmob.com/teams/'||json_extract(c.payload,'$.club')||'/squad/%'""")} if 'wl_claim' in tables else set()
        for tab in ("match_retry_queue","international_acquisition_queue"):
            if tab not in tables:continue
            for row in db.execute("SELECT * FROM "+tab):
                r=dict(row)
                url=r['url']
                if not url or not restricted(r['state']):continue
                self.network.add(url)
                self.legacy.add(url)
                # Only the already proven, independent profile parser may keep its
                # ordinary refresh. Never dispatch the failed national task.
                if (tab=='international_acquisition_queue' and r['state']=='QUARANTINED'
                    and r.get('entity_type')=='PLAYER_HISTORY' and r.get('provider')=='FotMob'
                    and r.get('failure_classification')=='PARSER_OR_SCHEMA_REGRESSION'
                    and (r.get('player_id'),str(r.get('provider_entity_id'))) in self.profiles
                    and url=='https://www.fotmob.com/players/'+str(r.get('provider_entity_id'))):
                    self.history.add(url)
                    continue
                if (tab=='international_acquisition_queue' and r['state']=='QUARANTINED'
                    and r.get('entity_type')=='TEAM_PROVIDER_IDENTITY' and r.get('provider')=='FotMob'
                    and r.get('failure_classification')=='PARSER_OR_SCHEMA_REGRESSION' and url in parsed
                    and url=='https://www.fotmob.com/teams/'+str(r.get('provider_entity_id'))+'/squad'):
                    self.squads.add(url)
                    continue
                match=PERSON.fullmatch(r.get('last_error') or '')
                if not (match and tab=='match_retry_queue' and r['state']=='QUARANTINED'
                        and r.get('provider')=='Sky' and r.get('failure_classification')=='ROSTER_IDENTITY_CONFLICT'
                        and r.get('escalation_status')=='REQUIRES_REVIEW'
                        and url.startswith('https://www.skysports.com/football/') and '/teams/' in url
                        and url.rsplit('/',1)[-1]==str(r.get('provider_match_id'))):
                    self.held.add(url)
                    continue
                subject=norm(match[1])
                # Expand only the hold, never grant identity on an alias.
                suspect={subject}
                if 'squad_observations' in tables and r.get('club_id'):
                    suspect.update(norm(a) for a, in db.execute("""SELECT DISTINCT source_name
                        FROM squad_observations WHERE club_id=? AND player_id IN
                        (SELECT player_id FROM squad_observations WHERE club_id=? AND source_name=?)""",
                        (r['club_id'],r['club_id'],match[1])) if a)
                for uid,mid,body in db.execute("""SELECT c.id,b.mid,c.payload FROM wl_binding b
                       JOIN wl_claim c ON c.id=b.claim JOIN wl_response r ON r.id=c.response
                       WHERE r.url=? AND b.domain='CLUB' AND b.source='Sky' AND b.native=?""",
                       (url,str(r['provider_match_id']))):
                    f=json.loads(body)
                    if r.get('canonical_match_id') not in (None,mid) or not f.get('final'):continue
                    hits=[x for side in f['sides'] for x in side if norm(x['name']) in suspect]
                    if len(hits)!=1:continue
                    self.people[url].update(suspect)
                    self.local[mid].add(url)
                    self.allowed.add(uid)
        self.squads-=self.held
        self.history-=self.held
        self.wrong=set()
        if 'wl_gap' in tables:
            self.wrong.update(json.loads(u) for u, in db.execute("""SELECT subject FROM wl_gap
                WHERE kind='source' AND reason='wrong_fixture'"""))
        if 'wl_detail' in tables:
            # Old runs sometimes closed a mismatch with an older retained sheet.
            # Only an actual, subsequently bound response clears that URL.
            for u,at in db.execute("SELECT url,max(acquired) FROM wl_detail WHERE requested=returned AND bound=1 GROUP BY url"):
                if u in self.wrong and not db.execute("SELECT 1 FROM wl_gap WHERE subject=? AND last_seen>=?",(dump(u),at)).fetchone():
                    self.wrong.remove(u)
            self.wrong.update(u for u, in db.execute("""SELECT d.url FROM wl_detail d
                WHERE requested<>returned AND NOT EXISTS (SELECT 1 FROM wl_detail e
                WHERE e.url=d.url AND e.acquired>d.acquired AND e.requested=e.returned AND e.bound=1)"""))
        self.network.update(self.wrong)

    def reuse(self,mid):
        return self.local.get(mid,set())-self.held

    def admissible(self,f):
        url=f['source']['url']
        return url not in self.held and url not in self.wrong and (url not in self.legacy or f['claim'] in self.allowed)

    def protected(self,f,row):
        return norm(row['name']) in self.people.get(f['source']['url'],())

    def observe(self,rec,raw):
        g=payload(raw)['general']
        ids=[str(g[k+'Team']['id']) for k in ('home','away')]
        self.db.execute('INSERT OR IGNORE INTO wl_detail VALUES(?,?,?,?,?,?,?,?,?,0)',
            (rec['id'],rec['url'],rec['sha256'],rec['acquired_at'],urlsplit(rec['url']).fragment,
             str(g['matchId']),dump(ids),str(g.get('leagueId')),g.get('matchTimeUTCDate')))
