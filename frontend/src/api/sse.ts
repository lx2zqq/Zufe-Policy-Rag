import { API_BASE_URL, ApiRequestError } from './http'
import { clearToken, readToken } from './token'
import type { ApiErrorPayload } from './types'

export interface SSEMessage {
  event: string
  data: string
}

interface PostSSEOptions {
  signal?: AbortSignal
  onEvent: (message: SSEMessage) => void
}

/**
 * 以 POST + ReadableStream 消费 SSE。
 * 原生 EventSource 不支持自定义请求头与 POST，因此问答流统一走 fetch。
 */
export async function postSSE(
  path: string,
  payload: unknown,
  options: PostSSEOptions,
): Promise<void> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  }
  const token = readToken()
  if (token) {
    headers.Authorization = `Bearer ${token}`
  }

  const url = `${API_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`
  let response: Response
  try {
    response = await fetch(url, {
      method: 'POST',
      headers,
      body: JSON.stringify(payload),
      signal: options.signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw error
    }
    throw new ApiRequestError(
      '无法连接后端服务，请检查网络或服务状态',
      'NETWORK_ERROR',
    )
  }

  if (!response.ok) {
    if (response.status === 401) {
      clearToken()
      window.dispatchEvent(new Event('auth:unauthorized'))
    }
    throw await buildRequestError(response)
  }
  if (!response.body) {
    throw new ApiRequestError('浏览器不支持流式响应，请使用最新版浏览器', 'STREAM_UNSUPPORTED')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  const dispatch = (block: string): void => {
    const message = parseEventBlock(block)
    if (message) {
      options.onEvent(message)
    }
  }

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) {
        break
      }
      buffer += decoder.decode(value, { stream: true })
      // 每轮归一化 CRLF；若 \r 与 \n 被拆到两个分片，下一轮会合并后处理。
      buffer = buffer.replace(/\r\n/g, '\n')
      let boundary = buffer.indexOf('\n\n')
      while (boundary !== -1) {
        const block = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        dispatch(block)
        boundary = buffer.indexOf('\n\n')
      }
    }
    buffer += decoder.decode()
    buffer = buffer.replace(/\r\n/g, '\n')
    if (buffer.trim()) {
      dispatch(buffer)
    }
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw error
    }
    throw new ApiRequestError(
      '流式连接中断，请稍后重试',
      'STREAM_INTERRUPTED',
    )
  } finally {
    reader.releaseLock()
  }
}

function parseEventBlock(block: string): SSEMessage | null {
  let event = 'message'
  const dataLines: string[] = []

  for (const line of block.split('\n')) {
    if (!line || line.startsWith(':')) {
      continue
    }
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) {
      value = value.slice(1)
    }
    if (field === 'event') {
      event = value || 'message'
    } else if (field === 'data') {
      dataLines.push(value)
    }
  }

  if (!dataLines.length) {
    return null
  }
  return { event, data: dataLines.join('\n') }
}

async function buildRequestError(response: Response): Promise<ApiRequestError> {
  let payload: ApiErrorPayload | null = null
  try {
    payload = (await response.json()) as ApiErrorPayload
  } catch {
    payload = null
  }
  return new ApiRequestError(
    payload?.message || `请求失败（HTTP ${response.status}）`,
    payload?.code || 'STREAM_REQUEST_FAILED',
    response.status,
  )
}
