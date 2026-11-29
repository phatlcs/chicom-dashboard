import { NextRequest, NextResponse } from 'next/server'
import { loadCustomReports, saveCustomReports } from '@/lib/custom-reports'

export const dynamic = 'force-dynamic'

export async function GET() {
  return NextResponse.json(loadCustomReports())
}

export async function POST(req: NextRequest) {
  const body = await req.json()
  const reports = loadCustomReports()
  // Upsert by slug
  const idx = reports.findIndex(report => report.slug === body.slug)
  if (reports[idx]?.status === 'PENDING') {
    return NextResponse.json({ error: 'This report is still pending.' }, { status: 409 })
  }
  if (idx >= 0) reports[idx] = body
  else reports.unshift(body)
  saveCustomReports(reports)
  return NextResponse.json({ ok: true })
}
