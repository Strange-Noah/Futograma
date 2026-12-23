import sqlite3,unittest
from contextlib import closing
from ops.cloud.mac_identity_review import collisions,dump
class Quarantine(unittest.TestCase):
    def test_overlapping_identity_is_not_a_merge(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory=sqlite3.Row
            db.executescript("""CREATE TABLE players(player_id,display_name);
                CREATE TABLE player_match_minutes(player_id,club_id,match_id);
                CREATE TABLE international_appearances(player_id,represented_team_key,match_id);
                INSERT INTO players VALUES(1,'Álex N. Name'),(2,'Alex Name');
                INSERT INTO player_match_minutes VALUES(1,10,'m'),(2,10,'m'),(1,11,'n'),(2,10,'n');""")
            rows=collisions(db,{dump(['CLUB','m','10','1']):[]})
            self.assertEqual([(x['player'],x['candidate']) for x in rows],[(1,False),(2,True)])
            self.assertEqual(db.execute('select count(*) from player_match_minutes').fetchone()[0],4)
