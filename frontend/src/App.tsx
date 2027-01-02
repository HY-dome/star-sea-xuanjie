import { useMemo, useState } from 'react'
import { Activity, Atom, BrainCircuit, Database, CircleHelp, Clock3, Globe2, Layers3, Orbit, Pause, Play, Radio, Search, Settings2, Sparkles, Telescope, Zap } from 'lucide-react'
import Universe from './Universe'
import SpatialFramePanel from './SpatialFramePanel'
import AdminPanel from './AdminPanel'
import { bodies, layers, type Body } from './data'
import { zhCN, statusLabel } from './i18n.zh-CN'

type Mode='hybrid'|'real'|'fantasy'
export default function App(){
 const [mode,setMode]=useState<Mode>('hybrid')
 const [running,setRunning]=useState(true)
 const [speed,setSpeed]=useState(1)
 const [layer,setLayer]=useState('U06')
 const [selected,setSelected]=useState<Body>(bodies[0])
 const [panel,setPanel]=useState('overview')
 const [testWorldBodies,setTestWorldBodies]=useState<Body[]>([])
 const [testWorldId,setTestWorldId]=useState<string|undefined>(undefined)
 const [testWorldStatus,setTestWorldStatus]=useState('尚未载入数据库测试宇宙')
 const [spatialTileFrames,setSpatialTileFrames]=useState<any[]>([])
 const [spatialTileSizeM,setSpatialTileSizeM]=useState('1000000')
 const [focusedSpatialFrameId,setFocusedSpatialFrameId]=useState<string|undefined>(undefined)
 const [activeSpatialFrameId,setActiveSpatialFrameId]=useState<string|undefined>(undefined)
 const [cameraViewportBounds,setCameraViewportBounds]=useState<{min_x:string;max_x:string;min_y:string;max_y:string;min_z:string;max_z:string;key:string}|undefined>(undefined)
 const [simulationTick,setSimulationTick]=useState(0)
 const [tickBusy,setTickBusy]=useState(false)
 const [snapshotId,setSnapshotId]=useState<string|undefined>(undefined)
 const [snapshotBusy,setSnapshotBusy]=useState(false)
 const [timelineEvents,setTimelineEvents]=useState<any[]>([])
 const [timelineIndex,setTimelineIndex]=useState(0)
 const [replayPreview,setReplayPreview]=useState<any|null>(null)
 const activeLayer=useMemo(()=>layers.find(x=>x[0]===layer),[layer])
 const loadTestWorld=async()=>{
  try{
   setTestWorldStatus('正在创建隔离测试宇宙…')
   const token=sessionStorage.getItem('xuanjie_admin_token')
   if(!token)throw new Error('请先通过管理后台登录管理员账户。')
   const worldId='XH-TEST-UNIVERSE-001'
   const created=await fetch('/api/v1/world/test-fixtures/'+encodeURIComponent(worldId),{method:'POST',headers:{Authorization:'Bearer '+token}})
   if(!created.ok)throw new Error('测试宇宙创建失败：HTTP '+created.status+' '+(await created.text()))
   const response=await fetch('/api/v1/world/test-fixtures/'+encodeURIComponent(worldId))
   if(!response.ok)throw new Error('测试宇宙读取失败：HTTP '+response.status)
   const data=await response.json() as {entities:Array<any>;entity_count:number}
   const loaded:Body[]=data.entities.map((entity,index)=>({
    entityId:entity.entityId,parentId:entity.parentId,entityType:entity.entityType,
    position:entity.position,stateVersion:entity.stateVersion,
    name:entity.name,kind:entity.kind,distance:entity.distance,size:entity.size,
    color:entity.color,orbit:entity.orbit,phase:entity.phase,description:entity.description,
   }))
   setTestWorldBodies(loaded);setTestWorldId(worldId);setSimulationTick(0);setSpatialTileFrames([]);setFocusedSpatialFrameId(undefined);setActiveSpatialFrameId(undefined);setCameraViewportBounds(undefined)
   const firstSelectable=loaded.find(item=>item.kind==='PLANET')??loaded[0]
   if(firstSelectable)setSelected(firstSelectable)
   setTestWorldStatus('数据库已载入：'+data.entity_count+' 个实体，正在建立实时状态流')
  }catch(error){setTestWorldStatus(error instanceof Error?error.message:'测试宇宙载入失败')}
 }
 const createTestSnapshot=async()=>{
  if(!testWorldId){setTestWorldStatus('请先载入数据库测试宇宙。');return}
  if(snapshotBusy)return
  setSnapshotBusy(true)
  try{
   const token=sessionStorage.getItem('xuanjie_admin_token')
   if(!token)throw new Error('管理员会话已失效，请重新登录。')
   const response=await fetch('/api/v1/simulation/worlds/'+encodeURIComponent(testWorldId)+'/ticks/'+simulationTick+'/snapshot',{method:'POST',headers:{Authorization:'Bearer '+token}})
   if(!response.ok)throw new Error('创建世界快照失败：HTTP '+response.status+' '+(await response.text()))
   const data=await response.json()
   setSnapshotId(data.snapshot_id)
   setTestWorldStatus('完整世界快照已保存：实体状态 '+data.entity_count+' 项')
  }catch(error){setTestWorldStatus(error instanceof Error?error.message:'创建快照失败')}
  finally{setSnapshotBusy(false)}
 }
 const inspectTestSnapshot=async()=>{
  if(!snapshotId)return
  try{
   const response=await fetch('/api/v1/simulation/snapshots/'+encodeURIComponent(snapshotId)+'/diff')
   if(!response.ok)throw new Error('读取快照差异失败：HTTP '+response.status)
   const diff=await response.json()
   setTestWorldStatus(diff.matches_snapshot?'当前世界与快照完全一致':'快照差异：新增实体 '+diff.added_entities.length+'，缺失实体 '+diff.missing_entities.length+'，关系新增 '+diff.added_relations.length+'，关系缺失 '+diff.missing_relations.length)
  }catch(error){setTestWorldStatus(error instanceof Error?error.message:'快照差异检查失败')}
 }
 const restoreTestSnapshot=async()=>{
  if(!snapshotId||!testWorldId)return
  if(snapshotBusy)return
  setSnapshotBusy(true)
  try{
   const token=sessionStorage.getItem('xuanjie_admin_token')
   if(!token)throw new Error('管理员会话已失效，请重新登录。')
   const response=await fetch('/api/v1/simulation/snapshots/'+encodeURIComponent(snapshotId)+'/restore',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({restore_key:'browser-restore-'+Date.now()})})
   if(!response.ok)throw new Error('恢复完整世界失败：HTTP '+response.status+' '+(await response.text()))
   const result=await response.json()
   const refreshed=await fetch('/api/v1/world/test-fixtures/'+encodeURIComponent(testWorldId))
   if(!refreshed.ok)throw new Error('恢复后刷新场景失败：HTTP '+refreshed.status)
   const data=await refreshed.json()
   const loaded:Body[]=data.entities.map((entity:any)=>({entityId:entity.entityId,parentId:entity.parentId,entityType:entity.entityType,position:entity.position,stateVersion:entity.stateVersion,name:entity.name,kind:entity.kind,distance:entity.distance,size:entity.size,color:entity.color,orbit:entity.orbit,phase:entity.phase,description:entity.description}))
   setTestWorldBodies(loaded)
   setSelected(current=>loaded.find(item=>item.entityId===current.entityId)??loaded[0]??current)
   setTestWorldStatus('完整世界恢复完成：状态 '+result.entity_count+' 项，拓扑实体 '+result.topology_entity_count+' 项，关系 '+result.relation_count+' 条')
  }catch(error){setTestWorldStatus(error instanceof Error?error.message:'完整世界恢复失败')}
  finally{setSnapshotBusy(false)}
 }
 const loadWorldTimeline=async()=>{
  if(!testWorldId)return
  try{
   const response=await fetch('/api/v1/simulation/worlds/'+encodeURIComponent(testWorldId)+'/timeline?limit=200')
   if(!response.ok)throw new Error('读取世界事件历史失败：HTTP '+response.status)
   const data=await response.json()
   setTimelineEvents(data.events);setTimelineIndex(Math.max(0,data.events.length-1));setReplayPreview(null)
   setTestWorldStatus('世界历史已载入：'+data.events.length+' 条事件记录（只读）')
  }catch(error){setTestWorldStatus(error instanceof Error?error.message:'读取世界历史失败')}
 }

 const inspectTimelineVersion=async()=>{
  const event=timelineEvents[timelineIndex]
  if(!event||!testWorldId)return
  try{
   const url='/api/v1/simulation/worlds/'+encodeURIComponent(testWorldId)+'/entities/'+encodeURIComponent(event.entity_id)+'/replay?state_version='+(event.resulting_state_version??0)
   const response=await fetch(url)
   if(!response.ok)throw new Error('读取历史状态失败：HTTP '+response.status)
   const data=await response.json()
   setReplayPreview(data)
   setTestWorldStatus('只读历史预览：'+data.entity_id+' · 状态版本 v'+data.state_version+'；当前世界未被修改')
  }catch(error){setTestWorldStatus(error instanceof Error?error.message:'历史状态读取失败')}
 }
 const handleSimulationUpdate=(message:any)=>{
  if(message.message_type==='STREAM_ERROR')setTestWorldStatus('实时通信异常：'+message.payload.state.error)
  else if(message.message_type==='ENTITY_STATE_UPDATED'||message.message_type==='ENTITY_STATE_RESTORED'){
   setTestWorldStatus('已收到实体状态更新：'+message.entity_id+' · v'+message.state_version)
   setTestWorldBodies(current=>current.map(item=>item.entityId===message.entity_id?{...item,stateVersion:message.state_version}:item))
   setSelected(current=>current.entityId===message.entity_id?{...current,stateVersion:message.state_version}:current)
  }
 }
 const advanceTestTick=async()=>{
  if(!testWorldId||!selected.entityId){setTestWorldStatus('请先载入测试宇宙并选择一个数据库实体。');return}
  if(tickBusy)return
  setTickBusy(true)
  try{
   const token=sessionStorage.getItem('xuanjie_admin_token')
   if(!token)throw new Error('管理员会话已失效，请重新登录。')
   const clockResponse=await fetch('/api/v1/simulation/worlds/'+encodeURIComponent(testWorldId)+'/clock')
   if(!clockResponse.ok)throw new Error('读取世界时钟失败：HTTP '+clockResponse.status)
   const clock=await clockResponse.json()
   const tick=clock.tick+1
   const submitted=await fetch('/api/v1/simulation/events',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({
    world_id:testWorldId,entity_id:selected.entityId,event_type:'STATE_PATCH',
    payload:{patch:{simulation_tick:tick,visual_pulse:tick,last_action:'浏览器手动推进模拟周期'}},
    idempotency_key:'browser-tick-'+tick+'-'+selected.entityId,
    expected_state_version:selected.stateVersion??0,scheduled_tick:tick,priority:50,
   })})
   if(!submitted.ok)throw new Error('提交模拟事件失败：HTTP '+submitted.status+' '+(await submitted.text()))
   const result=await fetch('/api/v1/simulation/worlds/'+encodeURIComponent(testWorldId)+'/clock/advance',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:JSON.stringify({seconds_per_tick:1,expected_version:clock.version})})
   if(!result.ok)throw new Error('推进世界时钟失败：HTTP '+result.status+' '+(await result.text()))
   const outcome=await result.json()
   setSimulationTick(outcome.clock.tick)
   setTestWorldStatus('世界时钟已推进；模拟周期 '+outcome.clock.tick+' 已完成；世界时间 '+outcome.clock.world_time_seconds+' 秒；执行事件 '+outcome.simulation.event_count+' 项')
  }catch(error){setTestWorldStatus(error instanceof Error?error.message:'模拟周期执行失败')}
  finally{setTickBusy(false)}
 }
 return <main className="app-shell">
  <header className="topbar"><div className="brand"><div className="brand-mark"><Orbit size={22}/></div><div><b>星海玄界</b><small>{zhCN.app.subtitle}</small></div></div>
   <div className="top-status"><span className="live-dot"/> {zhCN.app.online} <span className="build">开发版 0.2.27</span></div><button className="icon-btn" title={zhCN.app.settings}><Settings2 size={18}/></button>
  </header>
  <section className="workspace">
   <aside className="sidebar">
    <div className="side-label">主导航</div>
    {[['overview',zhCN.navigation.overview,Globe2],['layers',zhCN.navigation.layers,Layers3],['bodies',zhCN.navigation.bodies,Atom],['simulation',zhCN.navigation.simulation,Activity],['ai',zhCN.navigation.ai,BrainCircuit],['admin','资料管理',Database]].map(([id,label,Icon]:any)=><button key={id} className={'nav-item '+(panel===id?'active':'')} onClick={()=>setPanel(id)}><Icon size={17}/>{label}</button>)}
    <div className="side-label layer-title">宇宙空间层级 <span>11</span></div>
    <div className="layer-list">{layers.map(([id,name])=><button key={id} onClick={()=>{setLayer(id);setPanel('layers')}} className={'layer-item '+(layer===id?'selected':'')}><span>{id}</span>{name}</button>)}</div>
    <div className="sidebar-foot"><Sparkles size={15}/> 双体系宇宙核心</div>
   </aside>
   <section className="main-area">
    <div className="page-heading"><div><div className="eyebrow">宇宙控制中心</div><h1>{panel==='overview'?'宇宙总览':panel==='layers'?'空间层级探索':panel==='bodies'?'天体档案':panel==='simulation'?'模拟实验室':panel==='admin'?'资料管理后台':'智能控制中心'}</h1><p>探索真实宇宙与星海玄界交汇的数字世界</p></div><button className="outline-btn"><Radio size={15}/> 系统运行正常</button></div>
    {panel==='admin'?<AdminPanel/>:<><div className="mode-switch"><span>运行模式</span>{(['hybrid','real','fantasy'] as Mode[]).map(m=><button key={m} onClick={()=>setMode(m)} className={mode===m?'chosen':''}>{m==='hybrid'?zhCN.modes.hybrid:m==='real'?zhCN.modes.real:zhCN.modes.fantasy}</button>)}</div>
    <div className="fixture-toolbar"><div className="fixture-actions"><button className="outline-btn" onClick={()=>void loadTestWorld()}><Database size={15}/> 载入测试宇宙</button><button className="outline-btn" onClick={()=>void advanceTestTick()} disabled={!testWorldId||tickBusy}>{tickBusy?'执行中…':'推进周期 '+(simulationTick+1)}</button><button className="outline-btn" onClick={()=>void createTestSnapshot()} disabled={!testWorldId||snapshotBusy}>{snapshotBusy?'处理中…':'保存完整快照'}</button><button className="outline-btn" onClick={()=>void inspectTestSnapshot()} disabled={!snapshotId}>检查快照差异</button><button className="outline-btn" onClick={()=>void restoreTestSnapshot()} disabled={!snapshotId||snapshotBusy}>恢复完整世界</button><button className="outline-btn" onClick={()=>void loadWorldTimeline()} disabled={!testWorldId}>查看事件历史</button></div><span>{testWorldStatus}</span></div>

    {timelineEvents.length>0&&<div className="fixture-toolbar" style={{marginTop:12,display:'block'}}>
     <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:12,flexWrap:'wrap'}}>
      <b>世界历史时间轴（只读）</b><span>{timelineIndex+1} / {timelineEvents.length}</span>
     </div>
     <input aria-label="历史事件定位" type="range" min={0} max={timelineEvents.length-1} value={timelineIndex} onChange={e=>{setTimelineIndex(Number(e.target.value));setReplayPreview(null)}} style={{width:'100%',marginTop:10}}/>
     <div style={{display:'flex',justifyContent:'space-between',gap:12,flexWrap:'wrap',fontSize:12}}>
      <span>{timelineEvents[timelineIndex]?.event_type} · {timelineEvents[timelineIndex]?.entity_id}</span>
      <span>事件状态：{timelineEvents[timelineIndex]?.status} · 状态版本：{timelineEvents[timelineIndex]?.resulting_state_version??'尚无'}</span>
      <button className="outline-btn" onClick={()=>void inspectTimelineVersion()}>读取此版本历史状态</button>
     </div>
     {replayPreview&&<pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere',maxHeight:180,overflow:'auto',fontSize:12,marginTop:10}}>{JSON.stringify(replayPreview.state,null,2)}</pre>}
    </div>}
    {testWorldId&&<SpatialFramePanel worldId={testWorldId} onTilesLoaded={(frames,tileSizeM)=>{setSpatialTileFrames(frames);setSpatialTileSizeM(tileSizeM)}} onFocusFrame={frameId=>setFocusedSpatialFrameId('spatial-frame:'+frameId)} onEnterFrame={frameId=>{setActiveSpatialFrameId(frameId);setFocusedSpatialFrameId(undefined)}} activeFrameId={activeSpatialFrameId} viewportBounds={cameraViewportBounds}/>} 
    <div className="scene-card"><Universe mode={mode} running={running} speed={speed} onSelect={setSelected} worldId={testWorldId} sceneBodies={testWorldBodies} spatialFrames={spatialTileFrames} spatialTileSizeM={spatialTileSizeM} focusedEntityId={focusedSpatialFrameId} activeSpatialFrameId={activeSpatialFrameId} onViewportChange={setCameraViewportBounds} onSimulationUpdate={handleSimulationUpdate} onStreamConnected={()=>setTestWorldStatus("数据库已载入："+testWorldBodies.length+" 个实体，实时状态流已连接")}/><div className="scene-toolbar"><div className="toolbar-group"><button onClick={()=>setRunning(!running)}>{running?<Pause size={15}/>:<Play size={15}/>} {running?'暂停':zhCN.simulation.continue}</button><span className="tool-divider"/><Clock3 size={15}/><span>{zhCN.simulation.time}</span><select value={speed} onChange={e=>setSpeed(Number(e.target.value))}><option value={0.25}>0.25×</option><option value={1}>1×</option><option value={5}>5×</option><option value={20}>20×</option></select></div><div className="toolbar-group"><span className="tiny-live"/> {zhCN.simulation.live}</div></div></div>
    <div className="info-grid">
     <div className="info-card layer-card"><div className="card-head"><span>当前空间层级</span><Layers3 size={16}/></div><h2>{activeLayer?.[1]}</h2><p>{activeLayer?.[2]}</p><div className="layer-progress"><span style={{width:`${(Number(layer.slice(1))/11)*100}%`}}/></div><small>{layer} / U11</small></div>
     <div className="info-card"><div className="card-head"><span>选中天体</span><Telescope size={16}/></div><h2>{selected.name}</h2><p>{selected.kind}</p><small>{selected.description}</small></div>
     <div className="info-card"><div className="card-head"><span>模拟引擎</span><Zap size={16}/></div><h2>{mode==='hybrid'?statusLabel.HYBRID:mode==='real'?statusLabel.REAL:statusLabel.XUANJIE}</h2><p>时间推进 {running?'已启用':'已暂停'}</p><small>当前为前端演示模型</small></div>
    </div>
    <div className="bottom-note"><CircleHelp size={15}/> 当前版本为可交互原型；示例天体、轨道和参数尚非经校准的真实宇宙数据。</div>
   </>}</section>
   <aside className={'detail-panel '+(panel==='admin'?'admin-detail-hidden':'')}><div className="detail-title">{zhCN.panels.inspector} <span>●</span></div><div className="object-glow"><div className="planet-preview" style={{background:`radial-gradient(circle at 32% 28%, #fff, ${selected.color} 22%, #101b36 78%)`}}/></div><h2>{selected.name}</h2><p className="muted">{selected.kind}</p><div className="detail-section"><div className="detail-label">{zhCN.panels.description}</div><p>{selected.description}</p></div><div className="detail-section"><div className="detail-label">{zhCN.panels.parameters}</div><div className="metric"><span>轨道半径（演示单位）</span><b>{selected.distance.toFixed(2)}</b></div><div className="metric"><span>对象尺度（演示单位）</span><b>{selected.size.toFixed(2)}</b></div><div className="metric"><span>引擎归属</span><b>{mode==='real'?'真实宇宙':mode==='fantasy'?'玄界':'双体系融合'}</b></div></div><button className="primary-btn" onClick={()=>setPanel('bodies')}><Search size={15}/> {zhCN.panels.openRecord}</button><div className="detail-foot"><Sparkles size={14}/> 数据状态：{zhCN.data.demo}，{zhCN.data.pending}</div></aside>
  </section>
 </main>
}
