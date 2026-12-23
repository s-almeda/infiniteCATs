"""
Study sessions: shared word pools, goal words, chat/notes, and the agent API.

A session groups participants (humans and LLM agents) under one configuration:
  - collab_mode 'none':             same goals, separate inventories, no communication
  - collab_mode 'shared_pool':      one shared inventory for the whole session
  - collab_mode 'shared_pool_chat': shared inventory plus a chat/notes channel
  - goal_words: a list of target words; a goal is met once the word is in the
    inventory the participant can see
  - shared_canvas: everyone sees and edits the same 2D scratch area (see canvas.py);
    needs one of the shared-pool modes

In the shared-pool modes, players can also give an agent a goal in plain language
(set_instruction). Agents that the backend runs itself (hosted, see agent_runner.py) start on it
right away; agents running elsewhere pick it up through the agent API (sync_agent).

Everything here is opt-in. Free play (no session) never touches these tables.

This module does not import app.py, so the CLI (manage_sessions.py) and the
tests can use it without loading the embedding model. app.py passes in the
pieces it needs through register_session_routes().
"""
import hashlib
import json
import random
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from functools import wraps

from flask import Blueprint, jsonify, request

COLLAB_MODES = ('none', 'shared_pool', 'shared_pool_chat')
ACTOR_TYPES = ('human', 'agent')
BASE_WORDS = [('Fire', '🔥'), ('Water', '💧'), ('Earth', '🌍'), ('Air', '💨')]

MAX_RANDOM_COMBOS = 20
MAX_MESSAGE_LENGTH = 2000
MAX_INSTRUCTION_LENGTH = 500
AGENT_STATES = ('idle', 'working', 'offline')
# An outside agent that has not synced for this long is shown as offline. One model turn can take
# a while (slow model, retries), so this is much longer than the runner's polling interval.
AGENT_OFFLINE_AFTER_S = 45
MAX_NAME_LENGTH = 64
DEFAULT_WORD_LIMIT = 200
MAX_WORD_LIMIT = 1000


