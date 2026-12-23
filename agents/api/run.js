// Vercel function: run one agent for a bounded amount of time.
//
//   POST /api/run
//   x-runner-secret: <RUNNER_SECRET>
//   { "agentToken": "cat_...", "task": "make", "target": "Dragon", "maxSteps": 30 }
//
// With "task": "follow", the agent works on the goal a player typed for it in the game and answers
// new chat messages, then returns. It does not wait for more, so call it again (e.g. on a timer).
//
// The agent keeps its progress in the game (its inventory and messages), so a run that stops on
// the time budget can simply be called again with the same body to continue.
//
// Environment variables:
//   RUNNER_SECRET        required; callers must send it in the x-runner-secret header
//   CEREBRAS_API_KEY     required; key for the model that drives the agent
//   GAME_API_URL         required; the game backend, e.g. https://cats.shmuh.co
//   AGENT_MODEL          optional (default gpt-oss-120b)
//   LLM_BASE_URL         optional (default https://api.cerebras.ai/v1)
//   AGENT_TIME_BUDGET_MS optional (default 45000; keep it below the function's maxDuration)

import { timingSafeEqual } from 'node:crypto'
import { followAgent, runAgent, TASKS } from '../lib/agent.js'
import { GameClient, GameError } from '../lib/game.js'
import { LlmClient } from '../lib/llm.js'

const MAX_STEPS = 60

function secretMatches(given, expected) {
  const a = Buffer.from(String(given ?? ''))
  const b = Buffer.from(String(expected))
  return a.length === b.length && timingSafeEqual(a, b)
}

/** Dependencies can be replaced in tests. */
export function createHandler({ env = process.env, makeGame, makeLlm, run = runAgent, follow = followAgent } = {}) {
  makeGame ??= (token) => new GameClient(env.GAME_API_URL, token)
  makeLlm ??= () =>
    new LlmClient({
      apiKey: env.CEREBRAS_API_KEY,
      ...(env.AGENT_MODEL ? { model: env.AGENT_MODEL } : {}),
      ...(env.LLM_BASE_URL ? { baseUrl: env.LLM_BASE_URL } : {}),
    })

  return async function handler(req, res) {
    const send = (status, body) => res.status(status).json(body)

    if (req.method !== 'POST') return send(405, { error: 'Use POST' })
    if (!env.RUNNER_SECRET) return send(500, { error: 'RUNNER_SECRET is not set on the server' })
    if (!secretMatches(req.headers?.['x-runner-secret'], env.RUNNER_SECRET)) {
      return send(401, { error: 'Missing or wrong x-runner-secret header' })
    }
    if (!env.GAME_API_URL || !env.CEREBRAS_API_KEY) {
      return send(500, { error: 'GAME_API_URL and CEREBRAS_API_KEY must be set on the server' })
    }

    let body = req.body
    if (typeof body === 'string') {
      try {
        body = JSON.parse(body)
      } catch {
        body = null
      }
    }
    if (!body || typeof body !== 'object') return send(400, { error: 'Send a JSON body' })

    const { agentToken, task, target } = body
    if (typeof agentToken !== 'string' || !agentToken) return send(400, { error: 'Missing agentToken' })
    if (task !== 'follow' && !Object.hasOwn(TASKS, task)) {
      return send(400, { error: `task must be one of: follow, ${Object.keys(TASKS).join(', ')}` })
    }
    if (TASKS[task]?.needsTarget && (typeof target !== 'string' || !target.trim() || target.length > 64)) {
      return send(400, { error: `The "${task}" task needs a target word (at most 64 characters)` })
    }
    const maxSteps = Math.max(1, Math.min(Number(body.maxSteps) || 30, MAX_STEPS))
    const budget = Number(env.AGENT_TIME_BUDGET_MS) || 45000

    try {
      const shared = { game: makeGame(agentToken), llm: makeLlm(), maxSteps, deadline: Date.now() + budget }
      const outcome = task === 'follow' ? await follow({ ...shared, once: true }) : await run({ ...shared, task, target })
      // "done" tells the caller whether calling again would continue useful work
      const done = outcome.reason !== 'time_budget'
      return send(200, { done, ...outcome })
    } catch (e) {
      if (e instanceof GameError) return send(e.status === 401 ? 401 : 502, { error: `Game API: ${e.message}` })
      return send(500, { error: e.message })
    }
  }
}

export default createHandler()
