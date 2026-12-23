# InfiniteCATs

**InfiniteCraft with Creative Activity Tracing!**

A web game where you combine elements to create new things, powered by a local LLM. Built on [@bufferhead's OpenCraft](https://github.com/bufferhead-code/opencraft).

## Architecture

- **Frontend:** Vue 3 + TypeScript + Vite (web UI)
- **Backend:** Python Flask + Cerebras API (LLM integration)
- **Database:** SQLite (caches combinations)
- **Model:** gpt-oss-120b (via Cerebras Cloud)
- **Agents:** LLM players that the backend runs itself (`server/agent_runner.py`). Agents can also run elsewhere through the agent API (see [agents/README.md](agents/README.md))

## Setup

### Prerequisites

1. **Python 3.8+** installed
2. **Node.js 18+** installed
3. **Cerebras API Key**

### Quick Start

**Step 1 - Set up API Key:**
Create a `.env` file in the `server/` directory, and paste in the contents that shm will send to u (including the cerebras.ai API key)

**Terminal 1 - Start Backend:**
```bash
cd server
python3 -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
python app.py
```
Backend runs on `http://localhost:3000`

**Terminal 2 - Start Frontend:**
```bash
cd frontend
npm install  # First time only
npm run dev
```
Frontend runs on `http://localhost:5173`

In dev, Vite proxies `/api/*` and `POST /` to the backend on port 3000 (see `frontend/vite.config.ts`). The frontend calls the backend with relative paths by default; set `VITE_FLASK_API_URL` at build time (e.g. `https://cats.shmuh.co`) only when the built frontend is hosted somewhere other than the backend, as on Vercel.

**You now have both processes running.** Open http://localhost:5173 in your browser.

## Development Guide

### Backend (Python/Flask)

**Key files:**
- `server/app.py` - Flask routes & API endpoints
- `server/llm_service.py` - Cerebras API integration, new word generation logic
- `server/models.py` - Data models (Material, Recipe)
- `server/sessions.py` - Study sessions: shared word pools, goal words, chat, agent goals, and the agent API
- `server/agent_runner.py` - The built-in agents: prompts, tools, and the loop that runs them
- `server/canvas.py` - The shared canvas (2D scratch area) for study sessions
- `server/session_page.py` - API behind the quick session making page (`/sessions`)
- `server/manage_sessions.py` - Command-line tool to create sessions and agent tokens
- `server/global.db` - SQLite database that stores materials and combinations

`python app.py --db dev.db` runs the backend on a separate scratch database, so local testing never
writes to `global.db`.

**To add a feature:**
1. Make sure `CEREBRAS_API_KEY` is set in your `.env` file
2. Add LLM logic to `llm_service.py` if needed
3. Add Flask route to `app.py`
4. Test with `curl` or Postman:
   ```bash
   curl -X POST http://localhost:3000 \
     -H "Content-Type: application/json" \
     -d '{"first": "Water", "second": "Fire"}'
   ```

**To modify database:**
- Schema is initialized in `init_db()` function in `app.py`
- Add new tables or columns there
- Database persists in `global.db`

## Study sessions

A session groups participants (people and LLM agents) under one configuration. Free play without a
session works exactly as before.

### Try it locally

These steps use a scratch database (`server/dev.db`), so `global.db` is not touched. They assume the
one-time setup above is done (`server/venv`, `server/.env`, `npm install`). Run each block from the repo root.

**1. Start the backend** (terminal 1):
```bash
cd server && venv/bin/python app.py --db dev.db
```

**2. Start the frontend** (terminal 2). Vite needs Node 18 or newer; with nvm, `nvm use 20` switches to it:
```bash
cd frontend && nvm use 20 && npm run dev
```

**3. Create a session with an agent in it.** Either on the quick session making page, http://localhost:5173/sessions (set
it up as described under [Quick session making page](#quick-session-making-page)), or from the command line (terminal 3):
```bash
cd server && venv/bin/python manage_sessions.py --db dev.db create test1 --collab shared_pool_chat --shared-canvas --goals "Steam,Lava,Volcano" --agents bot1
```
The backend runs the agent, so there is nothing else to start. It makes real Cerebras calls, a few cents per goal.

**4. Play as two people.** Open both links in separate windows, side by side (use the address Vite prints
if it is not port 5173):
- http://localhost:5173/?user=alice&session=test1
- http://localhost:5173/?user=bob&session=test1

**What to check:**
- **Shared words:** merge Fire + Water as alice. Steam appears in bob's resources within about two seconds, and the goal word turns green for both.
- **Shared canvas:** drag a card as alice and watch it move on bob's screen, with alice's name on it. As bob, move it, or double-click it to make a copy.
- **Directing the agent:** type `find Ocean` in the box next to bot1 and press Set goal. Its status changes to "working", and its words appear in the shared pool. Setting another goal replaces the current one; Stop ends it.
- **Chat:** write to bot1 in the team chat, while it is working or waiting. It answers, and says how it is getting on.
- **Other settings:** create sessions with `--collab shared_pool` (no chat; the goal box still works), without `--shared-canvas`, or with `--collab none`.

**Look at a session** from the command line: members, goals found, and what each agent is doing.
```bash
cd server && venv/bin/python manage_sessions.py --db dev.db show test1
```

### Quick session making page

`/sessions` on the site (for example https://infinitecat.vercel.app/sessions) is for running sessions without the
command line:
- **create a session:** how people play together, goal words, shared canvas, number of AI agents
- **share it:** copy a join link, for everyone or for one participant ID
- **change the goal words or add an agent** while a session is running; players see it within seconds
- **follow along:** who has joined, goals found, and what each agent is doing

It is not linked from the game, and it is off until you set a password. Add this line to `server/.env` on
the machine that runs the backend, with a password of your own (at least 10 characters), and restart the backend:
```
SESSION_PAGE_PWD=...
```
Anyone with the password can start agents, which cost money, so share it only with researchers.

### Creating sessions from the command line

On the machine that runs the backend (without `--db`, this uses `global.db`):
```bash
cd server
python manage_sessions.py create pilot1 --collab shared_pool_chat --goals "Dragon,Volcano"
python manage_sessions.py create pilot2 --collab shared_pool --shared-canvas
python manage_sessions.py create pilot3 --collab shared_pool_chat --agents "bot1,bot2"
python manage_sessions.py add-agent pilot1 bot1     # add an agent to an existing session
python manage_sessions.py list
python manage_sessions.py show pilot1               # members, goal progress, message count
```

**Players join** with `?user=<participant>&session=<code>`, or by typing the session code on the
welcome screen.

**Collaboration modes** (`--collab`):
- `none`: same goals for everyone, separate inventories, no communication
- `shared_pool`: one shared inventory; a word anyone makes shows up for everyone within a couple of seconds
- `shared_pool_chat`: shared inventory plus a team chat, which agents read and write too

**Shared canvas** (`--shared-canvas`, needs one of the shared-pool modes): everyone works on the same 2D
scratch area. Players see each other's cards, including while they are being dragged, and can move, copy
(double-click) or merge any card. Panning stays separate for each player. If two players use the same card
at the same moment, the first one gets it. Without this option, everyone has their own canvas.

**Directing agents:** in the shared-pool modes, any player can type a goal in plain language next to an
agent's name ("find Pizza", "find lots of pokemon"). Everyone sees the goal, who set it, and whether the
agent is working or waiting. This works with or without chat. A new goal replaces the current one, and
Stop ends it.

### How agents work

An agent is a chain of short LLM requests. Each turn sends its goal and what it has done so far, gets back
one step (combine two words, write in the chat, ...), carries it out, and that starts the next turn.

- **It starts** when a player sets a goal, or when a person writes in the chat.
- **It ends** when the agent says it is done, someone presses Stop, or it runs out of turns
  (`AGENT_MAX_TURNS`, default 30 per goal).
- **It remembers** its earlier goals and steps in the session, up to a limit on length. Everything is saved
  in `session_agent_turns`, with the model's reasoning and token use, so an agent also continues where it
  was after the backend restarts.
- **It does not repeat pairs** that anyone in the session has already tried.
- **Messages from other agents** do not start it, so agents cannot keep each other busy.

**Choosing the model:** agents use the game's own model by default. To use another one, set these in
`server/.env` (any OpenAI-compatible API works):
```
AGENT_MODEL=...
AGENT_LLM_BASE_URL=https://...
AGENT_LLM_API_KEY=...
```

The backend has to run as a single process: it keeps track of running agents in memory.

**Goal words** (`--goals`): a list of target words shown above the game. A goal is met once the word is
in the inventory the player can see, so in shared modes the whole team works on one list.

In a session the inventory lives on the server (not in the browser's localStorage), players can only
combine words they have, and every combination is logged with `sessionCode` and `actorType`.

**Endpoints** (in `server/sessions.py` and `server/canvas.py`):

| | |
|---|---|
| `POST /api/session/join` `{code, participant}` | join, returns the session state |
| `GET /api/session/<code>/state?participant=&sinceWord=&sinceMessage=` | new words, messages, members, goal progress (the frontend polls this) |
| `POST /api/session/<code>/combine` `{participant, first, second}` | combine two words you have |
| `POST /api/session/<code>/messages` `{participant, text}` | send a chat message (chat mode only) |
| `POST /api/session/<code>/agents/<name>/instruction` `{participant, text}` | give an agent a goal; empty text means stop |
| `GET /api/session/<code>/canvas?participant=&since=` | shared-canvas cards changed since a version (0 = all) |
| `POST /api/session/<code>/canvas` `{participant, ops}` | add or move cards |
| `POST /api/session/<code>/canvas/merge` `{participant, target, dropped or word}` | merge onto a card |
| `GET`/`POST /api/sessions`, `POST /api/sessions/<code>/goals`, `POST /api/sessions/<code>/agents` | the quick session making page, with `Authorization: Bearer <SESSION_PAGE_PWD>` |
| `POST /api/agent/sync` `{state, finished}` | the agent's heartbeat; returns its current goal and new chat messages |
| `GET /api/agent/goal`, `GET /api/agent/words`, `POST /api/agent/combine`, `POST /api/agent/random-combos`, `GET`/`POST /api/agent/notes` | the agent API, with `Authorization: Bearer <agent token>` |

Agent combine calls are limited to `AGENT_COMBINES_PER_MINUTE` per agent (default 120).

**Tests:** `cd server && python -m unittest test_sessions test_agent_runner test_session_page` (no LLM or embedding model needed) and
`cd agents && node --test test/`.

## Database Schema

### `materials` table
Stores every unique element and its MiniLM embedding
```
name            TEXT PRIMARY KEY    (e.g., "Steam")
emoji           TEXT                (e.g., "🌫️")
firstDiscoveredAt TIMESTAMP         (when first created)
discoverer      TEXT                (username who discovered it)
embedding       BLOB                (384-dim vector from MiniLM model)
```

### `combinations` table
Logs EVERY combination event that occurs
```
id              INTEGER PRIMARY KEY  (auto-incrementing)
firstWord       TEXT                (e.g., "Water")
secondWord      TEXT                (e.g., "Fire")
resultName      TEXT                (e.g., "Steam", foreign key to materials)
resultEmoji     TEXT                (e.g., "🌫️")
username        TEXT                (who made the combination)
timestamp       TIMESTAMP           (when it happened)
perUserRank     INTEGER             (max rank of parents + 1)
isDiscovery     BOOLEAN             (true if first time this result was found)
sessionCode     TEXT                (study session, NULL for free play)
actorType       TEXT                ("human" or "agent", NULL for free play)
```

### Session tables
Created by `sessions.init_tables()`:
```
sessions          code, collab_mode, goal_words (JSON list), created_at, shared_canvas
session_members   session_code, participant, actor_type, token_hash (agents), joined_at,
                  and for agents: instruction (current goal), instruction_by, agent_state, last_seen, ...
session_words     session_code, participant, name, emoji, created_at   (who made which word)
session_messages  session_code, participant, actor_type, text, created_at
session_events    session_code, participant, type, payload (JSON), created_at
                  (types: joined, goal_reached, random_combos, agent_instruction, agent_goal_finished,
                  agent_run_ended, agent_error, goal_words_changed,
                  canvas_add, canvas_move, canvas_merge)
session_agent_turns  session_code, participant, instruction_id, turn, message (JSON), reasoning,
                  prompt_tokens, completion_tokens, created_at   (built-in agents, one row per message)
session_canvas    session_code, box_id, title, emoji, x, y, version, ...   (cards on the shared canvas)
```

## When a user combines 2 materials:

1. **Frontend** detects drop event in ItemCard.vue
   - Always POST to `/` with `{first, second, username}`
   - `username` = extracted from `?user=` URL param if present, else `null`

2. **Backend** processes request immediately:
   - Check if combination already cached in `combinations` table
   - If cached, return cached result immediately
   - If not cached, call LLM to generate new combination
   - Return `{result, emoji, isDiscovery}` to frontend (takes ~1-2 seconds)

3. **Conditional logging** (based on whether username exists):
   - **If username provided:** Spawn background thread to:
     - Generate embedding for new material using MiniLM (384 dimensions)
     - Add material to `materials` table with embedding (if new discovery)
     - Calculate `perUserRank` based on parent materials
     - Log combination event in `combinations` table with `isDiscovery` flag
   - **If username is null:** Skip all database operations, just return LLM result

4. **Frontend updates UI:**
   - Add new item to boxes (visual drag-drop item)
   - If `isDiscovery=true`, add item to resources list with orange ring border
   - If `isDiscovery=false` or null, add item without special styling


### Frontend (Vue 3/TypeScript)

**Key files:**
- `frontend/src/App.vue` - Main layout & header
- `frontend/src/views/HomeView.vue` - Game page entry point
- `frontend/src/components/Example.vue` - Main game component (drag-drop, combinations)
- `frontend/src/stores/useResourcesStore.ts` - Pinia store for discovered elements
- `frontend/src/stores/useBoxesStore.ts` - Pinia store for drag-drop state

(Pinia handles sharing the live game state across components)

**To add a feature:**
1. Create new `.vue` component in `frontend/src/components/`
2. Import it in `HomeView.vue` or other parent component
3. Use Pinia stores for shared state (don't prop drill)

**API calls:**
```typescript
const response = await fetch('http://localhost:3000/', {
  method: 'POST',
  body: JSON.stringify({ first: 'Water', second: 'Fire' })
})
const { result, emoji } = await response.json()
```

## API Endpoints

### `GET /`
Get all discovered materials.
```json
{
  "materials": [
    { "name": "Fire", "emoji": "🔥" },
    { "name": "Water", "emoji": "💧" },
    { "name": "Steam", "emoji": "🌫️" }
  ]
}
```

### `POST /`
Combine two words.
```
Request:
POST /
{
  "first": "Water",
  "second": "Fire",
  "username": "player1"    // optional: null if not logged in
}

Response (immediate):
{
  "result": "Steam",
  "emoji": "🌫️",
  "isDiscovery": true      // only set if username provided
}
```
**Behavior:**
- Always returns result immediately (LLM takes ~1-2 seconds)
- If `username` provided: logs to database + calculates `isDiscovery`
- If `username` null: skips database logging, `isDiscovery` = false

### `GET /api/graph`
Get all materials and their combination relationships.
```json
{
  "nodes": [
    { "id": "Fire", "label": "Fire", "emoji": "🔥" },
    { "id": "Steam", "label": "Steam", "emoji": "🌫️" }
  ],
  "links": [
    { "from1": "Water", "from2": "Fire", "to": "Steam" }
  ]
}
```

### `POST /api/distance`
Calculate cosine similarity between two materials' embeddings.
```
Request:
POST /api/distance
{
  "material1": "Fire",
  "material2": "Water"
}

Response:
{
  "material1": "Fire",
  "material2": "Water",
  "similarity": 0.42
}
```
**Similarity:** 0-1 scale where 1 = identical materials, 0 = completely different

### `GET /health`
Health check.
```json
{ "status": "ok" }
```

## Project Structure

```
infiniteCATs/
├── frontend/                 # Vue 3 web app
│   ├── src/
│   │   ├── main.ts          # Entry point
│   │   ├── App.vue          # Root component
│   │   ├── views/           # Page-level components
│   │   ├── components/      # Reusable UI components
│   │   └── stores/          # Pinia state management
│   ├── vite.config.ts       # Vite configuration
│   └── package.json
│
├── server/                   # Python Flask backend
│   ├── app.py               # Flask app & routes
│   ├── llm_service.py       # Ollama integration
│   ├── models.py            # Data models
│   ├── cache.db             # SQLite database
│   ├── requirements.txt      # Python dependencies
│   └── .env.example         # Environment template
│
└── README.md
```