class SessionError(Exception):
    """An error with an HTTP status, turned into a JSON response by the routes."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _now() -> str:
    return datetime.now().isoformat()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _key(word: str) -> str:
    """Case-insensitive key for comparing word names."""
    return word.strip().casefold()


# ---------------------------------------------------------------- schema

def _add_columns(cur, table: str, columns: dict):
    """Add the columns that the table does not have yet."""
    existing = {row[1] for row in cur.execute(f'PRAGMA table_info({table})').fetchall()}
    for name, definition in columns.items():
        if name not in existing:
            cur.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')


def init_tables(conn):
    """Create the session tables and add the session columns to combinations."""
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE IF NOT EXISTS sessions (
            code TEXT PRIMARY KEY,
            collab_mode TEXT NOT NULL,
            goal_words TEXT NOT NULL DEFAULT '[]',
            created_at TIMESTAMP NOT NULL
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS session_members (
            session_code TEXT NOT NULL,
            participant TEXT NOT NULL,
            actor_type TEXT NOT NULL,
            token_hash TEXT,
            joined_at TIMESTAMP NOT NULL,
            PRIMARY KEY (session_code, participant)
        )
    ''')
    # One row per (participant, word): "this participant made this word in this session".
    # The shared pool is the union of these rows; with collab_mode 'none' each
    # participant only sees their own.
    cur.execute('''
        CREATE TABLE IF NOT EXISTS session_words (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_code TEXT NOT NULL,
            participant TEXT NOT NULL,
            name TEXT NOT NULL,
            emoji TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL,
            UNIQUE (session_code, participant, name)
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS session_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_code TEXT NOT NULL,
            participant TEXT NOT NULL,
            actor_type TEXT NOT NULL,
            text TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL
        )
    ''')
    # Timeline of everything that is not a combination (joins, goals reached, ...)
    cur.execute('''
        CREATE TABLE IF NOT EXISTS session_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_code TEXT NOT NULL,
            participant TEXT NOT NULL,
            type TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT '{}',
            created_at TIMESTAMP NOT NULL
        )
    ''')
    # Shared canvas: one row per card. `version` increases with every change in the session, so
    # clients can ask for "everything since version N"; deleted cards stay as tombstones.
    cur.execute('''
        CREATE TABLE IF NOT EXISTS session_canvas (
            session_code TEXT NOT NULL,
            box_id TEXT NOT NULL,
            title TEXT NOT NULL,
            emoji TEXT NOT NULL,
            x REAL NOT NULL,
            y REAL NOT NULL,
            held_by TEXT,
            loading_at REAL,
            deleted INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL,
            PRIMARY KEY (session_code, box_id)
        )
    ''')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_session_canvas_version ON session_canvas (session_code, version)')

    # Columns added after the first version of these tables
    _add_columns(cur, 'sessions', {'shared_canvas': 'INTEGER NOT NULL DEFAULT 0'})
    _add_columns(cur, 'session_members', {  # all of these are for agents
        'instruction': 'TEXT',                              # goal set by a player, in plain language
        'instruction_id': 'INTEGER NOT NULL DEFAULT 0',     # goes up every time the goal is changed
        'instruction_by': 'TEXT',
        'instruction_finished': 'INTEGER NOT NULL DEFAULT 0',  # last instruction_id the agent stopped working on
        'agent_state': 'TEXT',
        'last_seen': 'REAL',                                # epoch seconds of the last sync
        'chat_cursor': 'INTEGER NOT NULL DEFAULT 0',        # last chat message delivered to the agent
        'hosted': 'INTEGER NOT NULL DEFAULT 0',             # 1: run by the backend (agent_runner.py)
        'agent_run': 'TEXT',                                # hosted agents: the job in progress (JSON)
    })
    # Hosted agents: the conversation with the model, one row per message, with reasoning and token use
    cur.execute('''
        CREATE TABLE IF NOT EXISTS session_agent_turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_code TEXT NOT NULL,
            participant TEXT NOT NULL,
            instruction_id INTEGER NOT NULL,
            turn INTEGER NOT NULL,
            message TEXT NOT NULL,
            reasoning TEXT,
            prompt_tokens INTEGER,
            completion_tokens INTEGER,
            created_at TIMESTAMP NOT NULL
        )
    ''')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_session_agent_turns ON session_agent_turns (session_code, participant, id)')

    cur.execute('CREATE INDEX IF NOT EXISTS idx_session_words_code ON session_words (session_code, id)')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_session_messages_code ON session_messages (session_code, id)')

    # Session columns on the combinations log. Nullable, so free-play rows stay valid.
    cur.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'combinations'")
    if cur.fetchone():
        _add_columns(cur, 'combinations', {'sessionCode': 'TEXT', 'actorType': 'TEXT'})
    conn.commit()


# ---------------------------------------------------------------- sessions and members

def _validate_name(value, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SessionError(f'Missing {what}')
    value = value.strip()
    if len(value) > MAX_NAME_LENGTH:
        raise SessionError(f'{what} is too long (max {MAX_NAME_LENGTH} characters)')
    return value


def _distinct_words(words) -> list:
    distinct = {}
    for word in words or []:
        word = (word or '').strip()
        if word:
            distinct.setdefault(_key(word), word)
    return list(distinct.values())


def create_session(conn, code: str, collab_mode: str = 'none', goal_words=None, shared_canvas: bool = False) -> dict:
    code = _validate_name(code, 'session code')
    if collab_mode not in COLLAB_MODES:
        raise SessionError(f"collab_mode must be one of {', '.join(COLLAB_MODES)}")
    if shared_canvas and collab_mode == 'none':
        # with separate inventories, players would see cards they are not allowed to combine
        raise SessionError('A shared canvas needs a shared word pool (shared_pool or shared_pool_chat)')
    goals = _distinct_words(goal_words)
    if conn.execute('SELECT 1 FROM sessions WHERE code = ?', (code,)).fetchone():
        raise SessionError(f"Session '{code}' already exists", 409)
    conn.execute(
        'INSERT INTO sessions (code, collab_mode, goal_words, created_at, shared_canvas) VALUES (?, ?, ?, ?, ?)',
        (code, collab_mode, json.dumps(goals), _now(), int(bool(shared_canvas)))
    )
    conn.commit()
    return get_session(conn, code)


def get_session(conn, code: str) -> dict:
    row = conn.execute(
        'SELECT code, collab_mode, goal_words, created_at, shared_canvas FROM sessions WHERE code = ?', (code,)
    ).fetchone()
    if not row:
        raise SessionError(f"Session '{code}' not found", 404)
    return {
        'code': row[0],
        'collab_mode': row[1],
        'goal_words': json.loads(row[2] or '[]'),
        'created_at': row[3],
        'shared_canvas': bool(row[4]),
    }


def set_goal_words(conn, code: str, goal_words) -> dict:
    """Replace the goal words of a session. Players see the change within a couple of seconds."""
    get_session(conn, code)
    goals = _distinct_words(goal_words)
    conn.execute('UPDATE sessions SET goal_words = ? WHERE code = ?', (json.dumps(goals), code))
    log_event(conn, code, 'researcher', 'goal_words_changed', {'goalWords': goals})
    conn.commit()
    return get_session(conn, code)


def list_sessions(conn) -> list:
    codes = [row[0] for row in conn.execute('SELECT code FROM sessions ORDER BY created_at').fetchall()]
    return [get_session(conn, code) for code in codes]


def get_member(conn, code: str, participant: str):
    row = conn.execute(
        'SELECT participant, actor_type, joined_at FROM session_members WHERE session_code = ? AND participant = ?',
        (code, participant)
    ).fetchone()
    return {'participant': row[0], 'actor_type': row[1], 'joined_at': row[2]} if row else None


def list_members(conn, code: str) -> list:
    """Everyone in the session. Agents also carry {state, goal, goalBy, goalActive}."""
    rows = conn.execute(
        'SELECT participant, actor_type, instruction, instruction_id, instruction_by, instruction_finished, '
        'agent_state, last_seen, hosted FROM session_members WHERE session_code = ? ORDER BY joined_at',
        (code,)
    ).fetchall()
    members = []
    for r in rows:
        member = {'participant': r[0], 'actorType': r[1]}
        if r[1] == 'agent':
            online = r[8] or (r[7] is not None and time.time() - r[7] < AGENT_OFFLINE_AFTER_S)
            member['agent'] = {
                'state': (r[6] or 'idle') if online else 'offline',
                'goal': r[2] or None,
                'goalBy': r[4] if r[2] else None,
                'goalActive': bool(r[2]) and r[3] > r[5],  # set, and the agent has not stopped working on it
            }
        members.append(member)
    return members


def log_event(conn, code: str, participant: str, type_: str, payload=None):
    conn.execute(
        'INSERT INTO session_events (session_code, participant, type, payload, created_at) VALUES (?, ?, ?, ?, ?)',
        (code, participant, type_, json.dumps(payload or {}), _now())
    )


def join_session(conn, code: str, participant: str) -> dict:
    """Add a human participant to a session (idempotent)."""
    session = get_session(conn, code)
    participant = _validate_name(participant, 'participant')
    member = get_member(conn, code, participant)
    if member and member['actor_type'] != 'human':
        raise SessionError(f"'{participant}' is an agent in this session; pick another participant ID", 409)
    if not member:
        conn.execute(
            'INSERT INTO session_members (session_code, participant, actor_type, token_hash, joined_at) '
            'VALUES (?, ?, ?, NULL, ?)',
            (code, participant, 'human', _now())
        )
        log_event(conn, code, participant, 'joined', {'actorType': 'human'})
        conn.commit()
        member = get_member(conn, code, participant)
    return {'session': session, 'member': member}


def add_agent(conn, code: str, participant: str, hosted: bool = False):
    """
    Add an agent to a session. A hosted agent is run by the backend and needs nothing else. For an
    outside agent, returns its API token; the token is shown once, only its hash is stored.
    """
    session = get_session(conn, code)
    if hosted and not is_shared(session):
        raise SessionError('Built-in agents take their goals from players, which needs a shared word pool')
    participant = _validate_name(participant, 'agent name')
    if get_member(conn, code, participant):
        raise SessionError(f"'{participant}' is already a member of session '{code}'", 409)
    token = None if hosted else 'cat_' + secrets.token_urlsafe(32)
    conn.execute(
        'INSERT INTO session_members (session_code, participant, actor_type, token_hash, joined_at, hosted, chat_cursor) '
        'VALUES (?, ?, ?, ?, ?, ?, (SELECT COALESCE(MAX(id), 0) FROM session_messages WHERE session_code = ?))',
        (code, participant, 'agent', _hash_token(token) if token else None, _now(), int(hosted), code)
    )
    log_event(conn, code, participant, 'joined', {'actorType': 'agent'})
    conn.commit()
    return token


def member_from_token(conn, token: str):
    """Resolve an agent token to (session, member), or None."""
    if not token:
        return None
    row = conn.execute(
        'SELECT session_code, participant FROM session_members WHERE token_hash = ?',
        (_hash_token(token),)
    ).fetchone()
    if not row:
        return None
    return get_session(conn, row[0]), get_member(conn, row[0], row[1])


# ---------------------------------------------------------------- words

def is_shared(session: dict) -> bool:
    return session['collab_mode'] != 'none'


def chat_enabled(session: dict) -> bool:
    return session['collab_mode'] == 'shared_pool_chat'


def visible_words(conn, session: dict, participant: str, since: int = 0) -> list:
    """
    Words this participant can use, oldest first, as dicts {id, name, emoji, foundBy, foundAt}.
    In shared modes that is the whole pool (credited to whoever made the word first);
    otherwise only the participant's own words. Base words are not included.
    `since` returns only words that became visible after that word id.
    """
    if is_shared(session):
        rows = conn.execute(
            'SELECT MIN(id), name, emoji, participant, created_at FROM session_words '
            'WHERE session_code = ? GROUP BY name COLLATE NOCASE HAVING MIN(id) > ? ORDER BY MIN(id)',
            (session['code'], since)
        ).fetchall()
    else:
        rows = conn.execute(
            'SELECT id, name, emoji, participant, created_at FROM session_words '
            'WHERE session_code = ? AND participant = ? AND id > ? ORDER BY id',
            (session['code'], participant, since)
        ).fetchall()
    return [{'id': r[0], 'name': r[1], 'emoji': r[2], 'foundBy': r[3], 'foundAt': r[4]} for r in rows]


def inventory(conn, session: dict, participant: str) -> dict:
    """Everything the participant can combine: {casefolded name: {name, emoji, foundBy}}. Includes base words."""
    words = {_key(name): {'name': name, 'emoji': emoji, 'foundBy': None} for name, emoji in BASE_WORDS}
    for w in visible_words(conn, session, participant):
        words.setdefault(_key(w['name']), {'name': w['name'], 'emoji': w['emoji'], 'foundBy': w['foundBy']})
    return words


def goal_progress(conn, session: dict, participant: str) -> list:
    """One entry per goal word: {word, found, foundBy, foundAt}."""
    found = {_key(w['name']): w for w in visible_words(conn, session, participant)}
    base = {_key(name) for name, _ in BASE_WORDS}
    progress = []
    for word in session['goal_words']:
        hit = found.get(_key(word))
        progress.append({
            'word': word,
            'found': bool(hit) or _key(word) in base,
            'foundBy': hit['foundBy'] if hit else None,
            'foundAt': hit['foundAt'] if hit else None,
        })
    return progress


def tried_pairs(conn, session: dict, participant: str) -> set:
    """Pairs already combined in this session (by anyone in shared modes), as frozensets of casefolded names."""
    cur = conn.cursor()
    try:
        if is_shared(session):
            cur.execute('SELECT firstWord, secondWord FROM combinations WHERE sessionCode = ?', (session['code'],))
        else:
            cur.execute(
                'SELECT firstWord, secondWord FROM combinations WHERE sessionCode = ? AND username = ?',
                (session['code'], participant)
            )
    except Exception:
        return set()
    return {frozenset((_key(a), _key(b))) for a, b in cur.fetchall()}


# ---------------------------------------------------------------- combining

_word_write_lock = threading.Lock()

def combine(get_db, craft, session: dict, member: dict, first: str, second: str) -> dict:
    """
    Combine two words the participant has. `craft(first, second, username=, session_code=, actor_type=)`
    is the game's normal combine function, so caching and logging behave as in free play.
    """
    if not isinstance(first, str) or not isinstance(second, str) or not first.strip() or not second.strip():
        raise SessionError('Missing first or second word')
    participant = member['participant']

    conn = get_db()
    try:
        have = inventory(conn, session, participant)
    finally:
        conn.close()
    a, b = have.get(_key(first)), have.get(_key(second))
    missing = [w for w, hit in ((first, a), (second, b)) if not hit]
    if missing:
        raise SessionError(f"You don't have: {', '.join(missing)}", 403)

    crafted = craft(a['name'], b['name'], username=participant,
                    session_code=session['code'], actor_type=member['actor_type'])
    result, emoji = crafted.get('result') or '', crafted.get('emoji') or ''
    if not result:
        raise SessionError('The combination could not be generated, try again', 502)

    conn = get_db()
    try:
        # Check-then-insert under a lock, so when two members make the same word at the same
        # moment only the first one counts as new and reaches the goal.
        with _word_write_lock:
            is_new = _key(result) not in inventory(conn, session, participant)
            goal_reached = False
            conn.execute(
                'INSERT OR IGNORE INTO session_words (session_code, participant, name, emoji, created_at) '
                'VALUES (?, ?, ?, ?, ?)',
                (session['code'], participant, result, emoji, _now())
            )
            if is_new and _key(result) in {_key(g) for g in session['goal_words']}:
                goal_reached = True
                log_event(conn, session['code'], participant, 'goal_reached',
                          {'word': result, 'first': a['name'], 'second': b['name']})
            conn.commit()
        progress = goal_progress(conn, session, participant)
    finally:
        conn.close()

    return {
        'first': a['name'],
        'second': b['name'],
        'result': result,
        'emoji': emoji,
        'isDiscovery': bool(crafted.get('isDiscovery')),  # never made by anyone, in any session
        'isNew': is_new,                                   # new to the inventory this participant sees
        'goalReached': goal_reached,
        'goal': progress,
    }


def random_combos(get_db, craft, session: dict, member: dict, n) -> list:
    """Combine up to n random pairs from the participant's inventory, preferring pairs not tried in this session."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise SessionError('n must be a number')
    if n < 1 or n > MAX_RANDOM_COMBOS:
        raise SessionError(f'n must be between 1 and {MAX_RANDOM_COMBOS}')

    results = []
    for _ in range(n):
        conn = get_db()
        try:
            names = [w['name'] for w in inventory(conn, session, member['participant']).values()]
            tried = tried_pairs(conn, session, member['participant'])
        finally:
            conn.close()
        pair = None
        for _attempt in range(50):
            candidate = (random.choice(names), random.choice(names))
            if frozenset((_key(candidate[0]), _key(candidate[1]))) not in tried:
                pair = candidate
                break
        if pair is None:  # everything nearby has been tried; fall back to any pair
            pair = (random.choice(names), random.choice(names))
        try:
            outcome = combine(get_db, craft, session, member, pair[0], pair[1])
            outcome.pop('goal', None)
            results.append(outcome)
        except SessionError as e:
            results.append({'first': pair[0], 'second': pair[1], 'error': e.message})

    conn = get_db()
    try:
        log_event(conn, session['code'], member['participant'], 'random_combos', {'n': n})
        conn.commit()
    finally:
        conn.close()
    return results


