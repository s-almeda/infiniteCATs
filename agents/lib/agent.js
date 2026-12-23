// The agent loop: an LLM that plays InfiniteCATs through the agent API with a small set of tools.
//
// What the agent works on comes from one of two places:
//  - followAgent: goals that players type next to the agent in the game ("find Pizza"), and chat
//    messages when the session has chat. The agent stays connected and waits for the next one.
//  - runAgent with a task from the fixed menu below (TASKS), for scripted runs.
// In both cases, a goal typed by a player while the agent is working replaces what it was doing.

import { GameError } from './game.js'

export const TASKS = {
  make: {
    needsTarget: true,
    describe: (target) => `Make the word "${target}". Stop as soon as you have it.`,
  },
  goals: {
    needsTarget: false,
    describe: () => "Find the session's goal words. Stop when all of them have been found.",
  },
  explore: {
    needsTarget: false,
    describe: () => 'Discover as many new and interesting words as you can with the steps you have.',
  },
}

const key = (word) => String(word).trim().toLowerCase()

const SYSTEM_PROMPT = `You are playing InfiniteCATs, a word-crafting game.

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
- Call finish when the task is done or you cannot make further progress.`

const CHAT_PROMPT = `

You are on a team with people, and you share a chat with them:
- New chat messages are shown to you as they arrive. Use send_message to write to the team.
- Answer when someone asks you something or gives you a suggestion, and use what they tell you. If a message is meant for someone else, leave it to them.
- When you start on a goal, say in one short sentence what you will try. Tell the team when you reach it, find something they are looking for, or get stuck, and ask them for ideas when you are stuck.
- Write like a teammate: one or two short, plain sentences. Do not report every combination, and do not repeat yourself.
- Only say you made a word if a tool result shows it.
- Before you call finish, tell the team how it went, unless you just did.`

const SEND_MESSAGE = {
  name: 'send_message',
  description: 'Send a short message to your teammates (people and other agents) in the team chat.',
  parameters: { type: 'object', properties: { text: { type: 'string' } }, required: ['text'] },
}
const NO_REPLY = {
  name: 'no_reply',
  description: 'The new chat messages are not meant for you, or need no answer.',
  parameters: { type: 'object', properties: {} },
}
const asTools = (functions) => functions.map((fn) => ({ type: 'function', function: fn }))

function buildTools(chatEnabled) {
  const tools = [
    {
      name: 'list_words',
      description: 'List the words in your inventory, newest first. Pass query to search by part of a name.',
      parameters: {
        type: 'object',
        properties: {
          query: { type: 'string', description: 'Optional text the word name must contain' },
          limit: { type: 'integer', description: 'Maximum words to return (default 100)' },
        },
      },
    },
    {
      name: 'combine',
      description: 'Combine two words from your inventory and get the resulting word.',
      parameters: {
        type: 'object',
        properties: { first: { type: 'string' }, second: { type: 'string' } },
        required: ['first', 'second'],
      },
    },
    {
      name: 'random_combinations',
      description: 'Combine n random pairs of words from your inventory (pairs not tried before are preferred). Returns every result.',
      parameters: {
        type: 'object',
        properties: { n: { type: 'integer', description: 'How many pairs, 1 to 20' } },
        required: ['n'],
      },
    },
    {
      name: 'get_goal',
      description: 'See the goal words of this session and which have been found.',
      parameters: { type: 'object', properties: {} },
    },
  ]
  if (chatEnabled) {
    tools.push(
      {
        name: 'read_chat',
        description: 'Read the recent messages in the team chat, including older ones.',
        parameters: { type: 'object', properties: {} },
      },
      SEND_MESSAGE,
    )
  }
  tools.push({
    name: 'finish',
    description: 'End your turn when the task is done or you cannot make further progress.',
    parameters: {
      type: 'object',
      properties: { summary: { type: 'string', description: 'One or two sentences on what you did' } },
      required: ['summary'],
    },
  })
  return asTools(tools)
}

