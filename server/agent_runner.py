"""
Built-in agents: LLM players that the backend runs itself.

An agent is a chain of short LLM requests, like the ones that merge words. Each turn sends the
agent's goal and everything it has done so far, gets back one step (combine two words, write in
the chat, ...), carries it out, and that result starts the next turn. The chain starts when a
player sets a goal or writes in the chat, and ends when the agent calls finish, a player presses
Stop, or it runs out of turns.

Everything an agent needs is in the database: the conversation with the model, turn by turn, in
session_agent_turns, and where it is in its current job in session_members.agent_run. So an
agent can continue after a restart, and the turns are there to analyze later.

Agents can also run outside the backend, through the agent API in sessions.py (see agents/).

The runner keeps track of running agents in memory, so it needs a single backend process.
"""
import json
import os
import threading
import time
import traceback

import httpx

import sessions
from sessions import SessionError, _key, _now, chat_enabled

MAX_HISTORY_CHARS = 60_000   # older turns are left out of the request beyond this (they stay in the database)
QUIET_TURNS = 8              # with chat on, ask for an update after this many turns without a message
CHAT_LINES = 30
MAX_LISTED_WORDS = 300

SYSTEM_PROMPT = """You are playing InfiniteCATs, a word-crafting game.

How the game works:
- You have an inventory of words. Combining two words you have produces a word, which is added to the inventory.
- Results are fixed: the same pair always gives the same result, so never repeat a pair.
- You can only combine words that are in your inventory. To use a new word you must make it first.
- You can combine a word with itself.
- Results usually relate to the meaning of both ingredients (Fire + Water = Steam, Earth + Water = Mud).

How to play well:
- To reach a target, think about which two ingredients would plausibly produce it, then work backwards to things you have.
- If a line of attempts keeps giving the same few words, try different ingredients instead of repeating it.
- Prefer combinations you choose yourself. random_combinations mostly makes odd words that clutter the inventory, so use it only when you are stuck, with n of 5 or less.
- Act through the tools. Keep any text you write short.
- When a goal asks for a category or for many words ("find lots of animals"), keep going until you have made a good number of them.
- Call finish when the task is done or you cannot make further progress."""

CHAT_PROMPT = """

You are on a team with people, and you share a chat with them:
- New chat messages are shown to you as they arrive. Use send_message to write to the team.
- Answer when someone asks you something or gives you a suggestion, and use what they tell you. If a message is meant for someone else, leave it to them.
- When you start on a goal, say in one short sentence what you will try. Tell the team when you reach it, find something they are looking for, or get stuck, and ask them for ideas when you are stuck.
- Write like a teammate: one or two short, plain sentences. Do not report every combination, and do not repeat yourself.
- Only say you made a word if a tool result shows it.
- Before you call finish, tell the team how it went, unless you just did."""

# The model tends to forget the chat while it is busy combining, so it is asked to speak at the
# moments that matter. On those turns it only gets the chat tools; a request alone is often ignored.
ASK_TO_START = 'First, use send_message to tell the team in one short sentence what you will try.'
ASK_TO_ANSWER = ('If this is for you or for the whole team, answer with send_message now: say what you think and what '
                 'you will do about it, then do that in your next turns. If it is meant for someone else or needs no '
                 'answer, call no_reply.')
ASK_FOR_UPDATE = ('The team has not heard from you for a while. Use send_message now to say in one or two sentences '
                  'how it is going or what you are stuck on, then carry on.')


def _tool(name, description, properties=None, required=()):
    return {'type': 'function', 'function': {
        'name': name, 'description': description,
        'parameters': {'type': 'object', 'properties': properties or {}, 'required': list(required)}}}


SEND_MESSAGE = _tool('send_message', 'Send a short message to your teammates (people and other agents) in the team chat.',
                     {'text': {'type': 'string'}}, ['text'])