# ---------------------------------------------------------------- messages

def list_messages(conn, session: dict, since: int = 0) -> list:
    if not chat_enabled(session):
        return []
    rows = conn.execute(
        'SELECT id, participant, actor_type, text, created_at FROM session_messages '
        'WHERE session_code = ? AND id > ? ORDER BY id',
        (session['code'], since)
    ).fetchall()
    return [{'id': r[0], 'participant': r[1], 'actorType': r[2], 'text': r[3], 'createdAt': r[4]} for r in rows]


def post_message(conn, session: dict, member: dict, text) -> dict:
    if not chat_enabled(session):
        raise SessionError('Messages are turned off in this session', 403)
    if not isinstance(text, str) or not text.strip():
        raise SessionError('Message text is empty')
    text = text.strip()[:MAX_MESSAGE_LENGTH]
    cur = conn.execute(
        'INSERT INTO session_messages (session_code, participant, actor_type, text, created_at) VALUES (?, ?, ?, ?, ?)',
        (session['code'], member['participant'], member['actor_type'], text, _now())
    )
    conn.commit()
    return {'id': cur.lastrowid, 'participant': member['participant'], 'actorType': member['actor_type'], 'text': text}


# ---------------------------------------------------------------- directing agents

def set_instruction(conn, session: dict, member: dict, agent_name, text) -> dict:
    """
    Give an agent a goal in plain language ("find Pizza"). Replaces its current goal, even
    while it is working. Empty text tells the agent to stop.
    """
    if not is_shared(session):
        raise SessionError('Players cannot direct agents in this session', 403)
    target = get_member(conn, session['code'], agent_name) if isinstance(agent_name, str) else None
    if not target or target['actor_type'] != 'agent':
        raise SessionError(f"No agent called '{agent_name}' in this session", 404)
    if not isinstance(text, str):
        raise SessionError('Missing goal text')
    text = ' '.join(text.split())
    if len(text) > MAX_INSTRUCTION_LENGTH:
        raise SessionError(f'The goal is too long (max {MAX_INSTRUCTION_LENGTH} characters)')
    conn.execute(
        'UPDATE session_members SET instruction = ?, instruction_id = instruction_id + 1, instruction_by = ? '
        'WHERE session_code = ? AND participant = ?',
        (text, member['participant'], session['code'], agent_name)
    )
    log_event(conn, session['code'], member['participant'], 'agent_instruction', {'agent': agent_name, 'text': text})
    conn.commit()
    return next(m for m in list_members(conn, session['code']) if m['participant'] == agent_name)