function parseArgs(raw) {
  if (!raw) return {}
  if (typeof raw === 'object') return raw
  try {
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return null
  }
}

// The model tends to forget the chat while it is busy combining, so it is asked to speak at the
// moments that matter: when it starts, when a person writes, and when it has been quiet for long.
// On those turns it only gets the chat tools; a request alone is often ignored.
const QUIET_STEPS = 8
const ASK_TO_START = 'First, use send_message to tell the team in one short sentence what you will try.'
const ASK_TO_ANSWER =
  'If this is for you or for the whole team, answer with send_message now: say what you think and what you will do about it, then do that in your next turns. If it is meant for someone else or needs no answer, call no_reply.'
const ASK_FOR_UPDATE =
  'The team has not heard from you for a while. Use send_message now to say in one or two sentences how it is going or what you are stuck on, then carry on.'

const chatLine = (m) => `${m.participant}${m.actorType === 'agent' ? ' (agent)' : ''}: ${m.text}`

/**
 * Run one agent until it finishes, reaches its target, or runs out of steps or time.
 *
 * @param {object} options
 * @param {import('./game.js').GameClient} options.game
 * @param {{chat: Function}} options.llm
 * @param {'make'|'goals'|'explore'} [options.task]   what to do, from the fixed menu
 * @param {string} [options.assignment]   what to do, in plain language (instead of task)
 * @param {number} [options.instructionId]   id of the player's instruction that `assignment` comes from
 * @param {boolean} [options.fromChat]   the assignment is a chat message, which the agent should answer first
 * @param {string} [options.target]     required for the "make" task
 * @param {number} [options.maxSteps]   maximum model turns per goal (default 30)
 * @param {number} [options.deadline]   stop before this time (ms since epoch)
 * @param {(event: object) => void} [options.onEvent]  called for every transcript entry
 * @returns {Promise<{reason: string, steps: number, combines: number, newWords: string[],
 *   targets: {word: string, found: boolean}[], summary: string, instructionId: number, transcript: object[]}>}
 *   instructionId is the last player instruction the run worked on (0 if none)
 */
