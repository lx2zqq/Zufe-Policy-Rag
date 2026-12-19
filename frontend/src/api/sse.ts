import { API_BASE_URL, ApiRequestError } from './http'
import { clearToken, readToken } from './token'
import type { ApiErrorPayload } from './types'

export interface SSEMessage {
  event: string
  data: string
}

interface SSEOptions {
  signal?: AbortSignal
  onEvent: (message: SSEMessage) => void
}

/**
 * 以 Fetch + ReadableStream 消费 SSE。
 * 原生 EventSource 不支持自定义请求头与 POST，因此问答流与续流统一走 fetch。
 */
const STREAM_IDLE_TIMEOUT_MS = 60_000

async function consumeSSE(
  path: string,
  init: RequestInit,
  options: SSEOptions,
): Promise<void> {
  const headers: Record<string, string> = {
    Accept: 'text/event-stream',
    ...(init.headers as Record<string, string> | undefined),
  }
  const token = readToken()
  if (token) {
    headers.Authorization = `Bearer ${token}`
  }

  const url = `${API_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`
  let response: Response
  try {
    response = await fetch(url, {
      ...init,
      headers,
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
    const requestError = await buildRequestError(response)
    const isDisabledAccount =
      response.status === 403 && requestError.code === 'ACCOUNT_DISABLED'
    if (response.status === 401 || isDisabledAccount) {
      clearToken()
      window.dispatchEvent(new Event('auth:unauthorized'))
    }
    throw requestError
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
      // 回调在读取循环的 try/catch 之外执行，避免业务回调异常被吞成网络错误。
      options.onEvent(message)
    }
  }

  const drainBuffer = (): void => {
    let boundary = buffer.indexOf('\n\n')
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      dispatch(block)
      boundary = buffer.indexOf('\n\n')
    }
  }

  // 单次读取的空闲超时保护：后端长时间无任何事件时主动取消流，避免页面永久 pending。
  const readChunk = async (): Promise<ReadableStreamReadResult<Uint8Array>> => {
    let idle = false
    const timer = window.setTimeout(() => {
      idle = true
      void reader.cancel().catch(() => undefined)
    }, STREAM_IDLE_TIMEOUT_MS)
    try {
      const result = await reader.read()
      if (idle) {
        throw new ApiRequestError('流式响应超时，请稍后重试', 'STREAM_TIMEOUT')
      }
      return result
    } catch (error) {
      if (idle) {
        throw new ApiRequestError('流式响应超时，请稍后重试', 'STREAM_TIMEOUT')
      }
      throw error
    } finally {
      window.clearTimeout(timer)
    }
  }

  try {
    while (true) {
      let chunk: ReadableStreamReadResult<Uint8Array>
      try {
        chunk = await readChunk()
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') {
          throw error
        }
        if (error instanceof ApiRequestError) {
          throw error
        }
        throw new ApiRequestError(
          '流式连接中断，请稍后重试',
          'STREAM_INTERRUPTED',
        )
      }
      if (chunk.done) {
        break
      }
      buffer += decoder.decode(chunk.value, { stream: true })
      // 每轮归一化 CRLF；若 \r 与 \n 被拆到两个分片，下一轮会合并后处理。
      buffer = buffer.replace(/\r\n/g, '\n')
      drainBuffer()
    }
    buffer += decoder.decode()
    buffer = buffer.replace(/\r\n/g, '\n')
    if (buffer.trim()) {
      dispatch(buffer)
    }
  } catch (error) {
    await reader.cancel().catch(() => undefined)
    throw error
  } finally {
    reader.releaseLock()
  }
}

export async function postSSE(
  path: string,
  payload: unknown,
  options: SSEOptions,
): Promise<void> {
  await consumeSSE(
    path,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    options,
  )
}

export async function getSSE(
  path: string,
  options: SSEOptions,
): Promise<void> {
  await consumeSSE(
    path,
    {
      method: 'GET',
    },
    options,
  )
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
    payload?.detail,
  )
}
