"""
Tests for the built-in agents. The model is a script of turns and the game is the fake one
from test_sessions, so nothing is sent anywhere.

    cd server && venv/bin/python -m unittest test_agent_runner
"""
import json
import threading
import time
import unittest

from flask import Flask

import sessions
from agent_runner import AgentRunner
from test_sessions import SessionTestCase


class ScriptedLlm:
    """Each turn is a list of (tool, args) calls, a string (plain text), an exception, or a function returning one of those."""

    def __init__(self, *turns):
        self.turns, self.seen = list(turns), []

    def chat(self, messages, tools):
        self.seen.append({'messages': json.loads(json.dumps(messages)), 'tools': [t['function']['name'] for t in tools]})
        turn = self.turns.pop(0) if self.turns else [('finish', {'summary': 'end of script'})]
        if callable(turn):
            turn = turn()
        if isinstance(turn, Exception):
            raise turn
        text = turn if isinstance(turn, str) else ''
        calls = [] if text else [{'id': f'c{len(self.seen)}_{i}', 'type': 'function', 'function': {
            'name': n, 'arguments': a if isinstance(a, str) else json.dumps(a)}} for i, (n, a) in enumerate(turn)]
        return {'content': text, 'reasoning': 'hmm', 'tool_calls': calls, 'prompt_tokens': 100, 'completion_tokens': 10}

    def last_user(self, i=-1):
        return [m for m in self.seen[i]['messages'] if m['role'] == 'user'][-1]['content']


FINISH = [('finish', {'summary': 'done'})]


