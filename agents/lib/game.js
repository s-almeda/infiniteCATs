// Client for the InfiniteCATs agent API (server/sessions.py, routes under /api/agent/*).
// The token decides which session and which participant the agent is.

/** status is the HTTP status, or 0 when the game could not be reached. */
export class GameError extends Error {
  constructor(message, status) {
    super(message)
    this.status = status
  }
}

export class GameClient {
  /**
   * @param {string} baseUrl e.g. http://localhost:3000 or https://cats.shmuh.co
   * @param {string} token   agent token from `python manage_sessions.py add-agent --external`
   * @param {typeof fetch} [fetchImpl]
   */
  constructor(baseUrl, token, fetchImpl = fetch) {
    if (!baseUrl) throw new Error('Missing game API URL')
    if (!token) throw new Error('Missing agent token')
    this.baseUrl = baseUrl.replace(/\/+$/, '')
    this.token = token
    this.fetch = fetchImpl
  }

  async request(method, path, body) {
    let response
    try {
      response = await this.fetch(`${this.baseUrl}${path}`, {
        method,
        headers: {
          Authorization: `Bearer ${this.token}`,
          ...(body ? { 'Content-Type': 'application/json' } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
      })
    } catch (e) {
      throw new GameError(`Cannot reach the game API at ${this.baseUrl} (${e.cause?.code ?? e.message})`, 0)
    }
    let data = null
    try {
      data = await response.json()
    } catch {
      // non-JSON error page
    }
    if (!response.ok) {
      throw new GameError(data?.error ?? `Game API returned ${response.status}`, response.status)
    }
    return data
  }

  /** Session info, members and goal progress. */
  goal() {
    return this.request('GET', '/api/agent/goal')
  }

  /** List or search the words this agent can use (newest first). */
  words({ query = '', limit = 200 } = {}) {
    const params = new URLSearchParams({ limit: String(limit) })
    if (query) params.set('q', query)
    return this.request('GET', `/api/agent/words?${params}`)
  }

  combine(first, second) {
    return this.request('POST', '/api/agent/combine', { first, second })
  }

  randomCombos(n) {
    return this.request('POST', '/api/agent/random-combos', { n })
  }

  /**
   * Heartbeat and inbox. Reports what the agent is doing ('idle', 'working' or 'offline') and
   * returns {instruction: {id, text, by, finished} | null, messages: [new chat from others]}.
   * @param {{state?: string, finished?: number}} [options] finished: id of an instruction the agent stopped working on
   */
  sync({ state = 'idle', finished } = {}) {
    return this.request('POST', '/api/agent/sync', { state, ...(finished ? { finished } : {}) })
  }

  readNotes(since = 0) {
    return this.request('GET', `/api/agent/notes?since=${since}`)
  }

  writeNote(text) {
    return this.request('POST', '/api/agent/notes', { text })
  }
}
