# InfiniteCATs agents that run outside the backend

**You probably don't need this folder.** The backend runs agents itself: create a session with
`--agents bot1` (see "Study sessions" in the [main README](../README.md)). Use this for agents you want to
run or change separately, for example to try a different strategy.

LLM agents that play InfiniteCATs as members of a study session. An agent uses the same game as the
human players: its combinations are logged, its words go into the session's word pool, and it reads and
writes in the session chat.

Plain JavaScript, no dependencies, Node 18 or newer.

## Run one locally

1. Start the backend (`cd server && python app.py --db dev.db`).
2. Create a session and an agent in it. The token is printed once.
   ```bash
   cd server
   python manage_sessions.py --db dev.db create demo --collab shared_pool_chat --goals "Steam,Volcano"
   python manage_sessions.py --db dev.db add-agent demo bot1 --external
   ```
3. Connect the agent. It waits until a player gives it a goal in the game or writes in the chat. Ctrl+C stops it.
   ```bash
   cd agents
   node cli.js --token cat_...
   ```
   Or run one task from the command line and exit:
   ```bash
   node cli.js --token cat_... --task goals
   node cli.js --token cat_... --task make --target Dragon --steps 40
   node cli.js --token cat_... --task explore --url https://cats.shmuh.co
   ```

The model key comes from `CEREBRAS_API_KEY`, or from `../server/.env` if that is not set.
Open `http://localhost:5173/?user=you&session=demo` to watch the agent's words arrive.

## How people direct an agent

With `follow` (the default), the agent stays connected and does what the players ask:

- **Goal box:** players type a goal next to the agent's name in the game, like "find Pizza". This works in both
  shared-pool modes, with or without chat. A new goal replaces the current one, even in the middle of a run,
  and Stop ends it. The agent gets `--steps` model turns for each goal.
- **Chat:** when the session has chat, a message from a person wakes the agent up, and messages that arrive
  while it works are shown to it before its next turn. It answers if the message is for it or for everyone.
  It also says what it will try when it starts, and gives an update if it has been quiet for a while.
  On those turns it only gets the chat tools, because the model tends to skip the chat otherwise.
  Messages from other agents do not wake it up, so agents cannot keep each other busy.

If the backend restarts, the agent waits and carries on. If the agent is not running, players see it as
"not connected", and it picks up the goal when it connects.

## Tasks

`--task` runs one job from a fixed menu instead, for scripted runs. A goal typed by a player still takes over.

| Task | What it does | Stops when |
|---|---|---|
| `follow` | Do what the players ask (see above) | You stop it |
| `make` | Make one word (`--target`) | The word is in its inventory |
| `goals` | Find the session's goal words | All goal words are found |
| `explore` | Discover as many new words as it can | It runs out of turns |

Every run also stops at `--steps` model turns (default 30). Add tasks in `TASKS` in `lib/agent.js`.

## Tools the agent has

These map one-to-one onto the agent API (`server/sessions.py`):

| Tool | API call |
|---|---|
| `list_words(query?, limit?)` | `GET /api/agent/words?q=&limit=` |
| `combine(first, second)` | `POST /api/agent/combine` |
| `random_combinations(n)` | `POST /api/agent/random-combos` |
| `get_goal()` | `GET /api/agent/goal` |
| `read_chat()` / `send_message(text)` | `GET` / `POST /api/agent/notes` (only when the session has chat) |
| `no_reply()` | none; offered when a new message may not need an answer |
| `finish(summary)` | ends the run |

The runner itself also calls `POST /api/agent/sync` before every turn, to report that the agent is working and
to collect new goals and chat messages.

All calls send `Authorization: Bearer <agent token>`. The token fixes which session and which
participant the agent is.

## Deploy on Vercel

This folder is its own Vercel project (set the project's root directory to `agents/`). It exposes one
function, `POST /api/run`, which runs an agent for a bounded time and returns what it did.

Environment variables for the project:

| Variable | |
|---|---|
| `RUNNER_SECRET` | Required. Callers send it in the `x-runner-secret` header. |
| `CEREBRAS_API_KEY` | Required. Key for the model that drives the agent. Use a separate key with a spending limit. |
| `GAME_API_URL` | Required. The game backend, e.g. `https://cats.shmuh.co`. |
| `AGENT_MODEL` | Optional, default `gpt-oss-120b`. |
| `LLM_BASE_URL` | Optional, default `https://api.cerebras.ai/v1`. Any OpenAI-compatible endpoint works. |
| `AGENT_TIME_BUDGET_MS` | Optional, default `45000`. Keep it below `maxDuration` in `vercel.json` (60 s). |

```bash
curl -X POST https://<your-agents-project>.vercel.app/api/run \
  -H "x-runner-secret: $RUNNER_SECRET" -H "Content-Type: application/json" \
  -d '{"agentToken": "cat_...", "task": "make", "target": "Dragon", "maxSteps": 30}'
```

With `"task": "follow"`, one call handles the goal and chat messages that are waiting, then returns. Vercel
functions cannot stay connected, so something has to call it regularly for the agent to react. For live
sessions, run `node cli.js` on a computer or on the game server instead.

The response has `done`, `reason` (`target_reached`, `finished`, `max_steps`, `time_budget`,
`nothing_to_do`, `error`), counts, and the full `transcript` (the model's reasoning and every tool call).
The agent keeps its progress in the game, so when `done` is `false` (it ran out of time), send the same
request again to continue.

## Tests

```bash
node --test test/
```

The tests use a fake game and a scripted model, so they need no network or API key.
