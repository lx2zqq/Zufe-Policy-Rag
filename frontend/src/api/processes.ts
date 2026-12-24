import http from './http'

export type ProcessStepsMode = 'ordered' | 'category'

export interface ProcessChecklistFields {
  steps: string[]
  steps_mode?: ProcessStepsMode | null
  materials: string
  location: string
  deadline: string
  basis_clauses: string
}

export interface ProcessSourceLink {
  id: number
  title: string
}

export interface ProcessChecklistItem {
  id: number
  process_name: string
  category: string | null
  steps: ProcessChecklistFields
  source_doc_ids: number[]
  source_notice_ids: number[]
  source_docs: ProcessSourceLink[]
  source_notices: ProcessSourceLink[]
  updated_at: string
}

export async function listProcesses(category?: string): Promise<ProcessChecklistItem[]> {
  const { data } = await http.get<ProcessChecklistItem[]>('/processes', {
    params: category ? { category } : undefined,
  })
  return data
}
