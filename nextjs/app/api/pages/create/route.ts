import { NextRequest, NextResponse } from 'next/server'
import { acquireReport, generateReport, releaseReport, reportBusy, reportProcess } from '@/lib/report-generation'
import { CustomReport, loadCustomReports, saveCustomReports } from '@/lib/custom-reports'
import { existsSync } from 'node:fs'
import { join } from 'node:path'

export const dynamic = 'force-dynamic'

function slugify(name: string) {
  return name
    .toLowerCase()
    .normalize('NFD').replace(/[̀-ͯ]/g, '') // strip Vietnamese diacritics
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '') || 'report'
}

async function finishReport(report: CustomReport, withInsights: boolean) {
  const { slug, timeStart, timeEnd } = report
  let result: Partial<CustomReport>
  try {
    const args = [timeStart!, timeEnd!, slug]
    if (withInsights) args.push('insights')
    const output = await generateReport('generate_range.py', args)
    const summary = output.split('\n').find(line => line.startsWith('OK:'))
    if (!summary) throw new Error('Report generator did not return a summary')
    const [total, relevant] = summary.split(':').slice(-2).map(Number)
    if (!Number.isFinite(total) || !Number.isFinite(relevant)) throw new Error('Invalid report counts')
    result = { status: 'ACTIVE', totalPosts: total, relevantPosts: relevant }
  } catch (error) {
    const failure = error as Error & { killed?: boolean; stderr?: string }
    console.error('Custom report generation failed:', slug, failure.stderr || failure.message)
    const message = failure.killed ? 'Report generation timed out. Try a shorter date range.'
      : failure.stderr?.includes('No data for ') ? 'No data found for this date range.'
      : 'Report generation failed. Try creating it again.'
    result = { status: 'FAILED', error: message }
  }
  try {
    const reports = loadCustomReports()
    const current = reports.find(item => item.slug === slug && item.status === 'PENDING')
    if (current) {
      Object.assign(current, result)
      delete current.generationProcess
      saveCustomReports(reports)
    }
  } catch (error) {
    console.error('Could not save custom report status:', slug, error)
  } finally {
    releaseReport()
  }
}

export async function POST(req: NextRequest) {
  const { name, timeStart, timeEnd, insights } = await req.json()

  if (typeof name !== 'string' || !name.trim() || typeof timeStart !== 'string' || typeof timeEnd !== 'string') {
    return NextResponse.json({ status: 'error', message: 'name, timeStart, timeEnd required' }, { status: 400 })
  }
  if (!/^\d{4}-\d{2}-\d{2}$/.test(timeStart) || !/^\d{4}-\d{2}-\d{2}$/.test(timeEnd)) {
    return NextResponse.json({ status: 'error', message: 'Invalid date format' }, { status: 400 })
  }
  if (timeStart > timeEnd) {
    return NextResponse.json({ status: 'error', message: 'End date must be on or after the start date.' }, { status: 400 })
  }

  if (!acquireReport()) {
    return NextResponse.json({ status: 'error', message: reportBusy }, { status: 409 })
  }

  try {
    const reports = loadCustomReports()
    const baseSlug = slugify(name)
    const existingSlugs = new Set(reports.map(r => r.slug))
    let slug = baseSlug
    let n = 1
    while (existingSlugs.has(slug) || existsSync(join(process.cwd(), 'public', slug + '.html'))) {
      slug = baseSlug + '-' + n++
    }

    const report: CustomReport = {
      slug,
      name,
      timeStart,
      timeEnd,
      type: 'CUSTOM',
      status: 'PENDING',
      createdAt: new Date().toISOString(),
      generationProcess: reportProcess,
    }
    saveCustomReports([report, ...reports])
    void finishReport(report, insights === true)
    return NextResponse.json({ status: 'pending', slug }, { status: 202 })
  } catch (error) {
    releaseReport()
    console.error('Could not start custom report:', error)
    return NextResponse.json({ status: 'error', message: 'Could not start report generation.' }, { status: 500 })
  }
}
