import { useEffect, useState } from 'react'

type SpatialFrame = {
  frame_id: string
  parent_frame_id: string | null
  level: string
  unit: string
  position: { x: string | number; y: string | number; z: string | number }
  entity_id?: string | null
}

const levels = [
  ['universe', '宇宙'],
  ['supercluster', '超星系团'],
  ['cluster', '星系团'],
  ['group', '星系群'],
  ['galaxy', '星系'],
  ['stellar_cluster', '星团'],
  ['star_system', '恒星系统'],
  ['planetary_body', '行星级天体'],
  ['city', '城市/局部区域'],
] as const

export default function SpatialFramePanel({ worldId }: { worldId: string }) {
  const [frames, setFrames] = useState<SpatialFrame[]>([])
  const [hasMore, setHasMore] = useState(false)
  const [nextOffset, setNextOffset] = useState(0)
  const [loadingMore, setLoadingMore] = useState(false)
  const [frameId, setFrameId] = useState('')
  const [parentFrameId, setParentFrameId] = useState('')
  const [level, setLevel] = useState('universe')
  const [unit, setUnit] = useState('m')
  const [position, setPosition] = useState({ x: '0', y: '0', z: '0' })
  const [status, setStatus] = useState('读取世界参考系目录…')
  const [composed, setComposed] = useState<any>(null)
  const [subtree, setSubtree] = useState<{ root_frame_id: string; total: number; items: Array<SpatialFrame & { depth: number }> } | null>(null)
  const [busy, setBusy] = useState(false)

  const loadFrames = async (requestedOffset = 0, append = false) => {
    try {
      const query = new URLSearchParams({ limit: '100', offset: String(requestedOffset) })
      const response = await fetch(
        '/api/v1/spatial/worlds/' + encodeURIComponent(worldId) + '/frames?' + query.toString(),
      )
      if (!response.ok) throw new Error('读取参考系失败：HTTP ' + response.status)
      const data = await response.json() as {
        items: SpatialFrame[]; total: number; has_more: boolean; offset: number
      }
      setFrames(current => append ? [...current, ...data.items] : data.items)
      setHasMore(data.has_more)
      setNextOffset(data.offset + data.items.length)
      setStatus('参考系目录：已载入 ' + (append ? frames.length + data.items.length : data.items.length) + ' / ' + data.total + ' 个节点')
    } catch (error) {
      setStatus(error instanceof Error ? error.message : '参考系目录读取失败')
    } finally {
      setLoadingMore(false)
    }
  }

  useEffect(() => {
    void loadFrames()
  }, [worldId])

  const saveFrame = async () => {
    if (!frameId.trim() || busy) return
    setBusy(true)
    try {
      const token = sessionStorage.getItem('xuanjie_admin_token')
      if (!token) throw new Error('请先登录管理员账户。')
      const response = await fetch(
        '/api/v1/spatial/worlds/' + encodeURIComponent(worldId) + '/frames/' + encodeURIComponent(frameId.trim()),
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
          body: JSON.stringify({
            parent_frame_id: parentFrameId || null, level, unit,
            position: { x: position.x, y: position.y, z: position.z },
          }),
        },
      )
      if (!response.ok) throw new Error('保存参考系失败：HTTP ' + response.status + ' ' + (await response.text()))
      const savedFrameId = frameId.trim()
      setFrameId('')
      setComposed(null)
      await loadFrames()
      setStatus('参考系已保存：' + savedFrameId)
    } catch (error) {
      setStatus(error instanceof Error ? error.message : '参考系保存失败')
    } finally {
      setBusy(false)
    }
  }

  const loadSubtree = async (id: string) => {
    try {
      const query = new URLSearchParams({ max_depth: '8', limit: '100', offset: '0' })
      const response = await fetch(
        '/api/v1/spatial/worlds/' + encodeURIComponent(worldId) + '/frames/' +
        encodeURIComponent(id) + '/subtree?' + query.toString(),
      )
      if (!response.ok) throw new Error('读取空间子树失败：HTTP ' + response.status)
      const data = await response.json() as {
        root_frame_id: string; total: number; items: Array<SpatialFrame & { depth: number }>
      }
      setSubtree(data)
      setStatus('已载入空间子树：' + id + '，共 ' + data.total + ' 个节点')
    } catch (error) {
      setStatus(error instanceof Error ? error.message : '空间子树读取失败')
    }
  }

  const inspectFrame = async (id: string) => {
    try {
      const response = await fetch(
        '/api/v1/spatial/worlds/' + encodeURIComponent(worldId) + '/frames/' + encodeURIComponent(id) + '/position',
      )
      if (!response.ok) throw new Error('读取合成坐标失败：HTTP ' + response.status)
      setComposed(await response.json())
      setStatus('已读取参考系绝对位置：' + id + '（只读）')
    } catch (error) {
      setStatus(error instanceof Error ? error.message : '坐标合成失败')
    }
  }

  return <section className="fixture-toolbar" style={{ display: 'block', marginTop: 12 }}>
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
      <b>多尺度空间参考系目录</b>
      <span>{status}</span>
    </div>
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(140px,1fr))', gap: 8, marginTop: 10 }}>
      <input aria-label="参考系ID" placeholder="参考系ID" value={frameId} onChange={e => setFrameId(e.target.value)} />
      <select aria-label="父参考系" value={parentFrameId} onChange={e => setParentFrameId(e.target.value)}>
        <option value="">根参考系</option>
        {frames.map(frame => <option key={frame.frame_id} value={frame.frame_id}>{frame.frame_id}</option>)}
      </select>
      <select aria-label="空间层级" value={level} onChange={e => setLevel(e.target.value)}>
        {levels.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>
      <select aria-label="物理单位" value={unit} onChange={e => setUnit(e.target.value)}>
        <option value="m">米（m）</option><option value="km">千米（km）</option>
        <option value="AU">天文单位（AU）</option><option value="ly">光年（ly）</option><option value="pc">秒差距（pc）</option>
      </select>
      {(['x', 'y', 'z'] as const).map(axis =>
        <input key={axis} aria-label={axis + '坐标'} value={position[axis]} onChange={e => setPosition(current => ({ ...current, [axis]: e.target.value }))} placeholder={axis + '局部坐标'} />
      )}
      <button className="outline-btn" onClick={() => void saveFrame()} disabled={busy || !frameId.trim()}>{busy ? '保存中…' : '保存参考系'}</button>
    </div>
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 10 }}>
      {frames.map(frame => <div key={frame.frame_id} style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
        <button className="outline-btn" onClick={() => void inspectFrame(frame.frame_id)}>
          {frame.frame_id} · {levels.find(item => item[0] === frame.level)?.[1] ?? frame.level}
        </button>
        <button className="outline-btn" aria-label={'读取子树 ' + frame.frame_id}
          onClick={() => void loadSubtree(frame.frame_id)}>读取子树</button>
      </div>)}
    </div>
    {subtree && <div aria-label="空间子树视图" style={{ marginTop: 10, padding: 10, border: '1px solid var(--border)', borderRadius: 8 }}>
      <b>空间子树：{subtree.root_frame_id}（{subtree.total} 个节点）</b>
      {subtree.items.map(item => <div key={item.frame_id} style={{ paddingLeft: item.depth * 18, marginTop: 6, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <span>{'└ '.repeat(item.depth)}{item.frame_id} · {levels.find(levelItem => levelItem[0] === item.level)?.[1] ?? item.level}</span>
        <button className="outline-btn" onClick={() => void inspectFrame(item.frame_id)}>查看坐标</button>
      </div>)}
    </div>}
    {hasMore && <button className="outline-btn" style={{ marginTop: 8 }} disabled={loadingMore}
      onClick={() => { setLoadingMore(true); void loadFrames(nextOffset, true) }}>
      {loadingMore ? '加载中…' : '加载更多参考系'}
    </button>}
    {composed && <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 160, overflow: 'auto', fontSize: 12, marginTop: 10 }}>
      {JSON.stringify(composed, null, 2)}
    </pre>}
  </section>
}