NO_REPLY = _tool('no_reply', 'The new chat messages are not meant for you, or need no answer.')
GAME_TOOLS = [
    _tool('list_words', 'List the words in your inventory, newest first. Pass query to search by part of a name.',
          {'query': {'type': 'string', 'description': 'Optional text the word name must contain'},
           'limit': {'type': 'integer', 'description': 'Maximum words to return (default 100)'}}),
    _tool('combine', 'Combine two words from your inventory and get the resulting word.',
          {'first': {'type': 'string'}, 'second': {'type': 'string'}}, ['first', 'second']),
    _tool('random_combinations', 'Combine n random pairs of words from your inventory (pairs not tried before are '
          'preferred). Returns every result.',
          {'n': {'type': 'integer', 'description': f'How many pairs, 1 to {sessions.MAX_RANDOM_COMBOS}'}}, ['n']),
    _tool('get_goal', 'See the goal words of this session and which have been found.'),
]
READ_CHAT = _tool('read_chat', 'Read the recent messages in the team chat, including older ones.')
FINISH = _tool('finish', 'End your turn when the task is done or you cannot make further progress.',
               {'summary': {'type': 'string', 'description': 'One or two sentences on what you did'}}, ['summary'])


class LlmClient:
    """Chat completions with tool calls, from any OpenAI-compatible endpoint. Defaults to the game's own model."""

    def __init__(self, api_key=None, model=None, base_url=None):
        self.api_key = api_key or os.environ.get('AGENT_LLM_API_KEY') or os.environ.get('CEREBRAS_API_KEY')
        self.model = model or os.environ.get('AGENT_MODEL') or 'gpt-oss-120b'
        self.base_url = (base_url or os.environ.get('AGENT_LLM_BASE_URL') or 'https://api.cerebras.ai/v1').rstrip('/')

    def chat(self, messages: list, tools: list) -> dict:
        """One model turn: {content, reasoning, tool_calls, prompt_tokens, completion_tokens}."""
        error = None
        for attempt in range(4):
            if attempt:
                time.sleep(2 ** attempt)
            try:
                r = httpx.post(f'{self.base_url}/chat/completions', timeout=60,
                               headers={'Authorization': f'Bearer {self.api_key}'},
                               json={'model': self.model, 'messages': messages, 'tools': tools,
                                     'temperature': 0.7, 'max_completion_tokens': 4000})
            except httpx.HTTPError as e:
                error = f'{type(e).__name__}: {e}'
                continue
            if r.status_code == 429 or r.status_code >= 500:
                error = f'the model API returned {r.status_code}'
                continue
            if r.status_code != 200:
                raise RuntimeError(f'the model API returned {r.status_code}: {r.text[:300]}')
            data = r.json()
            message, usage = data['choices'][0]['message'], data.get('usage') or {}
            return {'content': message.get('content') or '', 'reasoning': message.get('reasoning') or '',
                    'tool_calls': message.get('tool_calls') or [],
                    'prompt_tokens': usage.get('prompt_tokens'), 'completion_tokens': usage.get('completion_tokens')}
        raise RuntimeError(error or 'the model could not be reached')


def _chat_line(m: dict) -> str:
    return f"{m['participant']}{' (agent)' if m['actorType'] == 'agent' else ''}: {m['text']}"


