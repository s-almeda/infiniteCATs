"""Tests for the quick session making page.  cd server && venv/bin/python -m unittest test_session_page"""
import unittest
from unittest import mock

from flask import Flask

import session_page
import sessions
from test_sessions import SessionTestCase

PASSWORD = 'correct horse battery'


class TestSessionPage(SessionTestCase):
    def setUp(self):
        super().setUp()
        self.use(PASSWORD)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(session_page.time, 'sleep').start()

    def use(self, password):
        app = Flask(__name__)
        sessions.register_session_routes(app, self.get_db, self.fake_craft)
        session_page.register_session_page_routes(app, self.get_db, password)
        self.client = app.test_client()

    def call(self, method, path='', body=None, password=PASSWORD):
        r = self.client.open('/api/sessions' + path, method=method, json=body,
                             headers={'Authorization': f'Bearer {password}'} if password else {})
        return r.status_code, r.get_json()

    def test_every_route_needs_the_password(self):
        self.make_session()
        for method, path in (('GET', ''), ('POST', ''), ('POST', '/s1/goals'), ('POST', '/s1/agents')):
            for wrong in (None, '', 'nope', PASSWORD + 'x', 'pässword'):
                self.assertEqual(self.call(method, path, {}, wrong)[0], 401, (method, path, wrong))
        self.assertEqual(len(self.call('GET')[1]['sessions']), 1)

    def test_off_without_a_real_password(self):
        for missing in ('', 'short'):
            self.use(missing)
            status, data = self.call('GET', password=missing)
            self.assertEqual(status, 503)
            self.assertIn('SESSION_PAGE_PWD', data['error'])

    def test_create_with_everything(self):
        status, s = self.call('POST', body={'code': 'pilot-1', 'collabMode': 'shared_pool_chat', 'sharedCanvas': True,
                                            'goalWords': ['Steam', ' steam ', '', 'Brick'], 'agents': 2})
        self.assertEqual(status, 200)
        self.assertEqual((s['code'], s['goalWords'], s['sharedCanvas'], s['chatEnabled']), ('pilot-1', ['Steam', 'Brick'], True, True))
        self.assertEqual([(m['participant'], m['agent']['state']) for m in s['members']], [('bot1', 'idle'), ('bot2', 'idle')])
        self.assertEqual(self.join('ann', 'pilot-1').status_code, 200)

    def test_code_is_made_up_when_left_out(self):
        a, b = self.call('POST', body={})[1]['code'], self.call('POST', body={})[1]['code']
        self.assertNotEqual(a, b)
        self.assertRegex(a, r'^[a-z2-9]{6}$')

    def test_mistakes_leave_nothing_behind(self):
        for body in ({'code': 'a/b'}, {'code': 'x', 'agents': 1}, {'code': 'x', 'sharedCanvas': True}, {'code': 'x', 'agents': 99,
                     'collabMode': 'shared_pool'}, {'code': 'x', 'goalWords': 'Steam'}, {'code': 'x', 'collabMode': 'psychic'}):
            self.assertEqual(self.call('POST', body=body)[0], 400, body)
        self.assertEqual(self.call('GET')[1]['sessions'], [])
        self.call('POST', body={'code': 'x'})
        self.assertEqual(self.call('POST', body={'code': 'x'})[0], 409)

    def test_changing_goals_reaches_players_and_keeps_progress(self):
        self.make_session(goals=['Brick'])
        self.join('ann')
        self.combine('ann', 'Fire', 'Water')
        s = self.call('POST', '/s1/goals', {'goalWords': ['Steam', 'Lava']})[1]
        self.assertEqual([(g['word'], g['found']) for g in s['goal']], [('Steam', True), ('Lava', False)])
        self.assertEqual([g['word'] for g in self.state('ann').get_json()['goal']], ['Steam', 'Lava'])
        self.assertEqual(self.call('POST', '/nope/goals', {'goalWords': []})[0], 404)
        self.assertEqual(self.call('POST', '/s1/goals', {})[0], 400)

    def test_adding_agents(self):
        self.make_session()
        self.join('bot1')  # a player took the first default name
        names = lambda s: [m['participant'] for m in s['members'] if m['actorType'] == 'agent']
        self.assertEqual(names(self.call('POST', '/s1/agents', {})[1]), ['bot2'])
        self.assertEqual(names(self.call('POST', '/s1/agents', {'name': 'helper'})[1]), ['bot2', 'helper'])
        self.assertEqual(self.call('POST', '/s1/agents', {'name': 'helper'})[0], 409)
        self.assertEqual(self.call('POST', '/s1/agents', {'name': 'a b'})[0], 400)
        self.make_session(code='solo', collab='none')
        self.assertEqual(self.call('POST', '/solo/agents', {})[0], 400)

    def test_progress_per_player_with_separate_inventories(self):
        self.make_session(collab='none', goals=['Steam'])
        self.join('ann'); self.join('bob')
        self.combine('ann', 'Fire', 'Water')
        s = self.call('GET')[1]['sessions'][0]
        self.assertIsNone(s['goal'])
        self.assertEqual({m['participant']: m['goalsFound'] for m in s['members']}, {'ann': 1, 'bob': 0})


if __name__ == '__main__':
    unittest.main()
