"""
Shared canvas: the 2D scratch area, synchronized between the players of a session.

Each card is a row in session_canvas. Every change gets the session's next version number,
and clients poll for "everything since version N". While someone drags a card, their client
sends its position several times a second with dragging=true, so the others see it move.

Merging two cards happens here, not in the browser: the server claims both cards before it
calls the LLM, so two players cannot use the same card at once, and a failed merge or a
closed browser does not leave a card stuck.
"""
import math
import time

from flask import Blueprint, jsonify, request

from sessions import (SessionError, _key, combine, inventory, load_human, log_event, request_body)

MAX_CARDS = 500
MAX_OPS = 100
MAX_ID_LENGTH = 40
MAX_COORDINATE = 100_000
# A merge that has been "loading" for longer than this was interrupted (e.g. server restart)
LOADING_TIMEOUT_S = 120


def _coordinate(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SessionError('Card positions must be numbers')
    return max(-MAX_COORDINATE, min(MAX_COORDINATE, value))


def _card_id(value) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_ID_LENGTH:
        raise SessionError('Invalid card id')
    return value


def _require_canvas(session: dict):
    if not session['shared_canvas']:
        raise SessionError('This session does not have a shared canvas', 403)


def _is_loading(loading_at) -> bool:
    return loading_at is not None and time.time() - loading_at < LOADING_TIMEOUT_S


def _next_version(conn, code: str) -> int:
    return conn.execute('SELECT COALESCE(MAX(version), 0) + 1 FROM session_canvas WHERE session_code = ?',
                        (code,)).fetchone()[0]


def _get_card(conn, code: str, box_id: str):
    """The live card {title, emoji, loading}, or None if it does not exist or was removed."""
    row = conn.execute('SELECT title, emoji, loading_at FROM session_canvas '
                       'WHERE session_code = ? AND box_id = ? AND deleted = 0', (code, box_id)).fetchone()
    return {'title': row[0], 'emoji': row[1], 'loading': _is_loading(row[2])} if row else None


def canvas_since(conn, session: dict, since: int = 0) -> dict:
    """
    Cards that changed after version `since`, including removed ones. With since=0 the result is
    the complete canvas ("full"): cards that are not listed do not exist.
    """
    _require_canvas(session)
    rows = conn.execute(
        'SELECT box_id, title, emoji, x, y, held_by, loading_at, deleted, version FROM session_canvas '
        'WHERE session_code = ? AND version > ? ORDER BY version', (session['code'], since)
    ).fetchall()
    version = rows[-1][8] if rows else since
    cards = [{'id': r[0], 'title': r[1], 'emoji': r[2], 'left': r[3], 'top': r[4], 'heldBy': r[5],
              'loading': _is_loading(r[6]), 'deleted': bool(r[7]), 'version': r[8]} for r in rows]
    if since <= 0:
        cards = [c for c in cards if not c['deleted']]
    return {'full': since <= 0, 'version': version, 'cards': cards}


def apply_ops(conn, session: dict, member: dict, ops) -> int:
    """
    Apply a list of changes in one transaction and return the new version:
      {type: 'add',  id, title, left, top}
      {type: 'move', id, left, top, dragging}   dragging=true while the card is still being dragged
    Moving a card that no longer exists is ignored: someone else may just have merged it.
    """
    _require_canvas(session)
    if not isinstance(ops, list) or not ops or len(ops) > MAX_OPS or not all(isinstance(o, dict) for o in ops):
        raise SessionError(f'ops must be a list of 1 to {MAX_OPS} changes')
    code, who = session['code'], member['participant']

    conn.execute('BEGIN IMMEDIATE')
    try:
        version = _next_version(conn, code)
        words = None
        for op in ops:
            box_id = _card_id(op.get('id'))
            x, y = _coordinate(op.get('left')), _coordinate(op.get('top'))
            if op.get('type') == 'add':
                # the name and emoji come from the word pool, not from the client
                words = words if words is not None else inventory(conn, session, who)
                word = words.get(_key(op['title'])) if isinstance(op.get('title'), str) else None
                if not word:
                    raise SessionError(f"You don't have: {op.get('title')}", 403)
                count = conn.execute('SELECT COUNT(*) FROM session_canvas WHERE session_code = ? AND deleted = 0',
                                     (code,)).fetchone()[0]
                if count >= MAX_CARDS:
                    raise SessionError(f'The canvas is full ({MAX_CARDS} cards)', 409)
                added = conn.execute(
                    'INSERT OR IGNORE INTO session_canvas (session_code, box_id, title, emoji, x, y, version) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)', (code, box_id, word['name'], word['emoji'], x, y, version)
                ).rowcount
                if added:
                    log_event(conn, code, who, 'canvas_add', {'id': box_id, 'word': word['name'], 'x': x, 'y': y})
            elif op.get('type') == 'move':
                dragging = bool(op.get('dragging'))
                moved = conn.execute(
                    'UPDATE session_canvas SET x = ?, y = ?, held_by = ?, version = ? '
                    'WHERE session_code = ? AND box_id = ? AND deleted = 0',
                    (x, y, who if dragging else None, version, code, box_id)
                ).rowcount
                if moved and not dragging:  # log where cards end up, not every frame of a drag
                    log_event(conn, code, who, 'canvas_move', {'id': box_id, 'x': x, 'y': y})
            else:
                raise SessionError("Each change needs type 'add' or 'move'")
            version += 1
        conn.commit()
        return version - 1
    except BaseException:
        conn.rollback()
        raise


def merge(get_db, craft, session: dict, member: dict, target, dropped=None, word=None) -> dict:
    """
    Merge onto the card `target`: either another card (`dropped`) or a word from the resource
    list (`word`). The target card becomes the result. Returns the same data as combine().
    """
    _require_canvas(session)
    target = _card_id(target)
    dropped = _card_id(dropped) if dropped is not None else None
    if dropped == target:
        raise SessionError('Cannot merge a card with itself')
    code = session['code']

    conn = get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        first = _get_card(conn, code, target)
        second = _get_card(conn, code, dropped) if dropped else None
        if not first or first['loading'] or (dropped and (not second or second['loading'])):
            conn.rollback()
            raise SessionError('Someone else just used that card', 409)
        version = _next_version(conn, code)
        conn.execute('UPDATE session_canvas SET loading_at = ?, held_by = NULL, version = ? '
                     'WHERE session_code = ? AND box_id = ?', (time.time(), version, code, target))
        if dropped:
            conn.execute('UPDATE session_canvas SET deleted = 1, held_by = NULL, version = ? '
                         'WHERE session_code = ? AND box_id = ?', (version + 1, code, dropped))
        conn.commit()
    finally:
        conn.close()

    outcome = None
    try:
        outcome = combine(get_db, craft, session, member, first['title'], second['title'] if second else word)
        return outcome
    finally:
        # Runs on failure too: then both cards come back as they were
        conn = get_db()
        try:
            conn.execute('BEGIN IMMEDIATE')
            version = _next_version(conn, code)
            title, emoji = (outcome['result'], outcome['emoji']) if outcome else (first['title'], first['emoji'])
            conn.execute('UPDATE session_canvas SET title = ?, emoji = ?, loading_at = NULL, version = ? '
                         'WHERE session_code = ? AND box_id = ?', (title, emoji, version, code, target))
            if outcome:
                log_event(conn, code, member['participant'], 'canvas_merge',
                          {'target': target, 'dropped': dropped, 'first': outcome['first'],
                           'second': outcome['second'], 'result': outcome['result']})
            elif dropped:
                conn.execute('UPDATE session_canvas SET deleted = 0, version = ? '
                             'WHERE session_code = ? AND box_id = ?', (version + 1, code, dropped))
            conn.commit()
        finally:
            conn.close()


def register_canvas_routes(app, get_db, craft):
    bp = Blueprint('canvas', __name__)

    @bp.errorhandler(SessionError)
    def handle_session_error(e):
        return jsonify({'error': e.message}), e.status

    @bp.route('/api/session/<code>/canvas', methods=['GET'])
    def get_canvas(code):
        session, _member = load_human(get_db, code, request.args.get('participant'))
        try:
            since = int(request.args.get('since', 0))
        except ValueError:
            since = 0
        conn = get_db()
        try:
            return jsonify(canvas_since(conn, session, since))
        finally:
            conn.close()

    @bp.route('/api/session/<code>/canvas', methods=['POST'])
    def change_canvas(code):
        data = request_body()
        session, member = load_human(get_db, code, data.get('participant'))
        conn = get_db()
        try:
            return jsonify({'version': apply_ops(conn, session, member, data.get('ops'))})
        finally:
            conn.close()

    @bp.route('/api/session/<code>/canvas/merge', methods=['POST'])
    def merge_cards(code):
        data = request_body()
        session, member = load_human(get_db, code, data.get('participant'))
        return jsonify(merge(get_db, craft, session, member, data.get('target'), data.get('dropped'), data.get('word')))

    app.register_blueprint(bp)
    return bp
