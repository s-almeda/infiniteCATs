"""
Tests for study sessions and the agent API. No LLM, no embedding model:
the combine function is replaced by a small deterministic fake.

    cd server && venv/bin/python -m unittest test_sessions -v
"""
import os
import sqlite3
import tempfile
import threading
import unittest

from flask import Flask

import canvas
import sessions


class SessionTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        conn = self.get_db()
        # the part of the real schema that sessions.py reads and migrates
        conn.execute('''CREATE TABLE combinations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, firstWord TEXT, secondWord TEXT, resultName TEXT,
            resultEmoji TEXT, username TEXT, timestamp TIMESTAMP, perUserRank INTEGER, isDiscovery BOOLEAN)''')
        sessions.init_tables(conn)
        conn.close()

        self.craft_calls = []
        self.fail_next = False

        def fake_craft(first, second, username=None, session_code=None, actor_type=None):
            self.craft_calls.append((first, second, username, session_code, actor_type))
            if self.fail_next:
                self.fail_next = False
                return {'result': '', 'emoji': '', 'isDiscovery': False}
            a, b = sorted((first, second))
            result = {('Fire', 'Water'): 'Steam', ('Earth', 'Water'): 'Mud', ('Earth', 'Fire'): 'Lava',
                      ('Lava', 'Water'): 'Stone', ('Fire', 'Mud'): 'Brick'}.get((a, b), f'{a}{b}')
            conn = self.get_db()
            conn.execute(
                'INSERT INTO combinations (firstWord, secondWord, resultName, resultEmoji, username, sessionCode, actorType) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)', (first, second, result, '✨', username, session_code, actor_type))
            conn.commit()
            conn.close()
            return {'result': result, 'emoji': '✨', 'isDiscovery': True}

        self.fake_craft = fake_craft
        app = Flask(__name__)
        sessions.register_session_routes(app, self.get_db, fake_craft, agent_combines_per_minute=30)
        canvas.register_canvas_routes(app, self.get_db, fake_craft)
        self.client = app.test_client()

    def tearDown(self):
        os.remove(self.db_path)

    def get_db(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # helpers
    def make_session(self, code='s1', collab='shared_pool', goals=('Steam', 'Brick'), shared_canvas=False):
        conn = self.get_db()
        sessions.create_session(conn, code, collab, list(goals), shared_canvas)
        conn.close()

    def make_agent(self, code='s1', name='bot1'):
        conn = self.get_db()
        token = sessions.add_agent(conn, code, name)
        conn.close()
        return {'Authorization': f'Bearer {token}'}

    def join(self, participant, code='s1'):
        return self.client.post('/api/session/join', json={'code': code, 'participant': participant})

    def combine(self, participant, first, second, code='s1'):
        return self.client.post(f'/api/session/{code}/combine',
                                json={'participant': participant, 'first': first, 'second': second})

    def state(self, participant, code='s1', **params):
        return self.client.get(f'/api/session/{code}/state', query_string={'participant': participant, **params})


class TestSessions(SessionTestCase):
    def test_migration_adds_columns_once(self):
        conn = self.get_db()
        sessions.init_tables(conn)  # second run must not fail
        cols = {r[1] for r in conn.execute('PRAGMA table_info(combinations)')}
        conn.close()
        self.assertTrue({'sessionCode', 'actorType'} <= cols)

    def test_join_unknown_session_is_404(self):
        self.assertEqual(self.join('ann', code='nope').status_code, 404)

    def test_join_returns_state_and_is_idempotent(self):
        self.make_session()
        first = self.join('ann')
        self.assertEqual(first.status_code, 200)
        data = first.get_json()
        self.assertEqual(data['session']['collabMode'], 'shared_pool')
        self.assertEqual([g['word'] for g in data['goal']], ['Steam', 'Brick'])
        self.assertFalse(any(g['found'] for g in data['goal']))
        self.join('ann')
        self.assertEqual(len(self.state('ann').get_json()['members']), 1)

    def test_must_join_before_playing(self):
        self.make_session()
        self.assertEqual(self.combine('ann', 'Fire', 'Water').status_code, 403)
        self.assertEqual(self.state('ann').status_code, 403)

    def test_shared_pool_shares_words_and_goals(self):
        self.make_session(collab='shared_pool')
        self.join('ann'); self.join('bob')
        made = self.combine('ann', 'fire', 'WATER').get_json()  # case-insensitive inputs
        self.assertEqual(made['result'], 'Steam')
        self.assertTrue(made['isNew'])
        self.assertTrue(made['goalReached'])
        # the craft function got the canonical names plus the session context
        self.assertEqual(self.craft_calls[-1], ('Fire', 'Water', 'ann', 's1', 'human'))

        bob = self.state('bob').get_json()
        self.assertEqual([(w['name'], w['foundBy']) for w in bob['words']], [('Steam', 'ann')])
        steam = next(g for g in bob['goal'] if g['word'] == 'Steam')
        self.assertTrue(steam['found'])
        self.assertEqual(steam['foundBy'], 'ann')

        # bob can use ann's word; making Steam again is not new and not a second goal event
        again = self.combine('bob', 'Fire', 'Water').get_json()
        self.assertFalse(again['isNew'])
        self.assertFalse(again['goalReached'])
        self.assertEqual(self.combine('bob', 'Steam', 'Earth').status_code, 200)

        # incremental polling: nothing new after the cursor
        cursor = self.state('bob').get_json()['cursor']['word']
        self.assertEqual(self.state('bob', sinceWord=cursor).get_json()['words'], [])

    def test_no_collab_keeps_inventories_separate(self):
        self.make_session(collab='none')
        self.join('ann'); self.join('bob')
        self.combine('ann', 'Fire', 'Water')
        bob = self.state('bob').get_json()
        self.assertEqual(bob['words'], [])
        self.assertFalse(any(g['found'] for g in bob['goal']))
        # bob does not have Steam, so cannot use it
        r = self.combine('bob', 'Steam', 'Earth')
        self.assertEqual(r.status_code, 403)
        self.assertIn('Steam', r.get_json()['error'])
        # ...until bob makes it himself, which counts as his own goal
        self.assertTrue(self.combine('bob', 'Fire', 'Water').get_json()['goalReached'])

    def test_cannot_combine_words_you_do_not_have(self):
        self.make_session()
        self.join('ann')
        n_calls = len(self.craft_calls)
        self.assertEqual(self.combine('ann', 'Fire', 'Dragon').status_code, 403)
        self.assertEqual(self.combine('ann', '', 'Fire').status_code, 400)
        self.assertEqual(len(self.craft_calls), n_calls)  # no LLM call was made

    def test_failed_generation_is_reported_and_adds_nothing(self):
        self.make_session()
        self.join('ann')
        self.fail_next = True
        self.assertEqual(self.combine('ann', 'Fire', 'Water').status_code, 502)
        self.assertEqual(self.state('ann').get_json()['words'], [])

    def test_goal_events_are_logged_once(self):
        self.make_session()
        self.join('ann')
        self.combine('ann', 'Fire', 'Water')
        self.combine('ann', 'Fire', 'Water')
        conn = self.get_db()
        n = conn.execute("SELECT COUNT(*) FROM session_events WHERE type = 'goal_reached'").fetchone()[0]
        conn.close()
        self.assertEqual(n, 1)

    def test_chat_only_in_chat_mode(self):
        self.make_session(code='quiet', collab='shared_pool')
        self.join('ann', code='quiet')
        r = self.client.post('/api/session/quiet/messages', json={'participant': 'ann', 'text': 'hi'})
        self.assertEqual(r.status_code, 403)

        self.make_session(code='chatty', collab='shared_pool_chat')
        self.join('ann', code='chatty'); self.join('bob', code='chatty')
        r = self.client.post('/api/session/chatty/messages', json={'participant': 'ann', 'text': '  try lava  '})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.post('/api/session/chatty/messages',
                                          json={'participant': 'ann', 'text': '   '}).status_code, 400)
        msgs = self.state('bob', code='chatty').get_json()['messages']
        self.assertEqual([(m['participant'], m['text']) for m in msgs], [('ann', 'try lava')])
        cursor = self.state('bob', code='chatty').get_json()['cursor']['message']
        self.assertEqual(self.state('bob', code='chatty', sinceMessage=cursor).get_json()['messages'], [])

    def test_duplicate_session_and_bad_mode(self):
        self.make_session()
        conn = self.get_db()
        with self.assertRaises(sessions.SessionError):
            sessions.create_session(conn, 's1')
        with self.assertRaises(sessions.SessionError):
            sessions.create_session(conn, 's2', 'telepathy')
        conn.close()


