// Tests for the agent loop and the Vercel handler. No network: the game and the model are fakes.
//   cd agents && node --test test/

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { followAgent, runAgent } from '../lib/agent.js'
import { GameError } from '../lib/game.js'
import { createHandler } from '../api/run.js'

const RECIPES = { 'fire|water': 'Steam', 'earth|fire': 'Lava', 'earth|lava': 'Volcano' }

function fakeGame({ chat = false, goals = ['Volcano'] } = {}) {
  const have = new Map(['Fire', 'Water', 'Earth', 'Air'].map((w) => [w.toLowerCase(), w]))
  const notes = []
  const goal = () => goals.map((word) => ({ word, found: have.has(word.toLowerCase()) }))
  let delivered = 0
  return {
    calls: [],
    notes,
    syncs: [],
    instruction: null,
    say(participant, text, actorType = 'human') {
      notes.push({ participant, text, actorType })
    },
    instruct(text, by = 'ann') {
      this.instruction = { id: (this.instruction?.id ?? 0) + 1, text, by, finished: false }
    },
    async sync({ state, finished } = {}) {
      this.syncs.push({ state, finished })
      if (this.instruction && finished === this.instruction.id) this.instruction.finished = true
      const messages = notes.slice(delivered).filter((n) => n.participant !== 'bot1')
      delivered = notes.length
      return { instruction: this.instruction && { ...this.instruction }, messages: chat ? messages : [] }
    },
    async goal() {
      return { me: 'bot1', session: { code: 's1', sharedPool: true, chatEnabled: chat }, goal: goal(), wordCount: have.size }
    },
    async words({ query = '' } = {}) {
      const words = [...have.values()].reverse().filter((w) => w.toLowerCase().includes(query.toLowerCase()))
      return { total: words.length, words: words.map((name) => ({ name })) }
    },
    async combine(first, second) {
      this.calls.push([first, second])
      for (const w of [first, second]) {
        if (!have.has(w.toLowerCase())) throw new GameError(`You don't have: ${w}`, 403)
      }
      const result = RECIPES[[first.toLowerCase(), second.toLowerCase()].sort().join('|')] ?? 'Dust'
      const isNew = !have.has(result.toLowerCase())
      have.set(result.toLowerCase(), result)
      return { result, emoji: '✨', isNew, goalReached: isNew && goals.includes(result), goal: goal() }
    },
    async randomCombos(n) {
      const results = []
      for (let i = 0; i < n; i++) results.push({ first: 'Fire', second: 'Water', ...(await this.combine('Fire', 'Water')) })
      return { results, goal: goal() }
    },
    async readNotes() {
      return { enabled: chat, notes }
    },
    async writeNote(text) {
      notes.push({ participant: 'bot1', text, actorType: 'agent' })
      return { id: notes.length }
    },
  }
}

/** A model that plays back a fixed list of turns; each turn is a list of [tool, args] calls (or a string). */
function scriptedLlm(turns) {
  let i = 0
  const seen = []
  return {
    seen,
    async chat({ messages, tools }) {
      seen.push({ messages: structuredClone(messages), tools })
      let turn = turns[Math.min(i++, turns.length - 1)]
      if (typeof turn === 'function') turn = turn()
      if (typeof turn === 'string') return { content: turn, reasoning: '', tool_calls: [] }
      return {
        content: '',
        reasoning: 'thinking',
        tool_calls: turn.map(([name, args], n) => ({
          id: `call_${i}_${n}`,
          type: 'function',
          function: { name, arguments: typeof args === 'string' ? args : JSON.stringify(args) },
        })),
      }
    },
  }
}

