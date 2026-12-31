import process from 'node:process'
import OpenAI from 'openai'
import { readFileSync } from 'node:fs'
import { setDefaultCACertificates } from 'node:tls'
import assert from 'node:assert/strict'

const { secret, ca, outage } = JSON.parse(readFileSync(0, 'utf8'))
setDefaultCACertificates([ca])
let calls = 0
const client = new OpenAI({
  apiKey: secret, baseURL: 'https://localhost:8443/v1', maxRetries: outage ? 2 : 0,
  fetch: (...args) => {
    calls++
    return globalThis.fetch(...args)
  },
  timeout: 10000,
  fetchOptions: { redirect: 'error' },
})
const complete = options => client.chat.completions.create({
  model: 'sdk/text', messages: [{ role: 'user', content: 'Fixture' }], ...options,
})
if (outage) {
  await assert.rejects(complete({}), e => e.status === 503 &&
    e.headers.get('x-should-retry') === 'false')
  assert.equal(calls, 1)
  process.stdout.write('JavaScript SDK 503 with two retries enabled: one POST\n')
  process.exit(0)
}
assert.deepEqual((await client.models.list()).data.map(m => m.id), ['sdk/text'])
for (const [options, cap] of [[{ max_tokens: 1 }, 1], [{ max_completion_tokens: 2 }, 2], [{}, 512]]) {
  const result = await complete(options)
  assert.equal(result.object, 'chat.completion')
  assert.equal(result.model, 'sdk/text')
  assert.equal(result.gateway.simulated, true)
  assert.equal(result.gateway.output_cap, cap)
  assert.equal(result.choices[0].message.content, 'Simulated reply from text'.split(' ').slice(0, cap).join(' '))
  assert.equal(result.choices[0].finish_reason, cap < 4 ? 'length' : 'stop')
  assert.equal(result.usage.completion_tokens, Math.min(cap, 4))
}
for (const [options, n] of [
  [{ max_tokens: 1, stream_options: { include_usage: true } }, 1],
  [{ max_completion_tokens: 2, stream_options: { include_usage: false } }, 2],
  [{}, 4],
]) {
  const stream = await complete({ ...options, stream: true })
  const chunks = []
  for await (const chunk of stream) chunks.push(chunk)
  for (const chunk of chunks) {
    assert.equal(chunk.object, 'chat.completion.chunk')
    assert.equal(chunk.model, 'sdk/text')
    assert.equal(chunk.id, chunks[0].id)
    assert.equal(chunk.created, chunks[0].created)
  }
  if (n === 1) {
    const summary = chunks.pop()
    assert.deepEqual(summary.choices, [])
    assert.equal(summary.usage.completion_tokens, n)
    assert.equal(summary.gateway.output_cap, n)
    assert.equal(summary.gateway.simulated, true)
    assert.ok(chunks.every(c => c.usage === null))
  } else {
    assert.ok(chunks.every(c => !('usage' in c)))
  }
  assert.equal(chunks.length, n + 1)
  assert.equal(chunks[0].choices[0].delta.role, 'assistant')
  assert.equal(chunks.at(-1).choices[0].finish_reason, n < 4 ? 'length' : 'stop')
  assert.equal(chunks.map(c => c.choices[0].delta.content ?? '').join(''),
    'Simulated reply from text'.split(' ').slice(0, n).join(' '))
}
for (const invalid of [{ max_tokens: 1, max_completion_tokens: 1 }, { max_tokens: 0 },
  { max_completion_tokens: -1 }, { n: 2 }, { stream_options: { include_usage: true } },
  { stream: true, stream_options: { include_obfuscation: true } }]) {
  await assert.rejects(complete(invalid), e => e.status === 422 && e.headers.get('x-should-retry') === 'false')
}
process.stdout.write('OpenAI JavaScript SDK passed: models, JSON, SSE, usage true/false/omitted, six 422s\n')
