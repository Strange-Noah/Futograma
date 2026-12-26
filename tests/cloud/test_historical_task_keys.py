"""Expectations use preassigned game anchors, never the workload key resolver."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from ops.cloud.historical_workload import online


def expected(player, domain, anchor):
    body = json.dumps([player, domain, anchor], separators=(',', ':')).encode()
    return sha256(body).hexdigest()


def row(match='one', minutes=90, domain='N', player='7'):
    return ['unit', player, '2025-01-01', domain, match, minutes, 'STARTER']


def account(ledger, a, b, run):
    return online.account(ledger, a, b, dict(run=run, records=[], wire=[], eligible=0, holds={}))


class Handoffs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.info = {('N','one'):dict(anchor='A'), ('N','two'):dict(anchor='B'),
                     ('N','alias'):dict(anchor='C'), ('N','old'):dict(representative='one'),
                     ('C','one'):dict(anchor='A'), ('C','alias'):dict(anchor='D')}
        self.keys = online.PersonKeys(self.info, {'C':{},'N':{'alias':'one'}}, {'7','8'})
        self.a = expected('7','N','A')
        self.b = expected('7','N','B')
        self.c = expected('7','C','A')
        self.d = expected('7','C','D')
        self.old = '0'*64
        self.before = {self.a:row(), self.b:row('two',None), self.c:row('one',0,'C')}

    def start(self, ledger, seed, task='second'):
        online.inherit(ledger, self.folder, task, self.before, seed, self.keys, {self.old:self.a})

    def test_formats_domains_aliases_and_distinct_same_day(self):
        for seed in [[['7','N','one']], [self.a], [self.old], [self.old,['7','N','old'],
                     ['7','N','alias'],self.a]]:
            ledger = {'task':'first'}
            self.start(ledger, seed)
            self.assertEqual(ledger['inheritance']['distinct'], 1)
            self.assertEqual(set(ledger['paid_before']), {self.a,self.c})
            self.assertEqual(self.keys.key('7','C','alias'), self.d)
            self.assertEqual(self.keys.key('7','N','two'), self.b)
            after = {**self.before,self.b:row('two',32),self.c:row('one',60,'C'),
                     self.d:row('alias',23,'C')}
            result = account(ledger,self.before,after,'second-1')
            self.assertEqual(result['first'],55)
            self.assertEqual(result['net'],115)
            self.assertEqual(set(ledger['credited']),{self.b,self.d})

    def test_two_switches_withdrawal_recovery_cost_and_restart(self):
        ledger = dict(blocked=['x'], history={'x':[dict(cost=[1,6],retry=99,status='UNAVAILABLE')]},
                      attempts={}, yields={}, outcomes={'x':dict(dry=1)})
        self.start(ledger, [], 'a')
        after = {**self.before,self.b:row('two',45)}
        self.assertEqual(account(ledger,self.before,after,'a-1')['first'],45)
        self.assertEqual(account(ledger,after,self.before,'a-2')['net'],-45)
        self.assertEqual(account(ledger,self.before,after,'a-3')['first'],0)
        account(ledger,after,self.before,'a-4')
        self.start(ledger, [['7','N','alias']], 'b')
        self.assertEqual(account(ledger,self.before,after,'b-1')['first'],0)
        self.assertIn(self.b,ledger['paid_before'])
        self.start(ledger, [self.a], 'c')
        again = json.loads(json.dumps(ledger))
        self.start(again, [self.a], 'c')
        self.assertEqual(again,ledger)
        self.assertEqual(set(ledger['books']), {'a','b'})
        self.assertEqual(ledger['history']['x'][0],dict(cost=[1,6],retry=99,status='UNAVAILABLE'))
        self.assertEqual(ledger['blocked'],['x'])
        self.assertEqual(ledger['outcomes']['x']['dry'],1)
        self.assertEqual(account(again,self.before,after,'c-1')['first'],0)
        with self.assertRaisesRegex(ValueError,'ARCHIVED_TASK'):
            self.start(again, [], 'a')

    def test_unknown_zero_rekey_loss_and_new_player(self):
        ledger=dict(task='a',paid_before=[self.old],credited={self.old:row('old')})
        self.start(ledger,[self.old])
        self.assertEqual(set(ledger['paid_before']),{self.a,self.c})
        other=expected('8','N','A')
        after={self.a:row('alias',60),other:row('one',80,player='8')}
        result=account(ledger,self.before,after,'second-2')
        self.assertEqual((result['net'],result['first']),(50,80))
        self.assertEqual(list(ledger['credited']),[other])
        self.assertEqual(ledger['books']['a']['credited'],{self.old:row('old')})

    def test_corrupt_history_is_atomic(self):
        for bad in [None,{},'abc',[['7','N']],['xyz'],['f'*64],[['7','X','one']],
                    [['7','N','missing']],[['9','N','one']],[[None,'C','one']]]:
            ledger=dict(task='a',credited={},history={'k':[]})
            original=deepcopy(ledger)
            with self.assertRaises(ValueError):self.start(ledger,bad)
            self.assertEqual(ledger,original)
        for ledger in [dict(task='a',paid_before=['wrong']),
                       dict(task='a',credited={self.a:row('two')})]:
            original=deepcopy(ledger)
            with self.assertRaises(ValueError):self.start(ledger,[])
            self.assertEqual(ledger,original)
        self.info['N','old']['representative']='two'
        self.keys.aliases['N']['old']='one'
        with self.assertRaisesRegex(ValueError,'AMBIGUOUS'):
            self.start({},[['7','N','old']])

    def test_first_restatement_and_transaction_rollback(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('create table historical_workload_state(name text primary key,checksum,value)')
        ledger=dict(task='a',baseline={self.old:row('old')},paid_before=[self.old])
        reg={'links':{'old':'one'}}
        seed=[['7','N','alias'],self.old]
        with self.assertRaises(ValueError), db:
            online.restate(db,ledger,seed,reg,self.keys)
            self.start(ledger,[['7','N','missing']])
        self.assertEqual(db.execute('select count(*) from historical_workload_state').fetchone()[0],0)
        ledger=dict(task='a',baseline={self.old:row('old')},paid_before=[self.old])
        with db:
            online.restate(db,ledger,seed,reg,self.keys)
            self.start(ledger,seed)
        self.assertEqual(list(ledger['books']['a']['baseline']),[self.a])
        self.assertEqual(set(ledger['paid_before']),{self.a,self.c})
        self.assertEqual(db.execute('select count(*) from historical_workload_state').fetchone()[0],1)
