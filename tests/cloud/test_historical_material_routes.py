"""Historical provider fixtures are synthetic, requests and writes stay offline."""
import base64,gzip,hashlib,json,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from ops.cloud import historical_material_index as packs, historical_sky_replay as sky

def token(data):
    return hashlib.sha256(data).hexdigest()


class Material(unittest.TestCase):
    def test_pack_verifies_body_and_binding(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            p=root/'reports/historical/body.json'
            p.parent.mkdir(parents=True)
            data=b'raw'
            payload=base64.b64encode(gzip.compress(data)).decode()
            row=dict(match='M',offset=0,size=3,sha256=token(data),url='archive')
            group=dict(payload=payload,encoded_sha256=token(payload.encode()),raw_bytes=3,index=[row])
            def restore():
                p.write_text(json.dumps(dict(bundles=[group])))
                return packs.unpack(root,[dict(path='reports/historical/body.json',sha256=token(p.read_bytes()))],root,({},{}))
            self.assertEqual(restore()['M'][0]['sha256'],token(data))
            row['offset']=1
            with self.assertRaisesRegex(ValueError,'REPLAY_PACK_RESPONSE'):restore()

    def test_exact_sky_detail_both_teams(self):
        def field(k,v):
            return f'<div class="sdc-site-match-header__{k}">{v}</div>'
        def column(team):
            def player(i):
                return (f'<div class="sdc-site-team-lineup__player-number">{i}</div>'
                        '<div class="sdc-site-team-lineup__player-name">'
                        f'<span class="sdc-site-team-lineup__player-initial" title="{team}">A</span>'
                        f'<span class="sdc-site-team-lineup__player-surname">Name{chr(65+i)}</span></div>')
            return ('<div class="sdc-site-team-lineup__col">'
                    f'<div class="sdc-site-team-lineup__team-name">{team}</div>'
                    '<div class="sdc-site-team-lineup__players">'+''.join(player(i) for i in range(1,12))+
                    '</div><div class="sdc-site-team-lineup__players sdc-site-team-lineup__players--subs">'+player(12)+'</div></div>')
        body=('<div class="sdc-site-match-header" data-status="4">'+field('detail-fixture','International Match')+
              field('detail-time','7:00pm, Wednesday 1 January 2025')+
              ''.join(field('team-name-block-target',t) for t in ('Alpha','Beta'))+
              field('team-score-block','1')+field('team-score-block','0')+'</div>'+column('Alpha')+column('Beta')).encode()
        ctx=dict(match_id='M',home='Alpha',away='Beta',home_team_key='h',away_team_key='a',
                 madrid_date='2025-01-01',kickoff_utc='2025-01-01T19:00:00+00:00',score='1-0',
                 duration_minutes=90,competition_key='OFFICIAL_COMPETITION:SENIOR_FRIENDLY')
        ref=dict(url='https://www.skysports.com/football/alpha-vs-beta/teams/123',token=token(body))
        self.assertEqual(len(sky.panel(ctx,ref,body)[1]['home']),12)
        for change in (dict(score='0-1'),dict(home='Beta'),dict(duration_minutes=120),
                       dict(kickoff_utc='2025-01-01T20:00:00+00:00')):
            with self.assertRaises(ValueError):sky.panel(dict(ctx,**change),ref,body)
        with self.assertRaises(RuntimeError):sky.panel(ctx,ref,body+b'!')

    def test_only_unbound_obligations_are_eligible(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('CREATE TABLE international_match_provider_ids(provider,provider_match_id,match_id);'
                         'CREATE TABLE international_appearances(match_id,player_id);')
        url='https://www.skysports.com/football/alpha-vs-beta/teams/123'
        job=dict(ctx=dict(madrid_date='2025-01-01'),refs={url:dict(url=url,token='t')})
        needed={('A','M','2025-01-01'):{1,2}}
        held=[dict(reason='REPORT'),['M',1,'NO_REPORT_BINDING:'],['M',2,'POSSIBLE_SHEET_PLAYER']]
        with patch.object(sky,'panel',return_value=({},{})),patch.object(sky,'exclude',return_value=['M',1,'e']) as write:
            self.assertEqual(sky.replay(db,{'M':job},needed,held,[],lambda t:b'')[0],[['M',1,'e']])
            self.assertEqual(write.call_count,1)
            db.execute("INSERT INTO international_match_provider_ids VALUES('Sky','123','other')")
            self.assertEqual(sky.replay(db,{'M':job},needed,held,[],lambda t:b'')[0],[])
            self.assertEqual(write.call_count,1)
