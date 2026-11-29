import { NextRequest } from 'next/server'
import { loadCustomReports, saveCustomReports } from '@/lib/custom-reports'
import { reportOperationRunning } from '@/lib/report-generation'

export const dynamic = 'force-dynamic'

export async function GET() {
  try {
    const reports = loadCustomReports()
    const pages = reports.map(r => ({
      id: r.slug,
      slug: r.slug,
      name: r.name ?? r.slug,
      timeStart: r.timeStart ?? null,
      timeEnd: r.timeEnd ?? null,
      type: r.type ?? 'CUSTOM',
      totalPosts: r.totalPosts ?? null,
      relevantPosts: r.relevantPosts ?? null,
      status: r.status ?? 'ACTIVE',
      createdAt: r.createdAt ?? null,
      error: r.error ?? null,
    }))
    return Response.json({ status: 'success', pages, busy: reportOperationRunning() })
  } catch {
    return Response.json({ error: 'Could not load custom reports' }, { status: 500 })
  }
}

export async function DELETE(req: NextRequest) {
  const { slug } = await req.json()
  if (!slug || !/^[a-z0-9_-]+$/.test(slug)) {
    return Response.json({ error: 'Invalid slug' }, { status: 400 })
  }
  try {
    const reports = loadCustomReports()
    if (reports.some(report => report.slug === slug && report.status === 'PENDING')) {
      return Response.json({ error: 'This report is still pending.' }, { status: 409 })
    }
    saveCustomReports(reports.filter(report => report.slug !== slug))
    return Response.json({ status: 'success' })
  } catch (e: any) {
    return Response.json({ error: e.message }, { status: 500 })
  }
}