def sync_agent(conn, session: dict, member: dict, state: str = 'idle', finished=None, deliver: bool = True) -> dict:
    """
    The agent runner's heartbeat and inbox. Records what the agent is doing, and returns its
    current instruction and the chat messages from others since the last sync. Each message is
    delivered once; list_messages still returns the whole history.
    `finished` is the id of an instruction the agent has stopped working on. With deliver=False,
    waiting messages stay in the inbox.
    """
    if state not in AGENT_STATES:
        raise SessionError(f"state must be one of {', '.join(AGENT_STATES)}")
    if finished is not None and (isinstance(finished, bool) or not isinstance(finished, int)):
        raise SessionError('finished must be an instruction id')
    code, name = session['code'], member['participant']
    row = conn.execute(
        'SELECT instruction, instruction_id, instruction_by, instruction_finished, chat_cursor '
        'FROM session_members WHERE session_code = ? AND participant = ?', (code, name)
    ).fetchone()
    text, instruction_id, by, done, cursor = tuple(row)
    if finished is not None and done < finished <= instruction_id:
        done = finished
        log_event(conn, code, name, 'agent_goal_finished', {'instructionId': finished})
    messages = [] if state == 'offline' or not deliver else list_messages(conn, session, cursor)
    if messages:
        cursor = messages[-1]['id']
    conn.execute(
        'UPDATE session_members SET agent_state = ?, last_seen = ?, instruction_finished = ?, chat_cursor = ? '
        'WHERE session_code = ? AND participant = ?',
        (state, None if state == 'offline' else time.time(), done, cursor, code, name)
    )
    conn.commit()
    return {
        'instruction': {'id': instruction_id, 'text': text or '', 'by': by, 'finished': done >= instruction_id}
        if instruction_id else None,
        'messages': [m for m in messages if m['participant'] != name],
    }