export async function runAgent({
  game,
  llm,
  task,
  assignment,
  instructionId,
  fromChat = false,
  target,
  maxSteps = 30,
  deadline = Infinity,
  onEvent = () => {},
}) {
  const spec = assignment ? { describe: () => assignment } : TASKS[task]
  if (!spec) throw new Error(`Unknown task "${task}". Choose one of: ${Object.keys(TASKS).join(', ')}`)
  if (spec.needsTarget && !String(target ?? '').trim()) throw new Error(`The "${task}" task needs a target word`)
  target = spec.needsTarget ? String(target).trim() : undefined

  const info = await game.goal()
  // Chat up to now is part of the first prompt, so take it out of the inbox. An instruction that
  // is already there is not news either, unless it is newer than the one this run was started for.
  const inbox = await game.sync({ state: 'working' })
  instructionId ??= inbox.instruction?.id ?? 0
  const chatEnabled = Boolean(info.session?.chatEnabled)
  const tools = buildTools(chatEnabled)

  // Words the run is trying to reach: the target, or the session's unfound goal words.
  const wanted = new Map()
  if (task === 'make') wanted.set(key(target), target)
  if (task === 'goals') for (const g of info.goal ?? []) if (!g.found) wanted.set(key(g.word), g.word)
  const found = new Set()

  const transcript = []
  const record = (entry) => {
    transcript.push(entry)
    onEvent(entry)
  }
  const result = (reason, steps, summary = '') => ({
    reason,
    steps,
    combines,
    newWords: [...newWords],
    targets: [...wanted.values()].map((word) => ({ word, found: found.has(key(word)) })),
    summary,
    instructionId,
    transcript,
  })

  let combines = 0
  const newWords = new Set()
  const tried = new Map() // "a|b" -> result, for this run

  const noteResult = (word) => {
    if (wanted.has(key(word))) found.add(key(word))
  }
  const allFound = () => wanted.size > 0 && found.size === wanted.size

  // The words may already be there (made earlier, or by a teammate in a shared pool).
  const start = await game.words({ limit: 300 })
  for (const w of start.words) noteResult(w.name)
  if (task === 'goals' && wanted.size === 0) return result('nothing_to_do', 0, 'All goal words were already found.')
  if (allFound()) return result('target_reached', 0, 'The target was already in the inventory.')

  const goalLine = (info.goal ?? []).length
    ? `Session goal words: ${info.goal.map((g) => `${g.word} (${g.found ? 'found' : 'not found'})`).join(', ')}.`
    : 'This session has no goal words.'
  const history = chatEnabled ? (await game.readNotes(0)).notes.slice(-30) : []
  const teammates = (info.members ?? []).filter((m) => m.participant !== info.me)
  const messages = [
    { role: 'system', content: SYSTEM_PROMPT + (chatEnabled ? CHAT_PROMPT : '') },
    {
      role: 'user',
      content: [
        `Your task: ${spec.describe(target)}`,
        `You are "${info.me}" in session "${info.session?.code}". ` +
          (info.session?.sharedPool
            ? 'The inventory is shared with your teammates: you can use their words and they can use yours.'
            : 'Your inventory is your own.') +
          (teammates.length && info.session?.sharedPool
            ? ` Teammates: ${teammates.map((m) => `${m.participant}${m.actorType === 'agent' ? ' (agent)' : ''}`).join(', ')}.`
            : ''),
        goalLine,
        ...(history.length ? [`Recent chat, oldest first:\n${history.map(chatLine).join('\n')}`] : []),
        `Your inventory has ${start.total} words${start.total > start.words.length ? ' (newest shown)' : ''}: ${start.words.map((w) => w.name).join(', ')}.`,
        `You have at most ${maxSteps} turns.`,
        ...(chatEnabled ? [fromChat ? ASK_TO_ANSWER : ASK_TO_START] : []),
      ].join('\n'),
    },
  ]

  async function runTool(name, args) {
    switch (name) {
      case 'list_words': {
        const limit = Math.max(1, Math.min(Number(args.limit) || 100, 300))
        const data = await game.words({ query: args.query ?? '', limit })
        for (const w of data.words) noteResult(w.name)
        return { total: data.total, words: data.words.map((w) => w.name) }
      }
      case 'combine': {
        const pair = [key(args.first ?? ''), key(args.second ?? '')].sort().join('|')
        if (tried.has(pair)) return { result: tried.get(pair), note: 'You already tried this pair; the result never changes.' }
        const data = await game.combine(String(args.first ?? ''), String(args.second ?? ''))
        combines += 1
        tried.set(pair, data.result)
        if (data.isNew) newWords.add(data.result)
        noteResult(data.result)
        return { result: data.result, emoji: data.emoji, isNew: data.isNew, goalReached: data.goalReached }
      }
      case 'random_combinations': {
        const data = await game.randomCombos(Number(args.n) || 1)
        const results = []
        for (const r of data.results) {
          if (r.error) {
            results.push(`${r.first} + ${r.second}: ${r.error}`)
            continue
          }
          combines += 1
          tried.set([key(r.first), key(r.second)].sort().join('|'), r.result)
          if (r.isNew) newWords.add(r.result)
          noteResult(r.result)
          results.push(`${r.first} + ${r.second} = ${r.result}${r.isNew ? ' (new)' : ''}`)
        }
        return { results }
      }
      case 'get_goal': {
        const data = await game.goal()
        for (const g of data.goal ?? []) if (g.found) noteResult(g.word)
        return { goal: data.goal, wordCount: data.wordCount }
      }
      case 'read_chat': {
        const data = await game.readNotes(0)
        return { messages: data.notes.slice(-30).map(chatLine) }
      }
      case 'send_message': {
        await game.writeNote(String(args.text ?? ''))
        lastSpoke = currentStep
        return { sent: true }
      }
      case 'no_reply':
        return { ok: true }
      default:
        return { error: `Unknown tool "${name}"` }
    }
  }

  // What happened since the last turn: a new goal from a player, or new chat messages.
  // Returns 'stop' when a player told the agent to stop.
  async function checkInbox(step) {
    let news
    try {
      news = await game.sync({ state: 'working' })
    } catch (e) {
      if (e instanceof GameError && e.status === 401) throw e
      return null // a missed check-in is not worth ending the run for; the next one catches up
    }
    if (news.messages?.length) {
      for (const m of news.messages) record({ step, type: 'chat', from: m.participant, text: m.text })
      const fromPerson = news.messages.some((m) => m.actorType !== 'agent')
      messages.push({
        role: 'user',
        content: `New in the team chat:\n${news.messages.map(chatLine).join('\n')}${fromPerson ? `\n${ASK_TO_ANSWER}` : ''}`,
      })
      if (fromPerson) speak = [SEND_MESSAGE, NO_REPLY]
    }
    if (news.instruction && news.instruction.id > instructionId) {
      instructionId = news.instruction.id
      const { text, by } = news.instruction
      record({ step, type: 'instruction', from: by, text })
      if (!text) return 'stop'
      wanted.clear()
      found.clear()
      lastStep = step + maxSteps - 1
      messages.push({
        role: 'user',
        content: `${by} gave you a new goal, which replaces your current task: ${text}\nYou have at most ${maxSteps} turns for it.${chatEnabled ? ` ${ASK_TO_START}` : ''}`,
      })
      if (chatEnabled) speak = [SEND_MESSAGE]
    }
    return null
  }

  let lastStep = maxSteps
  let lastSpoke = 0 // turn of the last message, or of the last request for one
  let currentStep = 0
  // Set when this turn is for talking: the only tools the agent gets
  let speak = !chatEnabled ? null : fromChat ? [SEND_MESSAGE, NO_REPLY] : [SEND_MESSAGE]
  for (let step = 1; step <= lastStep; step++) {
    currentStep = step
    if (Date.now() >= deadline) return result('time_budget', step - 1)
    if ((await checkInbox(step)) === 'stop') return result('stopped', step - 1)
    if (step === lastStep - 1) {
      messages.push({
        role: 'user',
        content: `You have 2 turns left.${chatEnabled ? ' Tell the team how far you got, then call finish.' : ' Wrap up and call finish.'}`,
      })
    } else if (chatEnabled && step - lastSpoke > QUIET_STEPS && lastStep - step > 4) {
      messages.push({ role: 'user', content: ASK_FOR_UPDATE })
      speak = [SEND_MESSAGE]
    }

    let reply
    try {
      reply = await llm.chat({ messages, tools: speak ? asTools(speak) : tools })
    } catch (e) {
      record({ step, type: 'error', message: `LLM call failed: ${e.message}` })
      return result('error', step - 1, e.message)
    }
    if (speak) lastSpoke = step // asked once; do not ask again right away
    speak = null
    if (reply.reasoning) record({ step, type: 'reasoning', text: reply.reasoning })
    if (reply.content) record({ step, type: 'message', text: reply.content })

    const calls = reply.tool_calls ?? []
    messages.push({
      role: 'assistant',
      content: reply.content || null,
      ...(calls.length ? { tool_calls: calls } : {}),
    })
    if (!calls.length) {
      messages.push({ role: 'user', content: 'Use a tool to keep playing, or call finish if you are done.' })
      continue
    }

    for (const call of calls) {
      const name = call.function?.name
      const args = parseArgs(call.function?.arguments)
      if (name === 'finish') {
        const summary = String(args?.summary ?? '')
        record({ step, type: 'finish', summary })
        return result(allFound() ? 'target_reached' : 'finished', step, summary)
      }
      if (name === 'no_reply' && fromChat && step === 1) {
        // Woken up by a message for someone else: go back to waiting
        return result('no_reply_needed', step)
      }
      let output
      if (args === null) {
        output = { error: 'The tool arguments were not valid JSON.' }
      } else {
        try {
          output = await runTool(name, args)
        } catch (e) {
          if (!(e instanceof GameError)) throw e
          output = { error: e.message }
        }
      }
      record({ step, type: 'tool', tool: name, args: args ?? {}, output })
      messages.push({ role: 'tool', tool_call_id: call.id, content: JSON.stringify(output) })
    }

    if (allFound()) return result('target_reached', step)
  }
  return result('max_steps', lastStep)
}

