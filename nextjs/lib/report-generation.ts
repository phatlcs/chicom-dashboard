import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { join } from 'node:path'
import { promisify } from 'node:util'

const runFile = promisify(execFile)
const state = globalThis as typeof globalThis & { agsReportRunning?: boolean; agsReportProcess?: string }

export const reportProcess = state.agsReportProcess ??= randomUUID()
export const reportBusy = 'A report or data upload is already running. Please wait for it to finish.'

export function reportOperationRunning() {
  return state.agsReportRunning === true
}

export function acquireReport() {
  if (reportOperationRunning()) return false
  state.agsReportRunning = true
  return true
}

export function releaseReport() {
  state.agsReportRunning = false
}

export async function generateReport(script: string, args: string[], timeout = 300000) {
  const cwd = process.cwd()
  const backend = join(cwd, '..', 'backend')
  const { stdout } = await runFile(
    process.env.REPORT_PYTHON || 'python3.9',
    [join(backend, 'report_worker.py'), join(backend, script), ...args],
    { cwd, timeout, killSignal: 'SIGKILL', encoding: 'utf8' },
  )
  return stdout.trim()
}