# ---------------------------------------------------------------- state for clients

def public_session(session: dict) -> dict:
    return {
        'code': session['code'],
        'collabMode': session['collab_mode'],
        'goalWords': session['goal_words'],
        'sharedPool': is_shared(session),
        'chatEnabled': chat_enabled(session),
        'sharedCanvas': session['shared_canvas'],
    }


def session_state(conn, session: dict, member: dict, since_word: int = 0, since_message: int = 0) -> dict:
    words = visible_words(conn, session, member['participant'], since_word)
    messages = list_messages(conn, session, since_message)
    return {
        'session': public_session(session),
        'me': {'participant': member['participant'], 'actorType': member['actor_type']},
        'members': list_members(conn, session['code']),
        'words': words,
        'messages': messages,
        'goal': goal_progress(conn, session, member['participant']),
        'cursor': {
            'word': words[-1]['id'] if words else since_word,
            'message': messages[-1]['id'] if messages else since_message,
        },
    }


# ---------------------------------------------------------------- rate limit

class RateLimiter:
    """In-memory sliding window: at most `limit` units per `window` seconds for each key."""

    def __init__(self, limit: int, window: float = 60.0):
        self.limit = limit
        self.window = window
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()

    def take(self, key: str, units: int = 1) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if len(hits) + units > self.limit:
                return False
            hits.extend([now] * units)
            return True


