export type BuildState = 'awaiting_approval' | 'running' | 'paused' | 'blocked' | 'done' | 'stopped'
export type BuildAction = 'approve' | 'pause' | 'resume' | 'stop' | 'skip'

export interface BuildTask {
  n: number
  title: string
  description: string
  checks: string[]
  status: 'pending' | 'in_progress' | 'completed' | 'blocked' | 'skipped'
  attempts: number
  cost: number
  score: number | null
  summary: string
  problems: string[]
}

export interface Build {
  project_id: string
  name: string
  running: boolean
  state: BuildState
  vision: string
  tasks: BuildTask[]
  cost: number
  report: string
  log: string[]
  updated_at?: string
}
