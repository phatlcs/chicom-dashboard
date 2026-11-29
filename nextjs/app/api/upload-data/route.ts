import { NextRequest, NextResponse } from 'next/server'
import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { promisify } from 'node:util'
import { writeFileSync, unlinkSync, existsSync } from 'fs'
import { join } from 'path'
import { tmpdir } from 'os'
import { acquireReport, releaseReport, reportBusy } from '@/lib/report-generation'

const runFile = promisify(execFile)

export async function POST(req: NextRequest) {
  if (!acquireReport()) {
    return NextResponse.json({ error: reportBusy }, { status: 409 })
  }
  let tmpPath = ''
  try {
    const form = await req.formData()
    const file = form.get('file') as File | null
    if (!file) {
      return NextResponse.json({ error: 'No file provided' }, { status: 400 })
    }

    const ext = file.name.endsWith('.xlsx') || file.name.endsWith('.xls') ? '.xlsx' : '.csv'
    tmpPath = join(tmpdir(), `boost_upload_${randomUUID()}${ext}`)

    const bytes = await file.arrayBuffer()
    writeFileSync(tmpPath, Buffer.from(bytes))

    const batchLabel = (form.get('batchLabel') as string) || file.name.replace(/\.[^.]+$/, '')

    const root = join(process.cwd(), '..')
    const script = join(root, 'backend', 'import_data.py')

    let stdout = ''
    try {
      const result = await runFile(
        process.env.REPORT_PYTHON || 'python3.9',
        [script, tmpPath, batchLabel],
        { cwd: root, timeout: 120_000, killSignal: 'SIGKILL', encoding: 'utf8' },
      )
      stdout = result.stdout.trim()
    } catch (err: any) {
      const msg = err.stderr || err.message || 'Import script failed'
      return NextResponse.json({ error: msg }, { status: 500 })
    }

    // stdout format: OK:<inserted>:<skipped>:<total>:<errors>
    const result = stdout.split('\n').reverse().find(line => line.startsWith('OK:'))
    if (!result) {
      return NextResponse.json({ error: stdout }, { status: 500 })
    }
    const [, inserted, skipped, total, errors] = result.split(':')
    return NextResponse.json({
      status: 'success',
      inserted: Number(inserted),
      skipped: Number(skipped),
      total: Number(total),
      errors: Number(errors),
    })
  } catch (err: any) {
    return NextResponse.json({ error: err.message }, { status: 500 })
  } finally {
    releaseReport()
    if (tmpPath && existsSync(tmpPath)) {
      try { unlinkSync(tmpPath) } catch {}
    }
  }
}
