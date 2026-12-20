import unittest
from ops.cloud.club_card import checked_card


class OfficialNameTest(unittest.TestCase):
    def setUp(self):
        self.root='https://example.org/squad'
        self.url=self.root+'/111/name-of-person'
        self.index=('<a href="'+self.url+'">profile</a>').encode()
        self.card=('<link rel="canonical" href="'+self.url+'"/>'
                   '<script type="application/ld+json">{"@type":"Person","name":"Person","birthDate":"1 January 2000"}</script>'
                   '<h1>Name Of Person</h1> N Person').encode()

    def check(self, index=None, card=None, birth='2000-01-01'):
        return checked_card(self.root,self.url,index or self.index,card or self.card,'Name Of Person','N Person',birth)

    def test_link(self):
        self.assertEqual(self.check(),'111')

    def test_collision(self):
        with self.assertRaises(ValueError):
            self.check(index=self.index+self.index.replace(b'/111/',b'/112/'))

    def test_birthday(self):
        with self.assertRaises(ValueError):
            self.check(birth='2001-01-01')

    def test_wrong_card(self):
        with self.assertRaises(ValueError):
            self.check(card=self.card.replace(b'111',b'112'))

    def test_name_missing(self):
        with self.assertRaises(ValueError):
            self.check(card=self.card.replace(b'Name Of Person',b'Another Person'))
