import { useEffect, useRef, useState } from 'react'

type SpatialFrame = {
  frame_id: string
  parent_frame_id: string | null
  level: string
  unit: string
  position: { x: string | number; y: string | number; z: string | number }
  orientation?: { x: number; y: number; z: number; w: number }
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

type CameraViewportBounds = { min_x:string; max_x:string; min_y:string; max_y:string; min_z:string; max_z:string; key:string }

type SpatialTileFrame = SpatialFrame & {
  tile_key: string
  position_m: { x: string; y: string; z: string }
}

export default function SpatialFramePanel({
  worldId,
  onTilesLoaded,
  onFocusFrame,
  onEnterFrame,
  activeFrameId,
  viewportBounds,
}: {
  worldId: string
  onTilesLoaded?: (frames: SpatialTileFrame[], tileSizeM: string) => void
  onFocusFrame?: (frameId: string) => void
  onEnterFrame?: (frameId: string) => void
  activeFrameId?: string
  viewportBounds?: CameraViewportBounds
}) {
  const [frames, setFrames] = useState<SpatialFrame[]>([])
  const [activeReferenceFrameId, setActiveReferenceFrameId] = useState<string | undefined>(undefined)
  const [hasMore, setHasMore] = useState(false)
  const [nextOffset, setNextOffset] = useState(0)
  const [loadingMore, setLoadingMore] = useState(false)
  const [frameId, setFrameId] = useState('')
  const [parentFrameId, setParentFrameId] = useState('')
  const [level, setLevel] = useState('universe')
  const [unit, setUnit] = useState('m')
  const [position, setPosition] = useState({ x: '0', y: '0', z: '0' })
  const [orientation, setOrientation] = useState({ x: '0', y: '0', z: '0', w: '1' })
  const [status, setStatus] = useState('读取世界参考系目录…')
  const [composed, setComposed] = useState<any>(null)
  const [subtree, setSubtree] = useState<{ root_frame_id: string; total: number; items: Array<SpatialFrame & { depth: number }> } | null>(null)
  const [busy, setBusy] = useState(false)
  const [autoViewportLoading, setAutoViewportLoading] = useState(false)
  const [viewportLoadCount, setViewportLoadCount] = useState(0)
  const [tileBounds, setTileBounds] = useState({ min_x: '0', max_x: '20000000', min_y: '-1000000', max_y: '1000000', min_z: '-1000000', max_z: '1000000' })
  const [tileSize, setTileSize] = useState('10000000')
  const [tileResult, setTileResult] = useState<{ items: SpatialTileFrame[]; matched_count: number; scan_complete: boolean; has_more: boolean; offset: number; limit: number; candidate_offset: number; next_candidate_offset: number; tile_size_m: string } | null>(null)
  const tileCache = useRef(new Map<string, { at: number; data: any }>())
  const tileAbort = useRef<AbortController | null>(null)

  const loadFrames = async (requestedOffset = 0, append = false) => {
    try {
      const query = new URLSearchParams({ limit: '500', offset: String(requestedOffset) })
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
    tileCache.current.clear()
    setFrames([])
    setSubtree(null)
    setActiveReferenceFrameId(undefined)
    setTileResult(null)
    void loadFrames()
    return () => tileAbort.current?.abort()
  }, [worldId])

  useEffect(() => { setActiveReferenceFrameId(activeFrameId) }, [activeFrameId])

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
            orientation: { x: Number(orientation.x), y: Number(orientation.y), z: Number(orientation.z), w: Number(orientation.w) },
          }),
        },
      )
      if (!response.ok) throw new Error('保存参考系失败：HTTP ' + response.status + ' ' + (await response.text()))
      const savedFrameId = frameId.trim()
      tileAbort.current?.abort()
      tileCache.current.clear()
      setTileResult(null)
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

  const loadTiles = async (offset = 0, candidateOffset = 0, append = false, viewport?: CameraViewportBounds, requestedParentId?: string) => {
    const parentId = requestedParentId || activeReferenceFrameId || subtree?.root_frame_id || parentFrameId || frames.find(frame => frame.level === 'universe')?.frame_id
    if (!parentId) {
      setStatus('请先创建或选择一个父参考系，再查询其局部空间瓦片。')
      return
    }
    const spanX=viewport?Math.max(1,Number(viewport.max_x)-Number(viewport.min_x)):0
    const spanY=viewport?Math.max(1,Number(viewport.max_y)-Number(viewport.min_y)):0
    const padX=viewport?Math.ceil(spanX*.05):0
    const padY=viewport?Math.ceil(spanY*.05):0
    const padZ=viewport?Math.ceil(Math.max(1,Number(viewport.max_z)-Number(viewport.min_z))*.05):0
    const activeBounds=viewport?{
      min_x:String(Math.floor(Number(viewport.min_x))-padX),
      max_x:String(Math.ceil(Number(viewport.max_x))+padX),
      min_y:String(Math.floor(Number(viewport.min_y))-padY),
      max_y:String(Math.ceil(Number(viewport.max_y))+padY),
      min_z:String(Math.floor(Number(viewport.min_z))-padZ),
      max_z:String(Math.ceil(Number(viewport.max_z))+padZ),
    }:tileBounds
    const query = new URLSearchParams({
      ...activeBounds, tile_size_m: tileSize, limit: '500',
      offset: String(offset), candidate_offset: String(candidateOffset),
    })
    const cacheKey = worldId + '|' + parentId + '|' + query.toString()
    const cached = tileCache.current.get(cacheKey)
    if (cached && Date.now() - cached.at < 30000) {
      const next = append && tileResult
        ? { ...cached.data, items: [...tileResult.items, ...cached.data.items],
            matched_count: tileResult.candidate_offset === cached.data.candidate_offset ? cached.data.matched_count : tileResult.matched_count + cached.data.matched_count }
        : cached.data
      setTileResult(next)
      onTilesLoaded?.(next.items, next.tile_size_m)
      setStatus('已从30秒缓存读取空间瓦片：' + cached.data.items.length + ' 个')
      return
    }
    tileAbort.current?.abort()
    const controller = new AbortController()
    tileAbort.current = controller
    try {
      const response = await fetch(
        '/api/v1/spatial/worlds/' + encodeURIComponent(worldId) + '/frames/' +
        encodeURIComponent(parentId) + '/tiles?' + query.toString(),
        { signal: controller.signal },
      )
      if (!response.ok) throw new Error('空间瓦片查询失败：HTTP ' + response.status)
      const data = await response.json()
      if (controller.signal.aborted) return
      tileCache.current.set(cacheKey, { at: Date.now(), data })
      while (tileCache.current.size > 64) {
        const oldest = tileCache.current.keys().next().value
        if (oldest === undefined) break
        tileCache.current.delete(oldest)
      }
      const next = append && tileResult
        ? { ...data, items: [...tileResult.items, ...data.items],
            matched_count: tileResult.candidate_offset === data.candidate_offset ? data.matched_count : tileResult.matched_count + data.matched_count }
        : data
      setTileResult(next)
      onTilesLoaded?.(next.items, next.tile_size_m)
      setStatus('空间瓦片已加载：本批命中 ' + data.matched_count + ' 个子参考系')
    } catch (error) {
      if (error instanceof Error && error.name === 'AbortError') return
      setStatus(error instanceof Error ? error.message : '空间瓦片加载失败')
    }
  }

  useEffect(() => {
    if (!autoViewportLoading || !viewportBounds) return
    setViewportLoadCount(count => count + 1)
    setStatus('相机视野已更新，正在自动加载对应空间瓦片…')
    void loadTiles(0, 0, false, viewportBounds)
  }, [autoViewportLoading, viewportBounds?.key, worldId])

  const enterReferenceFrame = (id: string) => {
    setActiveReferenceFrameId(id)
    setSubtree(null)
    onEnterFrame?.(id)
    setStatus('已切换观察参考系：' + id + '；三维场景将以该参考系为局部原点。')
    void loadTiles(0, 0, false, undefined, id)
  }

  const inspectFrame = async (id: string) => {
    onFocusFrame?.(id)
    try {
      const response = await fetch(
        '/api/v1/spatial/worlds/' + encodeURIComponent(worldId) + '/frames/' + encodeURIComponent(id) + '/position',
      )
      if (!response.ok) throw new Error('读取合成坐标失败：HTTP ' + response.status)
      const absolute = await response.json()
      if (activeReferenceFrameId && activeReferenceFrameId !== id) {
        const relativeResponse = await fetch(
          '/api/v1/spatial/worlds/' + encodeURIComponent(worldId) + '/frames/' +
          encodeURIComponent(id) + '/relative-position?origin_frame_id=' + encodeURIComponent(activeReferenceFrameId),
        )
        if (!relativeResponse.ok) throw new Error('读取相对参考系坐标失败：HTTP ' + relativeResponse.status)
        absolute.relative_to_active_frame = await relativeResponse.json()
      }
      setComposed(absolute)
      setStatus('已读取参考系绝对位置' + (activeReferenceFrameId ? '及相对当前参考系坐标' : '') + '：' + id + '（只读）')
    } catch (error) {
      setStatus(error instanceof Error ? error.message : '坐标合成失败')
    }
  }

  return <section className="fixture-toolbar" style={{ display: 'block', marginTop: 12 }}>
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
      <b>多尺度空间参考系目录</b>
      {(activeReferenceFrameId || activeFrameId) && <span style={{ fontSize: 11 }}>当前局部原点：{activeReferenceFrameId || activeFrameId}</span>}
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
      {(['x', 'y', 'z', 'w'] as const).map(axis =>
        <input key={'orientation-' + axis} aria-label={'姿态四元数 ' + axis} value={orientation[axis]} onChange={e => setOrientation(current => ({ ...current, [axis]: e.target.value }))} placeholder={'姿态 ' + axis} />
      )}
      <button className="outline-btn" onClick={() => void saveFrame()} disabled={busy || !frameId.trim()}>{busy ? '保存中…' : '保存参考系'}</button>
      <span style={{ gridColumn: '1 / -1', fontSize: 11, opacity: .72 }}>姿态采用单位四元数 x/y/z/w；默认 (0,0,0,1) 表示不旋转。</span>
    </div>
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 10 }}>
      {frames.map(frame => <div key={frame.frame_id} style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
        <button className="outline-btn" onClick={() => void inspectFrame(frame.frame_id)}>
          {frame.frame_id} · {levels.find(item => item[0] === frame.level)?.[1] ?? frame.level}
        </button>
        <button className="outline-btn" aria-label={'读取子树 ' + frame.frame_id}
          onClick={() => void loadSubtree(frame.frame_id)}>读取子树</button>
        <button className="outline-btn" aria-label={'进入参考系 ' + frame.frame_id}
          aria-pressed={activeReferenceFrameId === frame.frame_id}
          onClick={() => enterReferenceFrame(frame.frame_id)}>进入此参考系</button>
      </div>)}
    </div>
    {subtree && <div aria-label="空间子树视图" style={{ marginTop: 10, padding: 10, border: '1px solid var(--border)', borderRadius: 8 }}>
      <b>空间子树：{subtree.root_frame_id}（{subtree.total} 个节点）</b>
      {subtree.items.map(item => <div key={item.frame_id} style={{ paddingLeft: item.depth * 18, marginTop: 6, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <span>{'└ '.repeat(item.depth)}{item.frame_id} · {levels.find(levelItem => levelItem[0] === item.level)?.[1] ?? item.level}</span>
        <button className="outline-btn" onClick={() => void inspectFrame(item.frame_id)}>查看坐标</button>
      </div>)}
    </div>}
    <div aria-label="空间瓦片查询" style={{ marginTop: 12, padding: 10, border: '1px solid var(--border)', borderRadius: 8 }}>
      <b>局部空间区域 / 瓦片查询（父参考系局部米制坐标）</b>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(110px,1fr))', gap: 6, marginTop: 8 }}>
        {(['min_x', 'max_x', 'min_y', 'max_y', 'min_z', 'max_z'] as const).map(key =>
          <label key={key} style={{ display: 'grid', gap: 3, fontSize: 11 }}>
            {key}
            <input aria-label={'瓦片边界 ' + key} value={tileBounds[key]}
              onChange={event => setTileBounds(current => ({ ...current, [key]: event.target.value }))} />
          </label>
        )}
        <label style={{ display: 'grid', gap: 3, fontSize: 11 }}>
          瓦片尺寸（米）
          <input aria-label="瓦片尺寸" value={tileSize} onChange={event => setTileSize(event.target.value)} />
        </label>
        <button className="outline-btn" onClick={() => void loadTiles(0)}>加载空间瓦片</button>
        <button className="outline-btn" aria-pressed={autoViewportLoading}
          onClick={() => setAutoViewportLoading(value => !value)}>
          {autoViewportLoading ? '关闭相机视野自动加载' : '开启相机视野自动加载'}
        </button>
        <span aria-label="相机视野加载计数" style={{ alignSelf: 'center', fontSize: 12 }}>相机视野自动加载次数：{viewportLoadCount}</span>
      </div>
      {tileResult && <button className="outline-btn" style={{ marginTop: 8 }} onClick={() => {
        tileAbort.current?.abort()
        tileCache.current.clear()
        setTileResult(null)
        onTilesLoaded?.([], tileSize)
        setStatus('已卸载当前空间瓦片节点；场景对象随之释放。')
      }}>卸载已加载空间节点</button>}
      {tileResult && <div aria-label="空间瓦片结果" style={{ marginTop: 8 }}>
        <div>命中 {tileResult.matched_count} 个节点 · 已扫描完整：{tileResult.scan_complete ? '是' : '否'}</div>
        {tileResult.items.map(item => <div key={item.frame_id} style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 5 }}>
          <span>{item.frame_id} · {item.tile_key} · ({item.position_m.x}, {item.position_m.y}, {item.position_m.z}) m</span>
          <button className="outline-btn" onClick={() => void inspectFrame(item.frame_id)}>定位坐标</button>
        </div>)}
        {tileResult.has_more && <button className="outline-btn" style={{ marginTop: 6 }}
          onClick={() => tileResult.offset + tileResult.limit < tileResult.matched_count
            ? void loadTiles(tileResult.offset + tileResult.limit, tileResult.candidate_offset, true)
            : void loadTiles(0, tileResult.next_candidate_offset, true)}>
          {tileResult.offset + tileResult.limit < tileResult.matched_count ? '加载本批下一页' : '继续扫描下一批空间瓦片'}
        </button>}
        {!tileResult.scan_complete && <p>当前扫描达到候选节点上限，结果可能不完整；请缩小区域或按父参考系分区查询。</p>}
      </div>}
    </div>
    {hasMore && <button className="outline-btn" style={{ marginTop: 8 }} disabled={loadingMore}
      onClick={() => { setLoadingMore(true); void loadFrames(nextOffset, true) }}>
      {loadingMore ? '加载中…' : '加载更多参考系'}
    </button>}
    {composed && <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 160, overflow: 'auto', fontSize: 12, marginTop: 10 }}>
      {JSON.stringify(composed, null, 2)}
    </pre>}
  </section>
}
