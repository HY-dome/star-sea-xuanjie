export type SimulationStreamMessage = {
  message_version: number
  message_id: string
  message_type: string
  world_id: string
  simulation_tick: number | null
  entity_id: string
  event_id: string | null
  state_version: number
  payload: {
    world_id: string
    entity_id: string
    state: Record<string, unknown>
    state_version: number
    exists: boolean
  }
}

/**
 * 使用当前登录会话申请一次性短时票据，再建立只读世界状态流。
 * 返回关闭连接的函数。票据不复用，也不把长期会话令牌放进 WebSocket URL。
 */
export async function openSimulationStream(
  worldId: string,
  onMessage: (message: SimulationStreamMessage) => void,
  onError?: (error: Error) => void,
): Promise<() => void> {
  const token = sessionStorage.getItem('xuanjie_admin_token')
  if (!token) throw new Error('请先登录，再连接世界模拟实时状态流。')

  const ticketResponse = await fetch('/api/auth/ws-ticket', {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + token },
  })
  if (!ticketResponse.ok) {
    throw new Error('申请实时连接票据失败（HTTP ' + ticketResponse.status + '）。')
  }
  const ticketData = await ticketResponse.json() as { ticket?: string; expires_in?: number }
  if (!ticketData.ticket) throw new Error('服务器未返回有效的实时连接票据。')

  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const url = protocol + '//' + window.location.host + '/api/v1/simulation/stream?world_id=' +
    encodeURIComponent(worldId) + '&ticket=' + encodeURIComponent(ticketData.ticket)
  const socket = new WebSocket(url)

  return await new Promise<() => void>((resolve, reject) => {
    let settled = false
    socket.addEventListener('open', () => {
      settled = true
      resolve(() => socket.close(1000, '客户端主动关闭'))
    }, { once: true })
    socket.addEventListener('message', (event) => {
      try {
        const message = JSON.parse(String(event.data)) as SimulationStreamMessage | { message_type: string }
        if (message.message_type !== 'PONG' && 'entity_id' in message) onMessage(message)
      } catch {
        onError?.(new Error('实时状态流收到无法解析的消息。'))
      }
    })
    socket.addEventListener('error', () => {
      const error = new Error('世界模拟实时连接发生错误。')
      onError?.(error)
      if (!settled) {
        settled = true
        reject(error)
      }
    })
    socket.addEventListener('close', (event) => {
      if (!settled) {
        settled = true
        reject(new Error('世界模拟实时连接未能建立（关闭代码 ' + event.code + '）。'))
      }
    }, { once: true })
  })
}
