#!/usr/bin/env node
// Run one agent from the command line.
//
//   node cli.js --token cat_...                                 stay connected and follow the players
//   node cli.js --token cat_... --task make --target Dragon
//   node cli.js --token cat_... --task goals --steps 40 --url https://cats.shmuh.co
//   node cli.js --token cat_... --task explore --quiet
//
// The model key is read from CEREBRAS_API_KEY, or from ../server/.env when that is not set.

import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseArgs } from 'node:util'
import { followAgent, runAgent, TASKS } from './lib/agent.js'
import { GameClient } from './lib/game.js'
import { LlmClient } from './lib/llm.js'

function keyFromServerEnv() {
  try {
    const file = join(dirname(fileURLToPath(import.meta.url)), '..', 'server', '.env')
    const line = readFileSync(file, 'utf8').split('\n').find((l) => l.startsWith('CEREBRAS_API_KEY='))
    return line ? line.slice('CEREBRAS_API_KEY='.length).trim().replace(/^["']|["']$/g, '') : undefined
  } catch {
    return undefined
  }
}

const { values } = parseArgs({
  options: {
    token: { type: 'string' },
    task: { type: 'string', default: 'follow' },
    target: { type: 'string' },
    steps: { type: 'string', default: '30' },
    url: { type: 'string' },
    model: { type: 'string' },
    quiet: { type: 'boolean', default: false },
    help: { type: 'boolean', short: 'h', default: false },
  },
})

if (values.help) {
  console.log(`Usage: node cli.js --token <agent token> [--task follow|${Object.keys(TASKS).join('|')}] [--target <word>]
                   [--steps 30] [--url http://localhost:3000] [--model gpt-oss-120b] [--quiet]

follow (the default) keeps the agent connected: it works on the goals players type next to its
name in the game, and answers in the team chat if the session has one. Stop it with Ctrl+C.

The token comes from:  python server/manage_sessions.py add-agent <session> <name> --external
AGENT_TOKEN and GAME_API_URL can be used instead of --token and --url.`)
  process.exit(0)
}

const token = values.token ?? process.env.AGENT_TOKEN
const apiKey = process.env.CEREBRAS_API_KEY ?? keyFromServerEnv()
if (!token) {
  console.error('Missing --token (or AGENT_TOKEN). Create one with: python server/manage_sessions.py add-agent <session> <name> --external')
  process.exit(2)
}
if (!apiKey) {
  console.error('Missing CEREBRAS_API_KEY (and none found in ../server/.env)')
  process.exit(2)
}

const show = (entry) => {
  if (values.quiet) return
  const tag = `[${String(entry.step).padStart(2)}]`
  if (entry.type === 'reasoning') console.log(`${tag} thinks: ${entry.text.replace(/\s+/g, ' ').slice(0, 300)}`)
  else if (entry.type === 'chat') console.log(`${tag} chat from ${entry.from}: ${entry.text}`)
  else if (entry.type === 'instruction') console.log(`${tag} ${entry.text ? `new goal from ${entry.from}: ${entry.text}` : `${entry.from} said stop`}`)
  else if (entry.type === 'message') console.log(`${tag} says: ${entry.text}`)
  else if (entry.type === 'tool') console.log(`${tag} ${entry.tool}(${JSON.stringify(entry.args)}) -> ${JSON.stringify(entry.output).slice(0, 400)}`)
  else if (entry.type === 'finish') console.log(`${tag} finish: ${entry.summary}`)
  else if (entry.type === 'error') console.log(`${tag} error: ${entry.message}`)
}

const game = new GameClient(values.url ?? process.env.GAME_API_URL ?? 'http://localhost:3000', token)
const llm = new LlmClient({ apiKey, ...(values.model ? { model: values.model } : {}) })
const maxSteps = Number(values.steps) || 30

// Show the agent as offline right away when it is stopped
const signOff = () => game.sync({ state: 'offline' }).catch(() => {})
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, async () => {
    await signOff()
    process.exit(0)
  })
}

function report(outcome) {
  console.log('\n--- result')
  console.log(`stopped because: ${outcome.reason}`)
  console.log(`model turns: ${outcome.steps}   combinations: ${outcome.combines}   new words: ${outcome.newWords.length}`)
  if (outcome.targets.length) {
    console.log('targets: ' + outcome.targets.map((t) => `${t.word} ${t.found ? '✓' : '✗'}`).join(', '))
  }
  if (outcome.newWords.length) console.log('new words: ' + outcome.newWords.join(', '))
  if (outcome.summary) console.log(`summary: ${outcome.summary}`)
}

try {
  if (values.task === 'follow') {
    const info = await game.goal()
    if (!info.session.sharedPool) {
      console.error(`Players cannot direct agents in session "${info.session.code}" (collaboration mode "none"). Use --task ${Object.keys(TASKS).join('|')}.`)
      process.exit(2)
    }
    console.log(`${info.me} is connected to session "${info.session.code}" and waiting for a goal${info.session.chatEnabled ? ' or a chat message' : ''}. Ctrl+C to stop.`)
    await followAgent({
      game,
      llm,
      maxSteps,
      onEvent: show,
      onRun: (outcome) => {
        report(outcome)
        console.log('\nwaiting for the next goal...')
      },
    })
  } else {
    const outcome = await runAgent({ game, llm, task: values.task, target: values.target, maxSteps, onEvent: show })
    report(outcome)
    await signOff()
    process.exit(outcome.reason === 'error' ? 1 : 0)
  }
} catch (e) {
  await signOff()
  console.error(`Error: ${e.message}`)
  process.exit(1)
}
