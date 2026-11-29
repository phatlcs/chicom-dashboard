import { sql } from '@/lib/db'

export const dynamic = 'force-dynamic'

interface UsageRecord {
  id: string
  timestamp: Date
  report: string
  question: string
  model: string
  inputTokens: number
  outputTokens: number
  cacheWriteTokens: number
  cacheReadTokens: number
  estimatedCost: string | null
}

const tokenFields = ['inputTokens', 'outputTokens', 'cacheWriteTokens', 'cacheReadTokens'] as const
const dates = new Intl.DateTimeFormat('en-GB', {
  dateStyle: 'medium',
  timeStyle: 'short',
  timeZone: 'Asia/Bangkok',
})
const number = new Intl.NumberFormat('en-US')
const usd = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 8,
})

interface Totals {
  calls: string
  input_tokens: string
  output_tokens: string
  cache_write_tokens: string
  cache_read_tokens: string
  estimated_cost: string
  unpriced_calls: string
}

export default async function BillingsPage() {
  const [[totals], recent] = await Promise.all([
    sql<Totals[]>`
      SELECT count(*) AS calls,
             coalesce(sum(input_tokens), 0) AS input_tokens,
             coalesce(sum(output_tokens), 0) AS output_tokens,
             coalesce(sum(cache_write_tokens), 0) AS cache_write_tokens,
             coalesce(sum(cache_read_tokens), 0) AS cache_read_tokens,
             coalesce(sum(estimated_cost_usd), 0) AS estimated_cost,
             count(*) FILTER (WHERE estimated_cost_usd IS NULL) AS unpriced_calls
      FROM report_api_usage
    `,
    sql<UsageRecord[]>`
      SELECT id, recorded_at AS timestamp, report_slug AS report, question, model,
             input_tokens AS "inputTokens", output_tokens AS "outputTokens",
             cache_write_tokens AS "cacheWriteTokens", cache_read_tokens AS "cacheReadTokens",
             estimated_cost_usd AS "estimatedCost"
      FROM report_api_usage
      ORDER BY recorded_at DESC, id DESC
      LIMIT 100
    `,
  ])
  const calls = Number(totals.calls)
  const unpriced = Number(totals.unpriced_calls)
  const metrics = [
    { label: 'Recorded calls', value: number.format(calls) },
    { label: 'Uncached input tokens', value: number.format(Number(totals.input_tokens)) },
    { label: 'Output tokens', value: number.format(Number(totals.output_tokens)) },
    { label: 'Cache write tokens', value: number.format(Number(totals.cache_write_tokens)) },
    { label: 'Cache read tokens', value: number.format(Number(totals.cache_read_tokens)) },
    { label: 'Estimated cost (USD)', value: calls && calls === unpriced ? 'Unavailable' : usd.format(Number(totals.estimated_cost)) },
  ]

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-bold text-gray-900">Billings</h1>
        <p className="mt-1 text-gray-600">Anthropic API usage for report insights.</p>
      </div>
      <dl className="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-6">
        {metrics.map(metric => (
          <div key={metric.label} className="rounded-lg border border-gray-200 p-4">
            <dt className="text-sm text-gray-600">{metric.label}</dt>
            <dd className="mt-1 text-xl font-semibold tabular-nums text-gray-900">{metric.value}</dd>
          </div>
        ))}
      </dl>
      {unpriced > 0 && (
        <p className="text-sm text-gray-600">Pricing is unavailable for {number.format(unpriced)} recorded calls.</p>
      )}
      {recent.length === 0 ? (
        <p className="rounded-lg border border-gray-200 p-6 text-sm text-gray-600">No report insight API usage recorded yet.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-gray-200">
          <table className="w-full text-left text-sm">
            <caption className="px-4 py-3 text-left font-semibold text-gray-900">
              Recent calls · {recent.length} of {number.format(calls)} · Bangkok time
            </caption>
            <thead className="bg-gray-50 text-gray-700">
              <tr>
                {['Time', 'Report', 'Question', 'Model', 'Uncached input', 'Output', 'Cache write', 'Cache read', 'Est. USD'].map(label => (
                  <th key={label} scope="col" className="px-4 py-3 whitespace-nowrap">{label}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100 text-gray-700">
              {recent.map((row) => (
                <tr key={row.id}>
                  <td className="px-4 py-3 whitespace-nowrap">{dates.format(row.timestamp)}</td>
                  <td className="px-4 py-3">{row.report}</td>
                  <td className="px-4 py-3">{row.question}</td>
                  <td className="px-4 py-3 whitespace-nowrap">{row.model}</td>
                  {tokenFields.map(field => (
                    <td key={field} className="px-4 py-3 tabular-nums">{number.format(row[field])}</td>
                  ))}
                  <td className="px-4 py-3 tabular-nums">{row.estimatedCost === null ? 'Unavailable' : usd.format(Number(row.estimatedCost))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