test('make: stops as soon as the target is made', async () => {
  const game = fakeGame()
  const llm = scriptedLlm([
    [['combine', { first: 'Earth', second: 'Fire' }]],
    [['combine', { first: 'Lava', second: 'Earth' }]],
    [['combine', { first: 'Fire', second: 'Air' }]], // never reached
  ])
  const outcome = await runAgent({ game, llm, task: 'make', target: 'volcano' })
  assert.equal(outcome.reason, 'target_reached')
  assert.equal(outcome.steps, 2)
  assert.equal(outcome.combines, 2)
  assert.deepEqual(outcome.newWords, ['Lava', 'Volcano'])
  assert.deepEqual(outcome.targets, [{ word: 'volcano', found: true }])
  assert.equal(game.calls.length, 2)
})

test('tool results are sent back to the model with the matching call id', async () => {
  const llm = scriptedLlm([[['combine', { first: 'Fire', second: 'Water' }]], [['finish', { summary: 'done' }]]])
  await runAgent({ game: fakeGame(), llm, task: 'explore' })
  const second = llm.seen[1].messages
  const assistant = second.at(-2)
  const tool = second.at(-1)
  assert.equal(assistant.role, 'assistant')
  assert.equal(tool.role, 'tool')
  assert.equal(tool.tool_call_id, assistant.tool_calls[0].id)
  assert.equal(JSON.parse(tool.content).result, 'Steam')
})

