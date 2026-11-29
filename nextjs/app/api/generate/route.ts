import { NextRequest, NextResponse } from 'next/server'
import { acquireReport, generateReport, releaseReport, reportBusy } from '@/lib/report-generation'

export const dynamic = 'force-dynamic'

export async function POST(req: NextRequest) {
  const { start, end, slug } = await req.json()

  if (!start || !end || !slug) {
    return NextResponse.json({ error: 'start, end, slug required' }, { status: 400 })
  }
  if (!/^\d{4}-\d{2}-\d{2}$/.test(start) || !/^\d{4}-\d{2}-\d{2}$/.test(end)) {
    return NextResponse.json({ error: 'Invalid date format' }, { status: 400 })
  }
  if (!/^[a-z0-9_-]+$/.test(slug)) {
    return NextResponse.json({ error: 'Invalid slug' }, { status: 400 })
  }

  if (!acquireReport()) {
    return NextResponse.json({ error: reportBusy }, { status: 409 })
  }

  try {
    const out = await generateReport('generate_range.py', [start, end, slug])

    const okLine = out.split('\n').find(l => l.startsWith('OK:'))
    if (!okLine) {
      return NextResponse.json({ error: out }, { status: 500 })
    }

    const [total, relevant] = okLine.split(':').slice(-2)

    // New system: also persist the computed data to the report_data table so
    // the report can be served dynamically. Runs without LLM insights (fast);
    // run backend/report_store.py with insights to backfill analyst paragraphs.
    // Non-fatal: the static report stays fully valid if this step fails.
    let stored = false
    try {
      const storeOut = await generateReport('report_store.py', [start, end, slug, '--no-llm'])
      stored = storeOut.split('\n').some(l => l.startsWith('STORED:'))
    } catch (e: any) {
      console.error('report_store failed:', e.stderr || e.message)
    }

    return NextResponse.json({ ok: true, slug, total: Number(total), relevant: Number(relevant), stored })
  } catch (e: any) {
    return NextResponse.json({ error: e.stderr || e.message }, { status: 500 })
  } finally {
    releaseReport()
  }
}
