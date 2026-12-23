// Minimal chat-completions client with tool calling, for any OpenAI-compatible endpoint.
// Defaults to Cerebras and gpt-oss-120b, the same provider and model the game itself uses.

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export class LlmClient {
  /**
   * @param {object} options
   * @param {string} options.apiKey
   * @param {string} [options.model]
   * @param {string} [options.baseUrl]
   * @param {typeof fetch} [options.fetchImpl]
   */
  constructor({ apiKey, model = 'gpt-oss-120b', baseUrl = 'https://api.cerebras.ai/v1', fetchImpl = fetch }) {
    if (!apiKey) throw new Error('Missing LLM API key')
    this.apiKey = apiKey
    this.model = model
    this.baseUrl = baseUrl.replace(/\/+$/, '')
    this.fetch = fetchImpl
  }

  /**
   * One model turn. Returns the assistant message: {content, reasoning, tool_calls}.
   * Retries a few times on rate limits and server errors.
   */
  async chat({ messages, tools, maxTokens = 2048, temperature = 0.7 }) {
    let lastError
    for (let attempt = 0; attempt < 4; attempt++) {
      if (attempt > 0) await sleep(500 * 2 ** attempt)
      let response
      try {
        response = await this.fetch(`${this.baseUrl}/chat/completions`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${this.apiKey}`, 'Content-Type': 'application/json' },
          body: JSON.stringify({
            model: this.model,
            messages,
            tools,
            temperature,
            max_completion_tokens: maxTokens,
          }),
        })
      } catch (e) {
        lastError = e
        continue
      }
      if (response.status === 429 || response.status >= 500) {
        lastError = new Error(`LLM API returned ${response.status}`)
        continue
      }
      const data = await response.json().catch(() => null)
      if (!response.ok) {
        throw new Error(`LLM API returned ${response.status}: ${data?.error?.message ?? data?.message ?? 'unknown error'}`)
      }
      const message = data?.choices?.[0]?.message
      if (!message) throw new Error('LLM API returned no message')
      return {
        content: message.content ?? '',
        reasoning: message.reasoning ?? '',
        tool_calls: message.tool_calls ?? [],
      }
    }
    throw lastError ?? new Error('LLM request failed')
  }
}
