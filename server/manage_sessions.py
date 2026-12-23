"""
Create and inspect study sessions from the command line.

    python manage_sessions.py create pilot1 --collab shared_pool_chat --goals "Dragon,Volcano"
    python manage_sessions.py create pilot2 --collab shared_pool --shared-canvas
    python manage_sessions.py create pilot3 --collab shared_pool_chat --agents "bot1,bot2"
    python manage_sessions.py add-agent pilot1 bot1      # the backend runs it, nothing else to start
    python manage_sessions.py add-agent pilot1 mybot --external   # run it yourself: prints an API token once
    python manage_sessions.py list
    python manage_sessions.py show pilot1

Uses global.db next to this file unless --db or INFINITECATS_DB says otherwise.
Players join with a link like  https://<site>/?user=<participant>&session=<code>
"""
import argparse
import os
import sqlite3
import sys

import sessions


def default_db() -> str:
    return os.environ.get('INFINITECATS_DB') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'global.db')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--db', default=default_db(), help='SQLite database file')
    sub = parser.add_subparsers(dest='command', required=True)

    create = sub.add_parser('create', help='create a session')
    create.add_argument('code', help='session code that players put in their link')
    create.add_argument('--collab', default='none', choices=sessions.COLLAB_MODES)
    create.add_argument('--goals', default='', help='comma-separated goal words, e.g. "Dragon,Volcano"')

    create.add_argument('--shared-canvas', action='store_true',
                        help='everyone shares the same 2D scratch area (needs a shared-pool mode)')

    create.add_argument('--agents', default='', help='comma-separated names of agents to add, e.g. "bot1,bot2"')

    agent = sub.add_parser('add-agent', help='add an agent to a session')
    agent.add_argument('--external', action='store_true',
                       help='the agent runs outside the backend and uses the agent API; prints its token')
    agent.add_argument('code')
    agent.add_argument('name', help="the agent's participant name, e.g. bot1")

    sub.add_parser('list', help='list sessions')

    show = sub.add_parser('show', help='show one session: members, goal progress, word and message counts')
    show.add_argument('code')

    args = parser.parse_args(argv)
    conn = sqlite3.connect(args.db)
    try:
        sessions.init_tables(conn)
        if args.command == 'create':
            goals = [g.strip() for g in args.goals.split(',') if g.strip()]
            s = sessions.create_session(conn, args.code, args.collab, goals, args.shared_canvas)
            print(f"Created session '{s['code']}' (collab: {s['collab_mode']}, goals: {', '.join(s['goal_words']) or 'none'}, "
                  f"shared canvas: {'yes' if s['shared_canvas'] else 'no'})")
            for name in [a.strip() for a in args.agents.split(',') if a.strip()]:
                sessions.add_agent(conn, args.code, name, hosted=True)
                print(f"Added agent '{name}'")
            print(f"Join link: ?user=<participant>&session={s['code']}")
        elif args.command == 'add-agent':
            token = sessions.add_agent(conn, args.code, args.name, hosted=not args.external)
            print(f"Added agent '{args.name}' to session '{args.code}'.")
            if token:
                print('API token (shown only once, store it now):')
                print(token)
            else:
                print('The backend runs it: players can give it a goal in the game.')
        elif args.command == 'list':
            rows = sessions.list_sessions(conn)
            if not rows:
                print('No sessions yet.')
            for s in rows:
                members = sessions.list_members(conn, s['code'])
                print(f"{s['code']:20s} {s['collab_mode']:18s} canvas: {'shared' if s['shared_canvas'] else 'own':6s} members: {len(members):3d}  "
                      f"goals: {', '.join(s['goal_words']) or '-'}")
        elif args.command == 'show':
            s = sessions.get_session(conn, args.code)
            print(f"Session '{s['code']}'  collab: {s['collab_mode']}  canvas: {'shared' if s['shared_canvas'] else 'own'}  created: {s['created_at']}")
            members = sessions.list_members(conn, s['code'])
            print(f"Members ({len(members)}):")
            for m in members:
                words = sessions.visible_words(conn, s, m['participant'])
                progress = sessions.goal_progress(conn, s, m['participant'])
                found = [g['word'] for g in progress if g['found']]
                print(f"  {m['participant']:20s} {m['actorType']:6s} words visible: {len(words):4d}  "
                      f"goals found: {len(found)}/{len(progress)} {', '.join(found)}")
                if m.get('agent'):
                    a = m['agent']
                    turns, tokens_in, tokens_out = conn.execute(
                        'SELECT COUNT(completion_tokens), COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(completion_tokens), 0) '
                        'FROM session_agent_turns WHERE session_code = ? AND participant = ?', (s['code'], m['participant'])).fetchone()
                    if turns:
                        print(f"  {'':20s} {turns} model turns, {tokens_in:,} tokens in, {tokens_out:,} out")
                    print(f"  {'':20s} {a['state']}" + (f", goal from {a['goalBy']}: {a['goal']}" if a['goal'] else ''))
            n_msgs = conn.execute('SELECT COUNT(*) FROM session_messages WHERE session_code = ?', (s['code'],)).fetchone()[0]
            print(f"Messages: {n_msgs}")
    except sessions.SessionError as e:
        print(f'Error: {e.message}', file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