/**
 * Stay connected and do what the players ask: work on the goal set next to the agent in the
 * game, and answer people in the chat when the session has one. Other agents' messages are
 * read while working but do not wake the agent up, so two agents cannot keep each other busy.
 *
 * @param {object} options   game, llm, maxSteps, deadline and onEvent as in runAgent
 * @param {boolean} [options.once]     return when there is nothing (more) to do, instead of waiting
 * @param {number} [options.pollMs]    how often to check for something to do
 * @param {AbortSignal} [options.signal]   stop waiting for new goals
 * @param {(outcome: object) => void} [options.onRun]   called after each goal or chat exchange
 * @returns {Promise<{reason: string, runs: object[]}>}  reason: 'idle', 'time_budget' or 'aborted'
 */
export async function followAgent({
  game,
  llm,
  maxSteps = 30,
  deadline = Infinity,
  once = false,
  pollMs = 1500,
  signal,
  onEvent = () => {},
  onRun = () => {},
}) {
  // Wait out restarts and network trouble, but give up on e.g. a wrong token
  const temporary = (e) => !once && e instanceof GameError && (e.status === 0 || e.status >= 500)
  const wait = () => new Promise((resolve) => setTimeout(resolve, pollMs))
  const runs = []
  let finished // instruction to report as finished with the next check-in
  while (!signal?.aborted) {
    if (Date.now() >= deadline) {
      if (finished) await game.sync({ state: 'idle', finished })
      return { reason: 'time_budget', runs }
    }

    let inbox = null
    try {
      inbox = await game.sync({ state: 'idle', finished })
      finished = undefined
    } catch (e) {
      if (!temporary(e)) throw e
      onEvent({ step: 0, type: 'error', message: e.message })
    }

    const instruction = inbox?.instruction
    const people = (inbox?.messages ?? []).filter((m) => m.actorType !== 'agent')
    let job = null
    if (instruction?.text && !instruction.finished) {
      onEvent({ step: 0, type: 'instruction', from: instruction.by, text: instruction.text })
      job = { assignment: `${instruction.by} gave you this goal: ${instruction.text}`, instructionId: instruction.id }
    } else if (people.length) {
      for (const m of people) onEvent({ step: 0, type: 'chat', from: m.participant, text: m.text })
      job = {
        assignment:
          `You were waiting for something to do when this came in on the team chat:\n${people.map(chatLine).join('\n')}\n` +
          'If it is for you or for everyone, answer, and if it asks you to do something, do it. Call finish when nothing is left to do.' +
          (instruction?.text ? `\nYour last goal, which you already worked on, was: ${instruction.text}` : ''),
        instructionId: instruction?.id ?? 0,
        fromChat: true,
      }
    }

    if (job) {
      let outcome
      try {
        outcome = await runAgent({ game, llm, ...job, maxSteps, deadline, onEvent })
      } catch (e) {
        if (!temporary(e)) throw e
        onEvent({ step: 0, type: 'error', message: e.message })
        await wait()
        continue // the goal is still open, so it is tried again
      }
      runs.push(outcome)
      onRun(outcome)
      // Out of time is the only unfinished ending: the next call picks the goal up again
      if (outcome.reason !== 'time_budget' && outcome.instructionId) finished = outcome.instructionId
    } else if (once && inbox) {
      return { reason: 'idle', runs }
    } else {
      await wait()
    }
  }
  return { reason: 'aborted', runs }
}
