"""
API behind the quick session making page (/sessions): create sessions, change goal words, add agents.

Every request needs the password from SESSION_PAGE_PWD (server/.env) in the Authorization header.
Without that setting the whole API is off, because it can start agents that cost money.
"""
import hmac
import os
import re
import secrets
import time
from functools import wraps

from flask import Blueprint, jsonify, request

import sessions
from sessions import SessionError, request_body

MIN_PASSWORD_LENGTH = 10
MAX_AGENTS = 10
MAX_GOAL_WORDS = 50
LISTED_SESSIONS = 50
# Codes and names end up in links, so keep them to characters that need no escaping
SAFE_NAME = re.compile(r'[A-Za-z0-9_-]{1,40}')
CODE_ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'  # without look-alikes such as l/1 and o/0


def _safe_name(value, what: str) -> str:
    value = value.strip() if isinstance(value, str) else ''
    if not SAFE_NAME.fullmatch(value):
        raise SessionError(f'{what} can only use letters, numbers, - and _ (up to 40 characters)')
    return value


def _goal_words(value) -> list:
    if not isinstance(value, list) or not all(isinstance(w, str) for w in value):
        raise SessionError('goalWords must be a list of words')
    words = [w.strip() for w in value if w.strip()]
    if len(words) > MAX_GOAL_WORDS or any(len(w) > sessions.MAX_NAME_LENGTH for w in words):
        raise SessionError(f'Use at most {MAX_GOAL_WORDS} goal words of up to {sessions.MAX_NAME_LENGTH} characters')
    return words


def _new_code(conn) -> str:
    while True:
        code = ''.join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        if not conn.execute('SELECT 1 FROM sessions WHERE code = ?', (code,)).fetchone():
            return code


def _next_agent_name(taken: set) -> str:
    return next(f'bot{i}' for i in range(1, 1000) if f'bot{i}' not in taken)


def describe(conn, session: dict) -> dict:
    """A session as the page shows it. With separate inventories, progress is per player."""
    code, shared = session['code'], sessions.is_shared(session)
    members = sessions.list_members(conn, code)
    if not shared:
        for m in members:
            m['goalsFound'] = sum(g['found'] for g in sessions.goal_progress(conn, session, m['participant']))
    return {
        **sessions.public_session(session),
        'createdAt': session['created_at'],
        'members': members,
        'goal': sessions.goal_progress(conn, session, '') if shared else None,
        'wordCount': len(sessions.visible_words(conn, session, '')) if shared else None,
        'messageCount': conn.execute('SELECT COUNT(*) FROM session_messages WHERE session_code = ?', (code,)).fetchone()[0],
    }


def register_session_page_routes(app, get_db, password=None):
    """`password` defaults to SESSION_PAGE_PWD, read on each request."""
    bp = Blueprint('session_page', __name__, url_prefix='/api/sessions')

    @bp.errorhandler(SessionError)
    def handle_session_error(e):
        return jsonify({'error': e.message}), e.status

    def password_route(fn):
        """Check the password, then call fn with an open connection."""
        @wraps(fn)
        def wrapper(*args, **kwargs):
            expected = password if password is not None else os.environ.get('SESSION_PAGE_PWD', '')
            if len(expected) < MIN_PASSWORD_LENGTH:
                raise SessionError(f'The quick session making page is off. Set SESSION_PAGE_PWD (at least {MIN_PASSWORD_LENGTH} characters) '
                                   'in server/.env and restart the backend.', 503)
            header = request.headers.get('Authorization', '')
            given = header[7:] if header.startswith('Bearer ') else ''
            if not hmac.compare_digest(given.encode(), expected.encode()):
                time.sleep(0.5)  # slows down guessing
                raise SessionError('Wrong password', 401)
            conn = get_db()
            try:
                return jsonify(fn(conn, *args, **kwargs))
            finally:
                conn.close()
        return wrapper

    @bp.route('', methods=['GET'])
    @password_route
    def index(conn):
        newest = sessions.list_sessions(conn)[::-1][:LISTED_SESSIONS]
        return {'sessions': [describe(conn, s) for s in newest]}

    @bp.route('', methods=['POST'])
    @password_route
    def create(conn):
        data = request_body()
        # Check everything first, so a mistake does not leave a half-made session behind
        code = _safe_name(data['code'], 'The session code') if data.get('code') else _new_code(conn)
        mode, goals = data.get('collabMode', 'none'), _goal_words(data.get('goalWords', []))
        count = data.get('agents', 0)
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_AGENTS:
            raise SessionError(f'agents must be a number from 0 to {MAX_AGENTS}')
        if count and mode == 'none':
            raise SessionError('Agents need a shared word pool')
        session = sessions.create_session(conn, code, mode, goals, bool(data.get('sharedCanvas')))
        for i in range(count):
            sessions.add_agent(conn, code, f'bot{i + 1}', hosted=True)
        return describe(conn, session)

    @bp.route('/<code>/goals', methods=['POST'])
    @password_route
    def set_goals(conn, code):
        return describe(conn, sessions.set_goal_words(conn, code, _goal_words(request_body().get('goalWords'))))

    @bp.route('/<code>/agents', methods=['POST'])
    @password_route
    def add_agent(conn, code):
        session, members = sessions.get_session(conn, code), sessions.list_members(conn, code)
        if sum(m['actorType'] == 'agent' for m in members) >= MAX_AGENTS:
            raise SessionError(f'A session can have at most {MAX_AGENTS} agents')
        name = request_body().get('name')
        name = _safe_name(name, 'The agent name') if name else _next_agent_name({m['participant'] for m in members})
        sessions.add_agent(conn, code, name, hosted=True)
        return describe(conn, session)

    app.register_blueprint(bp)
    return bp
