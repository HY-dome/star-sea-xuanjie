import { useMemo, useState } from 'react'
import { Activity, Atom, BrainCircuit, Database, CircleHelp, Clock3, Globe2, Layers3, Orbit, Pause, Play, Radio, Search, Settings2, Sparkles, Telescope, Zap } from 'lucide-react'
import Universe from './Universe'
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
 const activeLayer=useMemo(()=>layers.find(x=>x[0]===layer),[layer])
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
    <div className="scene-card"><Universe mode={mode} running={running} speed={speed} onSelect={setSelected}/><div className="scene-toolbar"><div className="toolbar-group"><button onClick={()=>setRunning(!running)}>{running?<Pause size={15}/>:<Play size={15}/>} {running?'暂停':zhCN.simulation.continue}</button><span className="tool-divider"/><Clock3 size={15}/><span>{zhCN.simulation.time}</span><select value={speed} onChange={e=>setSpeed(Number(e.target.value))}><option value={0.25}>0.25×</option><option value={1}>1×</option><option value={5}>5×</option><option value={20}>20×</option></select></div><div className="toolbar-group"><span className="tiny-live"/> {zhCN.simulation.live}</div></div></div>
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
