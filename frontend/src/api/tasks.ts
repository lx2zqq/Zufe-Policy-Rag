import type { AdvisoryNoteOut, RuleSourceSpec } from './assistance'
import http from './http'

export type TaskStatus =
  | 'planned'
  | 'preparing'
  | 'submitted_by_student'
  | 'waiting_result'
  | 'completed'
  | 'cancelled'

export type TaskItemType = 'material' | 'step' | 'verify'
export type TaskItemStatus = 'pending' | 'done'

export interface TaskProgress {
  total: number
  done: number
  required_total: number
  required_done: number
}

export interface PersonalTaskItem {
  id: number
  item_key: string
  item_type: TaskItemType
  label: string
  required: boolean
  status: TaskItemStatus
  source_keys: string[]
  sort_order: number
  updated_at: string
}

export interface TaskSourceLink {
  id: number
  title: string
}

export interface TaskSnapshot {
  rule_key?: string
  revision?: number
  rule_title?: string
  overall_status?: string
  result_summary?: string
  sources?: RuleSourceSpec[]
  advisory_notes?: AdvisoryNoteOut[]
  process_id?: number
  process_name?: string
  category?: string | null
  steps?: Record<string, unknown>
  source_docs?: TaskSourceLink[]
  source_notices?: TaskSourceLink[]
  custom?: boolean
  note?: string
}

export interface PersonalTask {
  id: number
  process_name: string
  scenario: string | null
  status: TaskStatus
  due_at: string | null
  source_evaluation_id: number | null
  source_process_id: number | null
  snapshot: TaskSnapshot
  management_mode: string
  progress: TaskProgress
  items: PersonalTaskItem[]
  created_at: string
  updated_at: string
}

export interface CustomTaskItemInput {
  label: string
  item_type: TaskItemType
  required: boolean
}

export interface CreateTaskPayload {
  source_evaluation_id?: number
  source_process_id?: number
  process_name?: string
  due_at?: string | null
  note?: string | null
  items?: CustomTaskItemInput[]
  task_id?: number
  delete_replaced_evaluation?: boolean
}

export interface UpdateTaskPayload {
  status?: TaskStatus
  due_at?: string | null
}

export const TASK_STATUS_LABELS: Record<TaskStatus, string> = {
  planned: '已规划',
  preparing: '准备中',
  submitted_by_student: '已自行提交',
  waiting_result: '等待结果',
  completed: '已完成',
  cancelled: '已取消',
}

export const TASK_ITEM_TYPE_LABELS: Record<TaskItemType, string> = {
  material: '材料',
  step: '步骤',
  verify: '核实',
}

export async function createTask(payload: CreateTaskPayload): Promise<PersonalTask> {
  const { data } = await http.post<PersonalTask>('/me/tasks', payload)
  return data
}

export async function listTasks(status?: TaskStatus): Promise<PersonalTask[]> {
  const { data } = await http.get<PersonalTask[]>('/me/tasks', {
    params: status ? { status } : undefined,
  })
  return data
}

export async function getTask(taskId: number): Promise<PersonalTask> {
  const { data } = await http.get<PersonalTask>(`/me/tasks/${taskId}`)
  return data
}

export async function updateTask(
  taskId: number,
  payload: UpdateTaskPayload,
): Promise<PersonalTask> {
  const { data } = await http.patch<PersonalTask>(`/me/tasks/${taskId}`, payload)
  return data
}

export async function updateTaskItem(
  taskId: number,
  itemId: number,
  status: TaskItemStatus,
): Promise<PersonalTask> {
  const { data } = await http.patch<PersonalTask>(
    `/me/tasks/${taskId}/items/${itemId}`,
    { status },
  )
  return data
}

export async function deleteTask(
  taskId: number,
  options: { deleteEvaluation?: boolean } = {},
): Promise<void> {
  await http.delete(`/me/tasks/${taskId}`, {
    params: options.deleteEvaluation ? { delete_evaluation: true } : undefined,
  })
}