class AgentRunnerTestCase(SessionTestCase):
    def start(self, *turns, collab='shared_pool', agents=('bot1',), max_turns=30, start_thread=lambda f: f()):
        self.llm = ScriptedLlm(*turns)
        self.make_session(collab=collab)
        conn = self.get_db()
        for name in agents:
            self.assertIsNone(sessions.add_agent(conn, 's1', name, hosted=True))
        conn.close()
        craft = self.fake_craft
        self.runner = AgentRunner(self.get_db, craft, llm=self.llm, max_turns=max_turns, start_thread=start_thread)
        app = Flask(__name__)
        sessions.register_session_routes(app, self.get_db, craft, runner=self.runner)
        self.client = app.test_client()
        self.join('ann')

    def goal(self, text, agent='bot1'):
        r = self.client.post(f'/api/session/s1/agents/{agent}/instruction', json={'participant': 'ann', 'text': text})
        self.assertEqual(r.status_code, 200)

    def say(self, text):
        self.assertEqual(self.client.post('/api/session/s1/messages', json={'participant': 'ann', 'text': text}).status_code, 200)

    def agent(self, name='bot1'):
        return next(m['agent'] for m in self.state('ann').get_json()['members'] if m['participant'] == name)

    def chat(self):
        return [(m['participant'], m['text']) for m in self.state('ann').get_json()['messages']]

    def rows(self, sql, *args):
        conn = self.get_db()
        try:
            return [tuple(r) for r in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()


class TestGoals(AgentRunnerTestCase):
    def test_a_goal_starts_the_agent_and_its_words_reach_the_pool(self):
        self.start([('combine', {'first': 'Fire', 'second': 'water'})], FINISH)
        self.assertEqual(self.agent()['state'], 'idle')
        self.goal('find Steam')
        self.assertEqual([(w['name'], w['foundBy']) for w in self.state('ann').get_json()['words']], [('Steam', 'bot1')])
        self.assertIn('ann gave you this goal: find Steam', self.llm.last_user(0))
        self.assertIn('current goal, from ann: find Steam', self.llm.seen[0]['messages'][0]['content'])
        # the second request carries the first turn: the call and its result, linked by id
        call, result = self.llm.seen[1]['messages'][-2:]
        self.assertEqual(call['tool_calls'][0]['id'], result['tool_call_id'])
        self.assertEqual(json.loads(result['content'])['result'], 'Steam')
        self.assertEqual(self.agent(), {'state': 'idle', 'goal': 'find Steam', 'goalBy': 'ann', 'goalActive': False})

    def test_every_turn_is_saved_with_reasoning_and_tokens(self):
        self.start([('list_words', {})], FINISH)
        self.goal('look around')
        saved = self.rows('SELECT turn, reasoning, prompt_tokens FROM session_agent_turns WHERE completion_tokens IS NOT NULL')
        self.assertEqual(saved, [(1, 'hmm', 100), (2, 'hmm', 100)])
        self.assertEqual(json.loads(self.rows("SELECT payload FROM session_events WHERE type = 'agent_run_ended'")[0][0]),
                         {'job': 'goal', 'reason': 'finished', 'turns': 2, 'summary': 'done'})

    def test_it_remembers_earlier_goals(self):
        self.start([('combine', {'first': 'Fire', 'second': 'Water'})], FINISH, FINISH)
        self.goal('find Steam')
        self.goal('find Mud')
        text = json.dumps(self.llm.seen[-1]['messages'])
        self.assertIn('find Steam', text)
        self.assertIn('find Mud', self.llm.last_user())

    def test_a_pair_someone_already_tried_costs_no_merge(self):
        self.start([('combine', {'first': 'water', 'second': 'FIRE'})], FINISH)
        self.combine('ann', 'Fire', 'Water')
        n = len(self.craft_calls)
        self.goal('find Steam')
        self.assertEqual(len(self.craft_calls), n)
        self.assertIn('already tried', self.llm.seen[1]['messages'][-1]['content'])

    def test_a_new_goal_replaces_the_current_one(self):
        # the second goal arrives while the model is thinking about the first: that step is dropped
        self.start(lambda: (self.goal('find Mud'), [('combine', {'first': 'Fire', 'second': 'Air'})])[1],
                   [('combine', {'first': 'Earth', 'second': 'Water'})], FINISH)
        self.goal('find Steam')
        self.assertEqual([w['name'] for w in self.state('ann').get_json()['words']], ['Mud'])
        self.assertIn('a new goal, which replaces what you were doing: find Mud', self.llm.last_user(1))
        self.assertFalse(self.agent()['goalActive'])

    def test_stop(self):
        self.start(lambda: (self.goal(''), [('combine', {'first': 'Fire', 'second': 'Air'})])[1])
        self.goal('find Pizza')
        self.assertEqual(len(self.llm.seen), 1)
        self.assertEqual(self.craft_calls, [])
        self.assertEqual((self.agent()['state'], self.agent()['goal']), ('idle', None))

    def test_turn_limit(self):
        self.start(*[[('list_words', {})]] * 50, max_turns=5)
        self.goal('wander')
        self.assertEqual(len(self.llm.seen), 5)
        self.assertIn('2 turns left', self.llm.last_user(3))
        self.assertEqual(self.agent()['state'], 'idle')

    def test_mistakes_go_back_to_the_model(self):
        self.start([('combine', {'first': 'Dragon', 'second': 'Fire'})], [('combine', '{oops')], [('dance', {})], 'thinking aloud', FINISH)
        self.goal('find Dragon')
        results = [m['content'] for m in self.llm.seen[-1]['messages'] if m['role'] == 'tool']
        self.assertIn("don't have: Dragon", results[0])
        self.assertIn('not valid JSON', results[1])
        self.assertIn('Unknown tool', results[2])
        self.assertIn('Use a tool', self.llm.last_user())

    def test_model_failure_ends_the_job_and_is_shown(self):
        self.start(RuntimeError('the model API returned 401'), FINISH)
        with self.assertLogsNothingButTraceback():
            self.goal('find Pizza')
        self.assertEqual((self.agent()['state'], self.agent()['goalActive'], len(self.llm.seen)), ('error', False, 1))
        self.goal('try again')  # works again with the next goal
        self.assertEqual(self.agent()['state'], 'idle')

    def assertLogsNothingButTraceback(self):
        import contextlib, io
        return contextlib.redirect_stderr(io.StringIO())


class TestChat(AgentRunnerTestCase):
    def test_only_chat_tools_when_it_should_speak(self):
        self.start([('send_message', {'text': 'starting with mud'})],
                   lambda: (self.say('try lava'), [('list_words', {})])[1],
                   [('send_message', {'text': 'good idea'})], FINISH, collab='shared_pool_chat')
        self.goal('find Brick')
        self.assertEqual([s['tools'] for s in self.llm.seen][::2], [['send_message'], ['send_message', 'no_reply']])
        self.assertIn('combine', self.llm.seen[1]['tools'])
        self.assertIn('ann: try lava', self.llm.last_user(2))
        self.assertEqual(self.chat(), [('bot1', 'starting with mud'), ('ann', 'try lava'), ('bot1', 'good idea')])

    def test_a_message_wakes_it_and_plain_text_counts_as_an_answer(self):
        self.start('I am here!', FINISH, collab='shared_pool_chat')
        self.say('bot1, are you there?')
        self.assertEqual(self.chat()[-1], ('bot1', 'I am here!'))
        self.assertEqual(self.agent()['state'], 'idle')

    def test_messages_for_someone_else_are_left_alone(self):
        self.start([('no_reply', {})], collab='shared_pool_chat')
        self.say('bob, are you there?')
        self.assertEqual((len(self.llm.seen), len(self.chat())), (1, 1))

    def test_agents_do_not_wake_each_other(self):
        self.start([('send_message', {'text': 'hello from one of us'})], FINISH, [('no_reply', {})],
                   collab='shared_pool_chat', agents=('bot1', 'bot2'))
        self.say('hi both')
        self.assertEqual(len(self.llm.seen), 3)

    def test_quiet_agent_is_asked_for_an_update(self):
        self.start([('send_message', {'text': 'go'})], *[[('list_words', {})]] * 8,
                   [('send_message', {'text': 'still looking'})], FINISH, collab='shared_pool_chat')
        self.goal('find Pizza')
        self.assertIn('has not heard from you', self.llm.last_user(9))
        self.assertEqual(self.llm.seen[9]['tools'], ['send_message'])

    def test_no_chat_tools_without_chat(self):
        self.start(FINISH)
        self.goal('find Pizza')
        self.assertFalse({'send_message', 'read_chat'} & set(self.llm.seen[0]['tools']))


class TestRunning(AgentRunnerTestCase):
    def test_resume_after_a_restart(self):
        waiting = []
        self.start([('list_words', {})], start_thread=waiting.append)  # threads never run: like a crash right after the request
        self.goal('find Steam')
        self.assertEqual(len(waiting), 1)
        self.assertEqual(self.llm.seen, [])
        # half a turn was saved before the crash: a tool call without its result
        conn = self.get_db()
        self.runner._record(conn, 's1', 'bot1', None, {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 'lost', 'type': 'function', 'function': {'name': 'list_words', 'arguments': '{}'}}]})
        conn.close()
        llm = ScriptedLlm(FINISH)
        AgentRunner(self.get_db, self.fake_craft, llm=llm, start_thread=lambda f: f()).resume()
        self.assertIn('Interrupted', json.dumps(llm.seen[0]['messages']))
        self.assertFalse(self.agent()['goalActive'])
        again = ScriptedLlm()
        AgentRunner(self.get_db, self.fake_craft, llm=again, start_thread=lambda f: f()).resume()
        self.assertEqual(again.seen, [])  # nothing left to do

    def test_one_chain_per_agent(self):
        busy, most = [0], [0]
        def slow():
            busy[0] += 1
            most[0] = max(most[0], busy[0])
            time.sleep(0.03)
            busy[0] -= 1
            return FINISH
        self.start(*[slow] * 20, collab='shared_pool_chat', start_thread=lambda f: threading.Thread(target=f).start())
        for i in range(6):
            self.say(f'message {i}')
        deadline = time.time() + 5
        while self.runner.running and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(most[0], 1)
        text = json.dumps([s['messages'] for s in self.llm.seen])
        self.assertTrue(all(f'message {i}' in text for i in range(6)))  # none was missed

    def test_long_history_is_cut_at_a_safe_place(self):
        self.start(FINISH)
        conn = self.get_db()
        for i in range(60):
            self.runner._record(conn, 's1', 'bot1', None, {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': f'x{i}', 'type': 'function', 'function': {'name': 'list_words', 'arguments': '{}'}}]})
            self.runner._record(conn, 's1', 'bot1', None, {'role': 'tool', 'tool_call_id': f'x{i}', 'content': 'w' * 3000})
        kept = self.runner._history(conn, 's1', 'bot1')
        conn.close()
        self.assertLess(sum(len(json.dumps(m)) for m in kept), 70_000)
        self.assertEqual(kept[0]['role'], 'assistant')
        self.assertEqual(kept[-1]['tool_call_id'], 'x59')

    def test_needs_a_shared_pool_and_has_no_token(self):
        self.make_session(code='solo', collab='none')
        conn = self.get_db()
        with self.assertRaises(sessions.SessionError):
            sessions.add_agent(conn, 'solo', 'bot1', hosted=True)
        conn.close()
        self.start()
        self.assertEqual(self.rows("SELECT token_hash FROM session_members WHERE participant = 'bot1'"), [(None,)])
        self.assertEqual(self.client.get('/api/agent/goal', headers={'Authorization': 'Bearer '}).status_code, 401)


if __name__ == '__main__':
    unittest.main()