# ---------------------------------------------------------------- routes

def _int_arg(name: str, default: int = 0) -> int:
    try:
        return int(request.args.get(name, default))
    except (TypeError, ValueError):
        return default


def request_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def load_human(get_db, code: str, participant):
    """Session + member for a human request; the participant must have joined."""
    conn = get_db()
    try:
        session = get_session(conn, code)
        member = get_member(conn, code, participant) if isinstance(participant, str) else None
    finally:
        conn.close()
    if not member:
        raise SessionError('Join the session first', 403)
    if member['actor_type'] != 'human':
        raise SessionError('Agents must use the agent API', 403)
    return session, member


def register_session_routes(app, get_db, craft, agent_combines_per_minute: int = 120, runner=None):
    """
    Attach the session and agent routes to the Flask app.
      get_db: returns a new sqlite connection
      craft:  craft(first, second, username=, session_code=, actor_type=) -> {result, emoji, isDiscovery}
      runner: the AgentRunner for hosted agents, told about new goals and chat messages
    """
    bp = Blueprint('sessions', __name__)
    limiter = RateLimiter(agent_combines_per_minute)

    @bp.errorhandler(SessionError)
    def handle_session_error(e):
        return jsonify({'error': e.message}), e.status

    body = request_body

    def load_member(code: str, participant):
        return load_human(get_db, code, participant)

    # ---- humans (same trust model as free play: the participant ID is the identity)

    @bp.route('/api/session/join', methods=['POST'])
    def join():
        data = body()
        conn = get_db()
        try:
            joined = join_session(conn, _validate_name(data.get('code'), 'session code'), data.get('participant'))
            return jsonify(session_state(conn, joined['session'], joined['member']))
        finally:
            conn.close()

    @bp.route('/api/session/<code>/state', methods=['GET'])
    def state(code):
        session, member = load_member(code, request.args.get('participant'))
        conn = get_db()
        try:
            return jsonify(session_state(conn, session, member, _int_arg('sinceWord'), _int_arg('sinceMessage')))
        finally:
            conn.close()

    @bp.route('/api/session/<code>/combine', methods=['POST'])
    def session_combine(code):
        data = body()
        session, member = load_member(code, data.get('participant'))
        return jsonify(combine(get_db, craft, session, member, data.get('first'), data.get('second')))

    @bp.route('/api/session/<code>/messages', methods=['POST'])
    def session_message(code):
        data = body()
        session, member = load_member(code, data.get('participant'))
        conn = get_db()
        try:
            message = post_message(conn, session, member, data.get('text'))
        finally:
            conn.close()
        if runner:
            runner.wake_session(code)
        return jsonify(message)

    @bp.route('/api/session/<code>/agents/<agent_name>/instruction', methods=['POST'])
    def agent_instruction(code, agent_name):
        data = body()
        session, member = load_member(code, data.get('participant'))
        conn = get_db()
        try:
            agent = set_instruction(conn, session, member, agent_name, data.get('text'))
            hosted = conn.execute('SELECT hosted FROM session_members WHERE session_code = ? AND participant = ?',
                                  (code, agent_name)).fetchone()[0]
        finally:
            conn.close()
        if runner and hosted:
            runner.wake(code, agent_name)
        return jsonify(agent)

    # ---- agents (token in the Authorization header; the token fixes session and identity)

    def agent_route(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            header = request.headers.get('Authorization', '')
            token = header[7:].strip() if header.lower().startswith('bearer ') else ''
            conn = get_db()
            try:
                found = member_from_token(conn, token)
            finally:
                conn.close()
            if not found:
                raise SessionError('Invalid or missing agent token', 401)
            return fn(found[0], found[1], *args, **kwargs)
        return wrapper

    @bp.route('/api/agent/goal', methods=['GET'])
    @agent_route
    def agent_goal(session, member):
        conn = get_db()
        try:
            return jsonify({
                'session': public_session(session),
                'me': member['participant'],
                'members': list_members(conn, session['code']),
                'goal': goal_progress(conn, session, member['participant']),
                'wordCount': len(inventory(conn, session, member['participant'])),
            })
        finally:
            conn.close()

    @bp.route('/api/agent/sync', methods=['POST'])
    @agent_route
    def agent_sync(session, member):
        data = body()
        conn = get_db()
        try:
            return jsonify(sync_agent(conn, session, member, data.get('state', 'idle'), data.get('finished')))
        finally:
            conn.close()

    @bp.route('/api/agent/words', methods=['GET'])
    @agent_route
    def agent_words(session, member):
        """List or search available words. ?q= filters by substring, newest first."""
        query = _key(request.args.get('q', ''))
        limit = max(1, min(_int_arg('limit', DEFAULT_WORD_LIMIT), MAX_WORD_LIMIT))
        conn = get_db()
        try:
            words = list(inventory(conn, session, member['participant']).values())
        finally:
            conn.close()
        words.reverse()  # newest first, base words last
        if query:
            words = [w for w in words if query in _key(w['name'])]
        return jsonify({'total': len(words), 'words': words[:limit]})

    @bp.route('/api/agent/combine', methods=['POST'])
    @agent_route
    def agent_combine(session, member):
        if not limiter.take(f"{session['code']}/{member['participant']}"):
            raise SessionError('Rate limit reached, slow down', 429)
        data = body()
        return jsonify(combine(get_db, craft, session, member, data.get('first'), data.get('second')))

    @bp.route('/api/agent/random-combos', methods=['POST'])
    @agent_route
    def agent_random_combos(session, member):
        n = body().get('n', 1)
        try:
            units = max(1, int(n))
        except (TypeError, ValueError):
            units = 1
        if units <= MAX_RANDOM_COMBOS and not limiter.take(f"{session['code']}/{member['participant']}", units):
            raise SessionError('Rate limit reached, slow down', 429)
        results = random_combos(get_db, craft, session, member, n)
        conn = get_db()
        try:
            progress = goal_progress(conn, session, member['participant'])
        finally:
            conn.close()
        return jsonify({'results': results, 'goal': progress})

    @bp.route('/api/agent/notes', methods=['GET'])
    @agent_route
    def agent_read_notes(session, member):
        conn = get_db()
        try:
            return jsonify({'enabled': chat_enabled(session),
                            'notes': list_messages(conn, session, _int_arg('since'))})
        finally:
            conn.close()

    @bp.route('/api/agent/notes', methods=['POST'])
    @agent_route
    def agent_write_note(session, member):
        conn = get_db()
        try:
            return jsonify(post_message(conn, session, member, body().get('text')))
        finally:
            conn.close()

    app.register_blueprint(bp)
    return bp