test('game errors go back to the model instead of ending the run', async () => {
  const llm = scriptedLlm([
    [['combine', { first: 'Dragon', second: 'Fire' }]],
    [['finish', { summary: 'gave up' }]],
  ])
  const outcome = await runAgent({ game: fakeGame(), llm, task: 'make', target: 'Dragon' })
  assert.equal(outcome.reason, 'finished')
  assert.match(outcome.transcript.find((e) => e.type === 'tool').output.error, /don't have: Dragon/)
  assert.deepEqual(outcome.targets, [{ word: 'Dragon', found: false }])
})

test('a repeated pair is answered locally without another game call', async () => {
  const game = fakeGame()
  const llm = scriptedLlm([
    [['combine', { first: 'Fire', second: 'Water' }]],
    [['combine', { first: 'water', second: 'FIRE' }]],
    [['finish', { summary: 'x' }]],
  ])
  const outcome = await runAgent({ game, llm, task: 'explore' })
  assert.equal(game.calls.length, 1)
  assert.equal(outcome.combines, 1)
  assert.match(outcome.transcript.filter((e) => e.type === 'tool')[1].output.note, /already tried/)
})

test('stops at maxSteps, and nudges a model that only talks', async () => {
  const llm = scriptedLlm(['I wonder what to do'])
  const outcome = await runAgent({ game: fakeGame(), llm, task: 'explore', maxSteps: 4 })
  assert.equal(outcome.reason, 'max_steps')
  assert.equal(outcome.steps, 4)
  assert.match(llm.seen[1].messages.at(-1).content, /Use a tool/)
  assert.match(llm.seen[2].messages.at(-1).content, /2 turns left/)
})

test('stops when the time budget is used up', async () => {
  const llm = scriptedLlm([[['combine', { first: 'Fire', second: 'Water' }]]])
  const outcome = await runAgent({ game: fakeGame(), llm, task: 'explore', deadline: Date.now() - 1 })
  assert.equal(outcome.reason, 'time_budget')
  assert.equal(outcome.steps, 0)
})

test('goals: does nothing when every goal word is already found', async () => {
  const llm = scriptedLlm([[['finish', { summary: 'x' }]]])
  const outcome = await runAgent({ game: fakeGame({ goals: ['Fire'] }), llm, task: 'goals' })
  assert.equal(outcome.reason, 'nothing_to_do')
  assert.equal(llm.seen.length, 0)
})

test('goals: random combinations count toward goal words', async () => {
  const llm = scriptedLlm([[['random_combinations', { n: 2 }]]])
  const outcome = await runAgent({ game: fakeGame({ goals: ['Steam'] }), llm, task: 'goals' })
  assert.equal(outcome.reason, 'target_reached')
  assert.equal(outcome.combines, 2)
})

test('chat tools are offered only when the session has chat', async () => {
  const names = (llm) => llm.seen.at(-1).tools.map((t) => t.function.name)
  const quiet = scriptedLlm([[['finish', { summary: 'x' }]]])
  await runAgent({ game: fakeGame({ chat: false }), llm: quiet, task: 'explore' })
  assert.ok(!names(quiet).includes('send_message'))

  const game = fakeGame({ chat: true })
  const chatty = scriptedLlm([[['send_message', { text: 'Earth + Fire = Lava' }]], [['finish', { summary: 'x' }]]])
  await runAgent({ game, llm: chatty, task: 'explore' })
  assert.ok(names(chatty).includes('send_message') && names(chatty).includes('read_chat'))
  assert.equal(game.notes[0].text, 'Earth + Fire = Lava')
})

test('bad tool arguments and unknown tasks are handled', async () => {
  const llm = scriptedLlm([[['combine', '{not json']], [['finish', { summary: 'x' }]]])
  const outcome = await runAgent({ game: fakeGame(), llm, task: 'explore' })
  assert.match(outcome.transcript.find((e) => e.type === 'tool').output.error, /not valid JSON/)
  await assert.rejects(runAgent({ game: fakeGame(), llm, task: 'dance' }), /Unknown task/)
  await assert.rejects(runAgent({ game: fakeGame(), llm, task: 'make' }), /needs a target/)
})

// ---- players directing the agent

const lastUser = (llm, i) => llm.seen[i].messages.filter((m) => m.role === 'user').at(-1).content

test('follow: works on a goal typed by a player, then reports it finished', async () => {
  const game = fakeGame() // no chat
  game.instruct('find Lava')
  const llm = scriptedLlm([[['combine', { first: 'Earth', second: 'Fire' }]], [['finish', { summary: 'made it' }]]])
  const outcome = await followAgent({ game, llm, once: true })
  assert.equal(outcome.reason, 'idle')
  assert.equal(outcome.runs.length, 1)
  assert.match(lastUser(llm, 0), /ann gave you this goal: find Lava/)
  assert.equal(game.instruction.finished, true)
  assert.deepEqual([...new Set(game.syncs.map((s) => s.state))], ['idle', 'working'])
})

test('follow: does nothing without a goal or a message', async () => {
  const llm = scriptedLlm([[['finish', { summary: 'x' }]]])
  const outcome = await followAgent({ game: fakeGame({ chat: true }), llm, once: true })
  assert.deepEqual(outcome, { reason: 'idle', runs: [] })
  assert.equal(llm.seen.length, 0)
})

test('a new goal replaces the current one mid-run and gets its own turns', async () => {
  const game = fakeGame()
  const llm = scriptedLlm([
    () => (game.instruct('find Steam', 'bob'), [['combine', { first: 'Fire', second: 'Air' }]]),
    [['combine', { first: 'Fire', second: 'Water' }]],
    [['combine', { first: 'Earth', second: 'Fire' }]],
    [['finish', { summary: 'done' }]],
  ])
  const outcome = await runAgent({ game, llm, task: 'make', target: 'Volcano', maxSteps: 3 })
  assert.match(lastUser(llm, 1), /bob gave you a new goal.*find Steam/s)
  assert.equal(outcome.reason, 'finished')
  assert.equal(outcome.steps, 4) // more than maxSteps: the count restarted
  assert.equal(outcome.instructionId, 1)
  assert.deepEqual(outcome.targets, [])
})

test('clearing the goal stops the agent', async () => {
  const game = fakeGame()
  game.instruct('find Pizza')
  const llm = scriptedLlm([() => (game.instruct(''), [['combine', { first: 'Fire', second: 'Air' }]])])
  const outcome = await followAgent({ game, llm, once: true })
  assert.equal(outcome.runs[0].reason, 'stopped')
  assert.equal(llm.seen.length, 1)
})

test('chat that arrives while working is shown to the model', async () => {
  const game = fakeGame({ chat: true })
  game.say('ann', 'hello all')
  const llm = scriptedLlm([
    () => (game.say('ann', 'try Earth + Fire'), [['combine', { first: 'Fire', second: 'Air' }]]),
    [['finish', { summary: 'x' }]],
  ])
  await runAgent({ game, llm, task: 'explore' })
  assert.match(lastUser(llm, 0), /Recent chat.*ann: hello all/s)
  assert.doesNotMatch(lastUser(llm, 0), /New in the team chat/) // history is not delivered twice
  assert.match(lastUser(llm, 1), /New in the team chat:\nann: try Earth \+ Fire/)
  assert.match(lastUser(llm, 1), /answer with send_message now/)
})

test('the agent only gets chat tools when it should speak', async () => {
  const game = fakeGame({ chat: true })
  const llm = scriptedLlm([
    [['send_message', { text: 'starting' }]],
    () => (game.say('ann', 'hi'), [['list_words', {}]]),
    [['no_reply', {}]],
    [['finish', { summary: 'x' }]],
  ])
  await runAgent({ game, llm, task: 'explore' })
  const offered = llm.seen.map((s) => s.tools.map((t) => t.function.name))
  assert.deepEqual(offered[0], ['send_message'])
  assert.ok(offered[1].includes('combine'))
  assert.deepEqual(offered[2], ['send_message', 'no_reply'])
  assert.ok(offered[3].includes('combine'))
})

test('an agent that stays quiet is asked to update the team, but only with chat on', async () => {
  const asked = (llm) => llm.seen.at(-1).messages.filter((m) => /has not heard from you/.test(m.content ?? '')).length
  const busy = () => scriptedLlm([[['list_words', {}]]])
  const chatty = busy()
  await runAgent({ game: fakeGame({ chat: true }), llm: chatty, task: 'explore', maxSteps: 20 })
  assert.equal(asked(chatty), 1)
  const quiet = busy()
  await runAgent({ game: fakeGame({ chat: false }), llm: quiet, task: 'explore', maxSteps: 20 })
  assert.equal(asked(quiet), 0)
})

test('follow: a person in the chat wakes the agent, another agent does not', async () => {
  const game = fakeGame({ chat: true })
  const llm = scriptedLlm([[['send_message', { text: 'on it' }]], [['finish', { summary: 'x' }]]])
  game.say('bot2', 'hi', 'agent')
  assert.equal((await followAgent({ game, llm, once: true })).runs.length, 0)
  game.say('ann', 'bot1, what are you doing?')
  assert.equal((await followAgent({ game, llm, once: true })).runs.length, 1)
  assert.equal(game.notes.at(-1).text, 'on it')
})

test('follow: a message meant for someone else is left alone', async () => {
  const game = fakeGame({ chat: true })
  game.say('ann', 'bob, are you there?')
  const llm = scriptedLlm([[['no_reply', {}]], [['send_message', { text: 'yes!' }]]])
  const outcome = await followAgent({ game, llm, once: true })
  assert.equal(outcome.runs[0].reason, 'no_reply_needed')
  assert.equal(llm.seen.length, 1)
  assert.equal(game.notes.length, 1)
})

test('follow: a goal that runs out of time is picked up again by the next call', async () => {
  const game = fakeGame()
  game.instruct('find Lava')
  const slow = scriptedLlm([() => {
    const until = Date.now() + 30
    while (Date.now() < until);
    return [['combine', { first: 'Fire', second: 'Air' }]]
  }])
  assert.equal((await followAgent({ game, llm: slow, once: true, deadline: Date.now() + 20 })).reason, 'time_budget')
  assert.equal(game.instruction.finished, false)
  await followAgent({ game, llm: scriptedLlm([[['finish', { summary: 'x' }]]]), once: true })
  assert.equal(game.instruction.finished, true)
})

test('a failed check-in does not end the run, but a rejected token does', async () => {
  const game = fakeGame()
  const sync = game.sync
  let n = 0
  game.sync = async function (o) {
    if (++n > 1) throw new GameError('restarting', 503)
    return sync.call(this, o)
  }
  const llm = scriptedLlm([[['finish', { summary: 'x' }]]])
  assert.equal((await runAgent({ game, llm, task: 'explore' })).reason, 'finished')
  game.sync = async () => {
    throw new GameError('Invalid or missing agent token', 401)
  }
  await assert.rejects(followAgent({ game, llm }), /Invalid/)
})

test('follow: retries the goal when the backend goes away in the middle', async () => {
  const game = fakeGame()
  game.instruct('find Lava')
  const goal = game.goal
  let n = 0
  game.goal = async function () {
    if (++n === 1) throw new GameError('Cannot reach the game API', 0)
    return goal.call(this)
  }
  const stop = new AbortController()
  const llm = scriptedLlm([[['finish', { summary: 'x' }]]])
  const outcome = await followAgent({ game, llm, pollMs: 1, signal: stop.signal, onRun: () => stop.abort() })
  assert.equal(outcome.runs.length, 1)
  assert.equal(n, 2)
})

// ---- Vercel handler

function call(handler, { method = 'POST', headers = {}, body } = {}) {
  return new Promise((resolve) => {
    const res = {
      status(code) {
        this.code = code
        return this
      },
      json(data) {
        resolve({ status: this.code, body: data })
      },
    }
    handler({ method, headers, body }, res)
  })
}

const env = { RUNNER_SECRET: 's3cret', GAME_API_URL: 'http://game', CEREBRAS_API_KEY: 'k' }
const auth = { 'x-runner-secret': 's3cret' }

test('handler: checks method, secret and input before running anything', async () => {
  let runs = 0
  const handler = createHandler({ env, run: async () => (runs++, { reason: 'finished' }) })
  assert.equal((await call(handler, { method: 'GET' })).status, 405)
  assert.equal((await call(handler, { body: {} })).status, 401)
  assert.equal((await call(handler, { headers: { 'x-runner-secret': 'wrong!' }, body: {} })).status, 401)
  assert.equal((await call(handler, { headers: auth, body: { task: 'make' } })).status, 400) // no token
  assert.equal((await call(handler, { headers: auth, body: { agentToken: 't', task: 'dance' } })).status, 400)
  assert.equal((await call(handler, { headers: auth, body: { agentToken: 't', task: 'make' } })).status, 400) // no target
  assert.equal((await call(handler, { headers: auth, body: { agentToken: 't', task: 'constructor' } })).status, 400)
  assert.equal(runs, 0)
  assert.equal((await call(createHandler({ env: {} }), { headers: auth, body: {} })).status, 500) // no secret configured
})

test('handler: runs the agent and reports whether to call again', async () => {
  let given
  const handler = createHandler({
    env,
    makeGame: (token) => ({ token }),
    makeLlm: () => ({}),
    run: async (options) => ((given = options), { reason: 'time_budget', steps: 4, transcript: [] }),
  })
  const response = await call(handler, {
    headers: auth,
    body: JSON.stringify({ agentToken: 'cat_x', task: 'make', target: 'Dragon', maxSteps: 999 }),
  })
  assert.equal(response.status, 200)
  assert.equal(response.body.done, false)
  assert.equal(given.game.token, 'cat_x')
  assert.equal(given.target, 'Dragon')
  assert.equal(given.maxSteps, 60) // clamped
  assert.ok(given.deadline > Date.now())
})

test('handler: follow handles what is pending and returns', async () => {
  let given
  const handler = createHandler({
    env,
    makeGame: () => ({}),
    makeLlm: () => ({}),
    follow: async (options) => ((given = options), { reason: 'idle', runs: [] }),
  })
  const response = await call(handler, { headers: auth, body: { agentToken: 't', task: 'follow' } })
  assert.deepEqual([response.status, response.body.done, given.once], [200, true, true])
})

test('handler: a bad agent token comes back as 401', async () => {
  const handler = createHandler({
    env,
    makeGame: () => ({}),
    makeLlm: () => ({}),
    run: async () => {
      throw new GameError('Invalid or missing agent token', 401)
    },
  })
  const response = await call(handler, { headers: auth, body: { agentToken: 'bad', task: 'explore' } })
  assert.equal(response.status, 401)
})
