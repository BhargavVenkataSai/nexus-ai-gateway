import process from 'node:process'
import OpenAI from 'openai'
import { readFileSync } from 'node:fs'
import { setDefaultCACertificates } from 'node:tls'
import assert from 'node:assert/strict'

const { secret, ca } = JSON.parse(readFileSync(0, 'utf8'))
setDefaultCACertificates([ca])
const client = new OpenAI({
  apiKey: secret, baseURL: 'https://localhost:8443/v1', maxRetries: 0, timeout: 10000,
  fetchOptions: { redirect: 'error' },
})
assert.deepEqual((await client.models.list()).data.map(m => m.id), ['sdk/text'])
const complete = options => client.chat.completions.create({
  model: 'sdk/text', messages: [{ role: 'user', content: 'Fixture' }], ...options,
})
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
for (const invalid of [{ max_tokens: 1, max_completion_tokens: 1 }, { max_tokens: 0 },
  { max_completion_tokens: -1 }, { n: 2 }]) {
  await assert.rejects(complete(invalid), e => e.status === 422 && e.headers.get('x-should-retry') === 'false')
}
process.stdout.write('OpenAI JavaScript SDK passed: models, JSON, caps 1/2/512, four 422s\n')