class AgentRunner:
    """
    Runs the built-in agents. wake() is called whenever there may be something for an agent to do;
    it starts the agent's chain of turns unless that is already going.
    """

    def __init__(self, get_db, craft, llm=None, max_turns: int = 30, max_parallel: int = 8, start_thread=None):
        self.get_db, self.craft = get_db, craft
        self.llm = llm or LlmClient()
        self.max_turns = max_turns
        self.slots = threading.BoundedSemaphore(max_parallel)  # model requests at the same time, over all agents
        self.start_thread = start_thread or (lambda f: threading.Thread(target=f, daemon=True).start())
        self.lock = threading.Lock()
        self.running, self.woken = set(), set()

    # ---- starting

    def wake(self, code: str, name: str):
        key = (code, name)
        with self.lock:
            self.woken.add(key)
            if key in self.running:
                return  # it checks for news before every turn, and once more before it stops
            self.running.add(key)
        self.start_thread(lambda: self._run(key))

    def wake_session(self, code: str):
        """Something was said in the chat: let every built-in agent in the session have a look."""
        for name in self._query('SELECT participant FROM session_members WHERE session_code = ? AND hosted = 1', (code,)):
            self.wake(code, name[0])

    def resume(self):
        """After a restart: continue agents that were working, or that have something waiting for them."""
        for code, name in self._query(
                'SELECT session_code, participant FROM session_members m WHERE hosted = 1 AND (agent_run IS NOT NULL '
                'OR instruction_id > instruction_finished OR EXISTS (SELECT 1 FROM session_messages s WHERE '
                "s.session_code = m.session_code AND s.id > m.chat_cursor AND s.actor_type = 'human'))"):
            self.wake(code, name)

    def _query(self, sql, args=()):
        conn = self.get_db()
        try:
            return [tuple(r) for r in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()

    def _run(self, key):
        while True:
            with self.lock:
                self.woken.discard(key)
            try:
                while self.turn(*key):
                    pass
            except Exception as e:
                traceback.print_exc()
                self._give_up(*key, str(e))
            with self.lock:
                if key not in self.woken:
                    self.running.discard(key)
                    return

    def _give_up(self, code, name, reason):
        """The model or the backend failed: end the job, so the agent does not retry (and spend) forever."""
        conn = self.get_db()
        try:
            conn.execute("UPDATE session_members SET agent_run = NULL, agent_state = 'error', "
                         'instruction_finished = instruction_id WHERE session_code = ? AND participant = ?', (code, name))
            sessions.log_event(conn, code, name, 'agent_error', {'message': reason[:500]})
            conn.commit()
        finally:
            conn.close()

    # ---- one turn

    def turn(self, code: str, name: str) -> bool:
        """Do one step of the agent's work. Returns False when there is nothing (more) to do."""
        conn = self.get_db()
        try:
            session, member = sessions.get_session(conn, code), sessions.get_member(conn, code, name)
            run = self._load_run(conn, code, name)
            inbox = sessions.sync_agent(conn, session, member, 'working' if run else 'idle')
            run = self._take_news(conn, session, member, run, inbox)
            if not run:
                self._save_run(conn, code, name, None)
                return False

            chat = chat_enabled(session)
            run['turn'] += 1
            if run['turn'] > run['last']:
                self._end(conn, session, member, run, 'out_of_turns')
                return False
            speak = run.pop('speak', None) if chat else None
            if run['turn'] == run['last'] - 1:
                self._say_to_model(conn, code, name, run, 'You have 2 turns left. ' + (
                    'Tell the team how far you got, then call finish.' if chat else 'Wrap up and call finish.'))
            elif chat and not speak and run['turn'] - run['spoke'] > QUIET_TURNS and run['last'] - run['turn'] > 4:
                self._say_to_model(conn, code, name, run, ASK_FOR_UPDATE)
                speak = 'must'
            if speak:
                run['spoke'] = run['turn']  # asked once; do not ask again right away
            tools = {'must': [SEND_MESSAGE], 'may': [SEND_MESSAGE, NO_REPLY]}.get(speak) or (
                GAME_TOOLS + ([READ_CHAT, SEND_MESSAGE] if chat else []) + [FINISH])
            messages = [{'role': 'system', 'content': self._system_prompt(conn, session, member)}] + self._history(conn, code, name)
            self._save_run(conn, code, name, run)
        finally:
            conn.close()

        with self.slots:
            reply = self.llm.chat(messages, tools)

        conn = self.get_db()
        try:
            newest = conn.execute('SELECT instruction_id FROM session_members WHERE session_code = ? AND participant = ?',
                                  (code, name)).fetchone()[0]
            if newest != run['instruction']:
                return True  # a player changed or stopped the goal while the model was thinking: drop this step
            calls = reply['tool_calls']
            if not calls and speak and reply['content'].strip():
                # it answered in plain text instead of through the tool
                self._record(conn, code, name, run, {'role': 'assistant', 'content': reply['content']}, reply)
                sessions.post_message(conn, session, member, reply['content'])
                return True
            self._record(conn, code, name, run, {'role': 'assistant', 'content': reply['content'] or None,
                                                 **({'tool_calls': calls} if calls else {})}, reply)
            if not calls:
                if run.get('silent'):  # twice in a row: it considers itself done
                    self._end(conn, session, member, run, 'finished', reply['content'])
                    return False
                run['silent'] = True
                self._say_to_model(conn, code, name, run, 'Use a tool to keep playing, or call finish if you are done.')
                self._save_run(conn, code, name, run)
                return True
            run.pop('silent', None)
        finally:
            conn.close()

        for call in calls:
            tool = (call.get('function') or {}).get('name')
            args = self._arguments(call)
            ends = tool == 'finish' or (tool == 'no_reply' and run['job'] == 'chat' and run['turn'] == 1)
            if ends:
                output = {'ok': True}
            elif args is None:
                output = {'error': 'The tool arguments were not valid JSON.'}
            else:
                try:
                    output = self._use_tool(session, member, tool, args)
                    if tool == 'send_message':
                        run['spoke'] = run['turn']
                except SessionError as e:
                    output = {'error': e.message}
            conn = self.get_db()
            try:
                self._record(conn, code, name, run, {'role': 'tool', 'tool_call_id': call.get('id'),
                                                     'content': json.dumps(output, ensure_ascii=False)})
                if ends:
                    self._end(conn, session, member, run, 'finished' if tool == 'finish' else 'no_reply_needed',
                              str((args or {}).get('summary', '')))
                    return False
                self._save_run(conn, code, name, run)
            finally:
                conn.close()
        return True

    def _take_news(self, conn, session, member, run, inbox):
        """Turn a new goal or new chat messages into something the model sees. Returns the job to work on, or None."""
        code, name, chat = session['code'], member['participant'], chat_enabled(session)
        instruction, messages = inbox['instruction'], inbox['messages']
        new_goal = instruction and not instruction['finished'] and instruction['id'] != (run or {}).get('instruction')

        if new_goal and not instruction['text']:  # Stop
            sessions.sync_agent(conn, session, member, 'idle', instruction['id'])
            if run:
                self._say_to_model(conn, code, name, run, f"{instruction['by']} told you to stop.")
            run = None
        elif new_goal:
            lead = f"{instruction['by']} gave you " + ('a new goal, which replaces what you were doing' if run else 'this goal')
            run = {'job': 'goal', 'instruction': instruction['id'], 'turn': 0, 'last': self.max_turns, 'spoke': 0, 'speak': 'must'}
            self._say_to_model(conn, code, name, run, '\n'.join(filter(None, [
                f"{lead}: {instruction['text']}", self._situation(conn, session, member),
                f'You have at most {self.max_turns} turns for it.', ASK_TO_START if chat else ''])))

        if messages:
            from_person = any(m['actorType'] != 'agent' for m in messages)
            if from_person and not run:
                # other agents do not wake an agent up, so two agents cannot keep each other busy
                run = {'job': 'chat', 'instruction': instruction['id'] if instruction else 0, 'turn': 0,
                       'last': self.max_turns, 'spoke': 0}
            text = 'New in the team chat:\n' + '\n'.join(_chat_line(m) for m in messages)
            if from_person:
                run['speak'] = 'must' if new_goal and run['job'] == 'goal' else 'may'
                text += '\n' + ASK_TO_ANSWER
                if run['job'] == 'chat' and run['turn'] == 0:
                    text += ('\n' + self._situation(conn, session, member) +
                             '\nYou were waiting for something to do. If someone asks you to do something, do it. '
                             'Call finish when nothing is left to do.')
            self._say_to_model(conn, code, name, run, text)
        return run

    def _end(self, conn, session, member, run, reason, summary=''):
        code, name = session['code'], member['participant']
        self._save_run(conn, code, name, None)
        sessions.log_event(conn, code, name, 'agent_run_ended',
                           {'job': run['job'], 'reason': reason, 'turns': min(run['turn'], run['last']), 'summary': summary[:1000]})
        sessions.sync_agent(conn, session, member, 'idle', run['instruction'] or None, deliver=False)

    # ---- what the model sees

    def _system_prompt(self, conn, session, member) -> str:
        others = [m for m in sessions.list_members(conn, session['code']) if m['participant'] != member['participant']]
        row = conn.execute('SELECT instruction, instruction_by, instruction_id > instruction_finished FROM session_members '
                           'WHERE session_code = ? AND participant = ?', (session['code'], member['participant'])).fetchone()
        lines = [f"You are \"{member['participant']}\". The inventory is shared with your teammates: you can use their words "
                 'and they can use yours.']
        if others:
            lines.append('Teammates: ' + ', '.join(
                f"{m['participant']}{' (agent)' if m['actorType'] == 'agent' else ''}" for m in others) + '.')
        if row[0]:
            lines.append(f"Your {'current' if row[2] else 'last'} goal, from {row[1]}: {row[0]}")
        return SYSTEM_PROMPT + (CHAT_PROMPT if chat_enabled(session) else '') + '\n\n' + '\n'.join(lines)

    def _situation(self, conn, session, member) -> str:
        """Inventory, goal words and earlier chat, for the start of a job."""
        name = member['participant']
        words = [w['name'] for w in reversed(sessions.inventory(conn, session, name).values())]
        shown = words[:MAX_LISTED_WORDS]
        goals = sessions.goal_progress(conn, session, name)
        parts = [f"The inventory has {len(words)} words{' (newest shown)' if len(shown) < len(words) else ''}: {', '.join(shown)}."]
        if goals:
            parts.append("The team's goal words: " + ', '.join(
                f"{g['word']} ({'found' if g['found'] else 'not found'})" for g in goals) + '.')
        if not self._has_history(conn, session['code'], name):
            chat = sessions.list_messages(conn, session)[-CHAT_LINES:]
            if chat:
                parts.append('Chat so far, oldest first:\n' + '\n'.join(map(_chat_line, chat)))
        return '\n'.join(parts)

    def _has_history(self, conn, code, name) -> bool:
        return conn.execute('SELECT 1 FROM session_agent_turns WHERE session_code = ? AND participant = ? LIMIT 1',
                            (code, name)).fetchone() is not None

    def _history(self, conn, code, name) -> list:
        """The agent's conversation so far, across all its goals: as much of the recent part as fits."""
        kept, size = [], 0
        for (raw,) in conn.execute('SELECT message FROM session_agent_turns WHERE session_code = ? AND participant = ? '
                                   'ORDER BY id DESC', (code, name)):
            size += len(raw)
            if kept and size > MAX_HISTORY_CHARS:
                break
            kept.append(json.loads(raw))
        kept.reverse()
        while kept and kept[0]['role'] == 'tool':  # its tool call was cut off
            kept.pop(0)
        # A restart in the middle of a turn can leave tool calls without a result, which model APIs reject
        messages = []
        for i, m in enumerate(kept):
            messages.append(m)
            if m.get('tool_calls'):
                answered = set()
                for later in kept[i + 1:]:
                    if later['role'] != 'tool':
                        break
                    answered.add(later['tool_call_id'])
                messages += [{'role': 'tool', 'tool_call_id': c['id'], 'content': '{"error": "Interrupted, no result."}'}
                             for c in m['tool_calls'] if c['id'] not in answered]
        return messages

    # ---- the agent's record

    def _record(self, conn, code, name, run, message, reply=None):
        reply = reply or {}
        conn.execute('INSERT INTO session_agent_turns (session_code, participant, instruction_id, turn, message, reasoning, '
                     'prompt_tokens, completion_tokens, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                     (code, name, (run or {}).get('instruction', 0), (run or {}).get('turn', 0),
                      json.dumps(message, ensure_ascii=False), reply.get('reasoning') or None,
                      reply.get('prompt_tokens'), reply.get('completion_tokens'), _now()))
        conn.commit()

    def _say_to_model(self, conn, code, name, run, text):
        self._record(conn, code, name, run, {'role': 'user', 'content': text})

    def _load_run(self, conn, code, name):
        raw = conn.execute('SELECT agent_run FROM session_members WHERE session_code = ? AND participant = ?',
                           (code, name)).fetchone()[0]
        return json.loads(raw) if raw else None

    def _save_run(self, conn, code, name, run):
        conn.execute('UPDATE session_members SET agent_run = ?, agent_state = ? WHERE session_code = ? AND participant = ?',
                     (json.dumps(run) if run else None, 'working' if run else 'idle', code, name))
        conn.commit()

    # ---- tools

    @staticmethod
    def _arguments(call):
        raw = (call.get('function') or {}).get('arguments')
        if not raw:
            return {}
        try:
            args = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return args if isinstance(args, dict) else {}

    def _use_tool(self, session, member, tool, args) -> dict:
        name = member['participant']
        if tool == 'combine':
            first, second = args.get('first'), args.get('second')
            known = self._known_result(session, first, second)
            if known:
                return {'result': known, 'note': 'The team already tried this pair; the result never changes. Try something else.'}
            d = sessions.combine(self.get_db, self.craft, session, member, first, second)
            return {k: d[k] for k in ('result', 'emoji', 'isNew', 'goalReached')}
        if tool == 'random_combinations':
            results = sessions.random_combos(self.get_db, self.craft, session, member, args.get('n', 1))
            return {'results': [f"{r['first']} + {r['second']}" + (
                f": {r['error']}" if 'error' in r else f" = {r['result']}{' (new)' if r['isNew'] else ''}") for r in results]}

        conn = self.get_db()
        try:
            if tool == 'list_words':
                query = _key(str(args.get('query') or ''))
                try:
                    limit = max(1, min(int(args.get('limit') or 100), MAX_LISTED_WORDS))
                except (TypeError, ValueError):
                    limit = 100
                words = [w['name'] for w in reversed(sessions.inventory(conn, session, name).values()) if query in _key(w['name'])]
                return {'total': len(words), 'words': words[:limit]}
            if tool == 'get_goal':
                return {'goal': [{'word': g['word'], 'found': g['found'], 'foundBy': g['foundBy']}
                                 for g in sessions.goal_progress(conn, session, name)]}
            if tool == 'read_chat':
                return {'messages': [_chat_line(m) for m in sessions.list_messages(conn, session)[-CHAT_LINES:]]}
            if tool == 'send_message':
                sessions.post_message(conn, session, member, args.get('text'))
                return {'sent': True}
            if tool == 'no_reply':
                return {'ok': True}
        finally:
            conn.close()
        return {'error': f'Unknown tool "{tool}"'}

    def _known_result(self, session, first, second):
        """The result of this pair if anyone in the session has already combined it."""
        if not isinstance(first, str) or not isinstance(second, str):
            return None
        a, b = first.strip(), second.strip()
        rows = self._query(
            'SELECT resultName FROM combinations WHERE sessionCode = ? AND ((firstWord = ? COLLATE NOCASE AND secondWord = ? '
            'COLLATE NOCASE) OR (firstWord = ? COLLATE NOCASE AND secondWord = ? COLLATE NOCASE)) LIMIT 1',
            (session['code'], a, b, b, a))
        return rows[0][0] if rows else None
