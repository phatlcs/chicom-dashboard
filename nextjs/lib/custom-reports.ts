import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { reportOperationRunning, reportProcess } from './report-generation'

const directory = join(process.cwd(), 'data')
const file = join(directory, 'reports.json')

export interface CustomReport {
  slug: string
  name?: string
  type?: string
  timeStart?: string
  timeEnd?: string
  totalPosts?: number
  relevantPosts?: number
  status?: 'PENDING' | 'ACTIVE' | 'FAILED'
  createdAt?: string
  generationProcess?: string
  error?: string
}

export function saveCustomReports(reports: CustomReport[]) {
  mkdirSync(directory, { recursive: true })
  const staged = join(directory, '.reports.json.tmp')
  writeFileSync(staged, JSON.stringify(reports, null, 2))
  renameSync(staged, file)
}

export function loadCustomReports(): CustomReport[] {
  let reports: CustomReport[]
  try {
    reports = JSON.parse(readFileSync(file, 'utf8'))
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return []
    throw error
  }
  let interrupted = false
  for (const report of reports) {
    if (report.status === 'PENDING' && (report.generationProcess !== reportProcess || !reportOperationRunning())) {
      report.status = 'FAILED'
      report.error = 'Report generation was interrupted. Create the report again.'
      delete report.generationProcess
      interrupted = true
    }
  }
  if (interrupted) saveCustomReports(reports)
  return reports
}