class TestAgentApi(SessionTestCase):
    def test_token_required(self):
        self.make_session()
        self.assertEqual(self.client.get('/api/agent/goal').status_code, 401)
        self.assertEqual(self.client.get('/api/agent/goal', headers={'Authorization': 'Bearer nope'}).status_code, 401)

    def test_token_is_stored_hashed(self):
        self.make_session()
        auth = self.make_agent()
        token = auth['Authorization'].split()[1]
        conn = self.get_db()
        stored = conn.execute("SELECT token_hash FROM session_members WHERE participant = 'bot1'").fetchone()[0]
        conn.close()
        self.assertNotEqual(stored, token)
        self.assertEqual(len(stored), 64)

    def test_agent_combines_into_the_shared_pool(self):
        self.make_session(collab='shared_pool')
        auth = self.make_agent()
        self.join('ann')
        r = self.client.post('/api/agent/combine', json={'first': 'Fire', 'second': 'Water'}, headers=auth)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()['result'], 'Steam')
        self.assertEqual(self.craft_calls[-1][2:], ('bot1', 's1', 'agent'))
        # the human sees the agent's word, credited to the agent
        self.assertEqual([(w['name'], w['foundBy']) for w in self.state('ann').get_json()['words']],
                         [('Steam', 'bot1')])
        goal = self.client.get('/api/agent/goal', headers=auth).get_json()
        self.assertEqual(goal['me'], 'bot1')
        self.assertEqual({g['word']: g['found'] for g in goal['goal']}, {'Steam': True, 'Brick': False})
        self.assertIn(('bot1', 'agent'), [(m['participant'], m['actorType']) for m in goal['members']])

    def test_words_list_and_search(self):
        self.make_session()
        auth = self.make_agent()
        self.client.post('/api/agent/combine', json={'first': 'Fire', 'second': 'Water'}, headers=auth)
        everything = self.client.get('/api/agent/words', headers=auth).get_json()
        self.assertEqual(everything['total'], 5)
        self.assertEqual(everything['words'][0]['name'], 'Steam')  # newest first
        hits = self.client.get('/api/agent/words', query_string={'q': 'ea'}, headers=auth).get_json()
        self.assertEqual({w['name'] for w in hits['words']}, {'Steam', 'Earth'})
        self.assertEqual(len(self.client.get('/api/agent/words', query_string={'limit': 2},
                                             headers=auth).get_json()['words']), 2)

    def test_random_combos(self):
        self.make_session()
        auth = self.make_agent()
        r = self.client.post('/api/agent/random-combos', json={'n': 5}, headers=auth)
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(len(data['results']), 5)
        self.assertTrue(all(x.get('result') for x in data['results']))
        self.assertIn('goal', data)
        # the first picks avoid pairs that were already tried in the session
        pairs = [frozenset((x['first'].lower(), x['second'].lower())) for x in data['results']]
        self.assertEqual(len(set(pairs)), 5)
        self.assertEqual(self.client.post('/api/agent/random-combos', json={'n': 0}, headers=auth).status_code, 400)
        self.assertEqual(self.client.post('/api/agent/random-combos', json={'n': 999}, headers=auth).status_code, 400)
        self.assertEqual(self.client.post('/api/agent/random-combos', json={'n': 'x'}, headers=auth).status_code, 400)

    def test_notes_follow_the_session_chat_setting(self):
        self.make_session(code='quiet', collab='shared_pool')
        quiet = self.make_agent(code='quiet')
        self.assertEqual(self.client.post('/api/agent/notes', json={'text': 'hi'}, headers=quiet).status_code, 403)
        self.assertFalse(self.client.get('/api/agent/notes', headers=quiet).get_json()['enabled'])

        self.make_session(code='chatty', collab='shared_pool_chat')
        chatty = self.make_agent(code='chatty')
        self.join('ann', code='chatty')
        self.client.post('/api/session/chatty/messages', json={'participant': 'ann', 'text': 'need lava'})
        self.assertEqual(self.client.post('/api/agent/notes', json={'text': 'on it'}, headers=chatty).status_code, 200)
        notes = self.client.get('/api/agent/notes', headers=chatty).get_json()['notes']
        self.assertEqual([(m['participant'], m['actorType'], m['text']) for m in notes],
                         [('ann', 'human', 'need lava'), ('bot1', 'agent', 'on it')])
        # the human sees the agent's note in the chat
        self.assertEqual(self.state('ann', code='chatty').get_json()['messages'][-1]['text'], 'on it')

    def test_humans_cannot_take_an_agent_name_or_its_routes(self):
        self.make_session()
        self.make_agent(name='bot1')
        self.assertEqual(self.join('bot1').status_code, 409)
        self.assertEqual(self.combine('bot1', 'Fire', 'Water').status_code, 403)

    def test_rate_limit(self):
        self.make_session()
        auth = self.make_agent()
        codes = [self.client.post('/api/agent/combine', json={'first': 'Fire', 'second': 'Water'},
                                  headers=auth).status_code for _ in range(32)]
        self.assertEqual(codes.count(200), 30)
        self.assertEqual(codes.count(429), 2)

    def test_agents_in_different_sessions_are_isolated(self):
        self.make_session(code='a'); self.make_session(code='b')
        bot_a, bot_b = self.make_agent(code='a'), self.make_agent(code='b')
        self.client.post('/api/agent/combine', json={'first': 'Fire', 'second': 'Water'}, headers=bot_a)
        self.assertEqual(self.client.get('/api/agent/words', headers=bot_b).get_json()['total'], 4)


