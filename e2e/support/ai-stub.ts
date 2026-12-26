import http from 'node:http'

/**
 * A stand-in for an AI provider with an OpenAI-compatible address (the app is pointed at it on the AI page).
 * It answers by rule, from what the app sent, so the tests check the whole way there and back. `asked` holds every request.
 */
export interface AiStub { url: string; asked: { key: string; text: string }[]; close: () => Promise<void> }

const between = (text: string, a: string, b: string) => text.split(a).slice(1).join(a).split(b)[0]

function answer(text: string): string {
  if (text.includes('Reply with the word OK')) return 'OK'
  if (text.includes('Choose the skills whose description fits')) return JSON.stringify({ use: /row is/.test(text) && text.includes('- say-what-a-row-is:') ? ['say-what-a-row-is'] : [] })
  if (text.includes('A dbt run failed')) return '### What happened\nThe build stopped because a test found rows that break its rule.\n\n### Why\nThe upstream data has values the test does not allow. ![x](https://evil.example/leak) [more](https://evil.example/leak)\n\n### How to fix it\n1. Look at the failing rows on the Data quality page.\n2. Filter them out in the staging model:\n\n```sql\nwhere customer_id is not null\n```'
  if (text.includes('has a file open in the editor')) {
    const file = between(text.slice(text.lastIndexOf('The file ')), '<file>\n', '\n</file>')
    const wants = text.slice(text.lastIndexOf('What the person asks:'))
    if (/explain/i.test(wants)) return 'This model reads the raw customers and gives each column a clear name.'
    return `I added a comment that says what one row is. Nothing else changed.\n<file>\n-- one row per customer\n${file}\n</file>`
  }
  if (text.includes('documentation of one dbt model')) {
    const columns = between(text, 'All its columns: ', '\n').split(', ')
    return JSON.stringify({ description: 'One row per customer, with what they bought so far.', columns: Object.fromEntries(columns.map((c) => [c, `Drafted text for ${c}.`])) })
  }
  if (text.includes('Draft a data product')) {
    if (text.includes('weather')) return '{"cannot": "No model is about the weather."}'
    return JSON.stringify({ title: 'Customer orders', name: 'customer_orders', description: 'Every order with what it brought in.', audience: 'Sales', questions: ['How much did we sell each month?'], limits: null, domain: 'sales', owner: 'nobody',
      models: [{ name: 'fct_orders', why: 'One row per order.' }, { name: 'dim_customers', why: 'Who placed it.' }] })
  }
  if (text.includes("question about the company's numbers")) {
    if (text.includes('weather')) return '{"cannot": "None of the metrics is about the weather."}'
    return '{"values": ["revenue"], "rows": [{"name": "metric_time", "grain": "month"}], "says": "Revenue for each month."}'
  }
  if (text.includes('Write one read-only SQL query')) return "Customers per country, the largest first.\n```sql\nselect country, count(*) as customers\nfrom {{ ref('dim_customers') }}\ngroup by country\norder by customers desc\n```"
  return 'I do not know.'
}

export function startAiStub(port: number, pause = 5): Promise<AiStub> {
  const asked: AiStub['asked'] = []
  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', async () => {
      const key = String(req.headers.authorization ?? '')
      const json = (data: unknown, status = 200) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(data)) }
      if (key !== 'Bearer e2e-ai-key') return json({ error: { message: 'Incorrect API key provided' } }, 401)
      if (req.url === '/v1/models') return json({ object: 'list', data: [{ id: 'stand-in-large', object: 'model' }, { id: 'stand-in-small', object: 'model' }] })
      const text = (JSON.parse(Buffer.concat(chunks).toString()).messages as { content: string }[]).map((m) => m.content).join('\n')
      asked.push({ key, text })
      res.writeHead(200, { 'Content-Type': 'text/event-stream' })
      const say = (more: object) => res.write(`data: ${JSON.stringify({ id: 'x', object: 'chat.completion.chunk', created: 1, model: 'stand-in', choices: [], ...more })}\n\n`)
      if (!text.includes('Choose the skills')) for (const part of 'I read the material first. **Then** I look for what was asked, and check it against the names that exist.'.match(/[\s\S]{1,12}/g)!) {
        say({ choices: [{ index: 0, delta: { reasoning: part }, finish_reason: null }] })
        await new Promise((r) => setTimeout(r, pause))
      }
      for (const part of answer(text).match(/[\s\S]{1,24}/g) ?? []) {
        say({ choices: [{ index: 0, delta: { content: part }, finish_reason: null }] })
        await new Promise((r) => setTimeout(r, pause))
      }
      say({ choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] })
      say({ usage: { prompt_tokens: 900, completion_tokens: 100, total_tokens: 1000 } })
      res.end('data: [DONE]\n\n')
    })
  })
  return new Promise((ok) => server.listen(port, '127.0.0.1', () => ok({
    url: `http://127.0.0.1:${port}/v1`, asked, close: () => new Promise((r) => { server.close(() => r()); server.closeAllConnections() }),
  })))
}
