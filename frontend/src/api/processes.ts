import http from './http'

export interface ProcessChecklistFields {
  steps: string[]
  materials: string
  location: string
  deadline: string
  basis_clauses: string
}

export interface ProcessChecklistItem {
  id: number
  process_name: string
  category: string | null
  steps: ProcessChecklistFields
  source_doc_ids: number[]
  source_notice_ids: number[]
  updated_at: string
}

export async function listProcesses(category?: string): Promise<ProcessChecklistItem[]> {
  const { data } = await http.get<ProcessChecklistItem[]>('/processes', {
    params: category ? { category } : undefined,
  })
  return data
}