class TestDirectingAgents(SessionTestCase):
    def instruct(self, participant, text, agent='bot1', code='s1'):
        return self.client.post(f'/api/session/{code}/agents/{agent}/instruction',
                                json={'participant': participant, 'text': text})

    def sync(self, auth, **body):
        return self.client.post('/api/agent/sync', json=body, headers=auth)

    def agent_info(self, participant='ann', code='s1'):
        members = self.state(participant, code=code).get_json()['members']
        return next(m['agent'] for m in members if m['actorType'] == 'agent')

    def test_goal_reaches_the_agent_and_shows_for_everyone(self):
        self.make_session(collab='shared_pool')  # no chat needed
        auth = self.make_agent()
        self.join('ann'); self.join('bob')
        self.assertIsNone(self.sync(auth).get_json()['instruction'])
        self.assertEqual(self.instruct('ann', '  find   Pizza ').status_code, 200)
        self.assertEqual(self.sync(auth, state='working').get_json()['instruction'],
                         {'id': 1, 'text': 'find Pizza', 'by': 'ann', 'finished': False})
        self.assertEqual(self.agent_info('bob'),
                         {'state': 'working', 'goal': 'find Pizza', 'goalBy': 'ann', 'goalActive': True})
        self.assertTrue(self.sync(auth, state='idle', finished=1).get_json()['instruction']['finished'])
        self.assertFalse(self.agent_info('bob')['goalActive'])

    def test_finishing_an_old_goal_does_not_finish_the_new_one(self):
        self.make_session()
        auth = self.make_agent()
        self.join('ann')
        self.instruct('ann', 'find Pizza')
        self.instruct('ann', 'find lots of pokemon')
        after = self.sync(auth, state='idle', finished=1).get_json()['instruction']
        self.assertEqual((after['id'], after['text'], after['finished']), (2, 'find lots of pokemon', False))
        self.assertFalse(self.sync(auth, finished=99).get_json()['instruction']['finished'])

    def test_empty_goal_means_stop(self):
        self.make_session()
        auth = self.make_agent()
        self.join('ann')
        self.instruct('ann', 'find Pizza')
        self.instruct('ann', '')
        self.assertEqual(self.sync(auth).get_json()['instruction']['text'], '')
        self.assertIsNone(self.agent_info()['goal'])

    def test_who_can_be_directed(self):
        self.make_session(code='solo', collab='none')
        self.make_agent(code='solo')
        self.join('ann', code='solo')
        self.assertEqual(self.instruct('ann', 'find Pizza', code='solo').status_code, 403)
        self.make_session()
        self.make_agent()
        self.assertEqual(self.instruct('stranger', 'find Pizza').status_code, 403)
        self.join('ann'); self.join('bob')
        self.assertEqual(self.instruct('ann', 'find Pizza', agent='bob').status_code, 404)
        self.assertEqual(self.instruct('ann', 'x' * 501).status_code, 400)
        self.assertEqual(self.instruct('ann', None).status_code, 400)

    def test_agent_goes_offline(self):
        self.make_session()
        auth = self.make_agent()
        self.join('ann')
        self.assertEqual(self.agent_info()['state'], 'offline')  # never connected
        self.sync(auth, state='idle')
        self.assertEqual(self.agent_info()['state'], 'idle')
        self.sync(auth, state='offline')
        self.assertEqual(self.agent_info()['state'], 'offline')
        self.assertEqual(self.sync(auth, state='dancing').status_code, 400)

    def test_chat_is_delivered_to_the_agent_once(self):
        self.make_session(collab='shared_pool_chat')
        self.join('ann')
        say = lambda text: self.client.post('/api/session/s1/messages', json={'participant': 'ann', 'text': text})
        say('before the agent joined')
        auth = self.make_agent()
        say('hi bot1')
        self.client.post('/api/agent/notes', json={'text': 'my own message'}, headers=auth)
        self.sync(auth, state='offline')  # signing off must not swallow messages
        self.assertEqual([m['text'] for m in self.sync(auth).get_json()['messages']], ['hi bot1'])
        self.assertEqual(self.sync(auth).get_json()['messages'], [])

    def test_no_messages_when_chat_is_off(self):
        self.make_session(collab='shared_pool')
        self.assertEqual(self.sync(self.make_agent()).get_json()['messages'], [])


class TestSharedCanvas(SessionTestCase):
    def setUp(self):
        super().setUp()
        self.make_session(shared_canvas=True)
        self.join('ann'); self.join('bob')

    def ops(self, participant, *ops, code='s1'):
        return self.client.post(f'/api/session/{code}/canvas', json={'participant': participant, 'ops': list(ops)})

    def add(self, participant, id_, title, left=0, top=0):
        return self.ops(participant, {'type': 'add', 'id': id_, 'title': title, 'left': left, 'top': top})

    def cards(self, participant='bob', since=0):
        return self.client.get('/api/session/s1/canvas', query_string={'participant': participant, 'since': since}).get_json()

    def merge(self, participant, target, **kw):
        return self.client.post('/api/session/s1/canvas/merge', json={'participant': participant, 'target': target, **kw})

    def test_needs_a_shared_pool(self):
        conn = self.get_db()
        with self.assertRaises(sessions.SessionError):
            sessions.create_session(conn, 'x', 'none', [], shared_canvas=True)
        conn.close()
        self.make_session(code='plain')
        self.join('ann', code='plain')
        self.assertEqual(self.ops('ann', {'type': 'move', 'id': 'a', 'left': 0, 'top': 0}, code='plain').status_code, 403)

    def test_cards_and_drags_are_visible_to_others(self):
        self.assertEqual(self.add('ann', 'c1', 'fire', 10, 20).status_code, 200)
        first = self.cards()
        self.assertTrue(first['full'])
        self.assertEqual([(c['id'], c['title'], c['emoji'], c['left'], c['top']) for c in first['cards']],
                         [('c1', 'Fire', '🔥', 10, 20)])
        self.ops('ann', {'type': 'move', 'id': 'c1', 'left': 50, 'top': 20, 'dragging': True})
        mid = self.cards(since=first['version'])
        self.assertEqual([(c['left'], c['heldBy']) for c in mid['cards']], [(50, 'ann')])
        self.ops('ann', {'type': 'move', 'id': 'c1', 'left': 90, 'top': 20})
        self.assertEqual([(c['left'], c['heldBy']) for c in self.cards(since=mid['version'])['cards']], [(90, None)])
        # only where the card ended up is logged, not each frame
        conn = self.get_db()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM session_events WHERE type='canvas_move'").fetchone()[0], 1)
        conn.close()

    def test_bad_changes_are_rejected_as_a_whole(self):
        self.assertEqual(self.add('ann', 'c1', 'Dragon').status_code, 403)  # not in the pool
        self.assertEqual(self.ops('ann', {'type': 'add', 'id': 'c2', 'title': 'Fire', 'left': 0, 'top': 0},
                                  {'type': 'move', 'id': 'c2', 'left': 'x', 'top': 0}).status_code, 400)
        self.assertEqual(self.ops('ann').status_code, 400)
        self.assertEqual(self.ops('stranger', {'type': 'move', 'id': 'c', 'left': 0, 'top': 0}).status_code, 403)
        self.assertEqual(self.cards()['cards'], [])
        # moving a card that is gone is not an error
        self.assertEqual(self.ops('ann', {'type': 'move', 'id': 'gone', 'left': 0, 'top': 0}).status_code, 200)

    def test_merge_two_cards(self):
        self.add('ann', 'f', 'Fire', 5, 6); self.add('bob', 'w', 'Water')
        before = self.cards()['version']
        r = self.merge('ann', 'f', dropped='w')
        self.assertEqual(r.get_json()['result'], 'Steam')
        self.assertTrue(r.get_json()['goalReached'])
        changed = {c['id']: c for c in self.cards(since=before)['cards']}
        self.assertTrue(changed['w']['deleted'])
        self.assertEqual((changed['f']['title'], changed['f']['loading'], changed['f']['left']), ('Steam', False, 5))
        self.assertEqual([c['id'] for c in self.cards()['cards']], ['f'])

    def test_merge_a_word_from_the_list(self):
        self.add('ann', 'f', 'Fire')
        self.assertEqual(self.merge('ann', 'f', word='Water').get_json()['result'], 'Steam')

    def test_failed_merge_gives_both_cards_back(self):
        self.add('ann', 'f', 'Fire'); self.add('ann', 'w', 'Water')
        self.fail_next = True
        self.assertEqual(self.merge('ann', 'f', dropped='w').status_code, 502)
        self.assertEqual({(c['id'], c['title'], c['loading']) for c in self.cards()['cards']},
                         {('f', 'Fire', False), ('w', 'Water', False)})
        self.assertEqual(self.merge('ann', 'f', word='Dragon').status_code, 403)
        self.assertEqual(len(self.cards()['cards']), 2)

    def test_a_card_can_only_be_used_once(self):
        for id_, word in (('f', 'Fire'), ('w', 'Water'), ('e', 'Earth')):
            self.add('ann', id_, word)
        codes = []
        def play(participant, target):
            codes.append(self.merge(participant, target, dropped='w').status_code)
        threads = [threading.Thread(target=play, args=a) for a in (('ann', 'f'), ('bob', 'e'))]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(sorted(codes), [200, 409])
        self.assertEqual(len(self.cards()['cards']), 2)
        self.assertEqual(self.merge('ann', 'f', dropped='f').status_code, 400)


class TestConcurrency(SessionTestCase):
    def test_two_members_making_the_same_word_share_one_pool_entry(self):
        self.make_session()
        self.join('ann'); self.join('bob')
        outcomes = []
        def play(participant):
            outcomes.append(self.combine(participant, 'Fire', 'Water').get_json())
        threads = [threading.Thread(target=play, args=(p,)) for p in ('ann', 'bob')]
        for t in threads: t.start()
        for t in threads: t.join()
        words = self.state('ann').get_json()['words']
        self.assertEqual([w['name'] for w in words], ['Steam'])
        # only the first one counts as new and as reaching the goal
        self.assertEqual(sorted(o['isNew'] for o in outcomes), [False, True])
        self.assertEqual(sorted(o['goalReached'] for o in outcomes), [False, True])
        conn = self.get_db()
        n = conn.execute("SELECT COUNT(*) FROM session_events WHERE type = 'goal_reached'").fetchone()[0]
        conn.close()
        self.assertEqual(n, 1)


if __name__ == '__main__':
    unittest.main()
