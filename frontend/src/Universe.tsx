import { useEffect, useMemo, useRef, useState } from 'react'
import * as THREE from 'three'
import { bodies, type Body } from './data'
import { openSimulationStream, type SimulationStreamMessage } from './simulationStream'
import { transformSpatialDirection, transformSpatialPoint } from './spatialCamera'

type SpatialViewportBounds = { min_x:string; max_x:string; min_y:string; max_y:string; min_z:string; max_z:string; meters_per_scene_unit:string; key:string }

type SpatialSceneFrame = {
 frame_id:string
 level:string
 tile_key:string
 position_m:{x:string;y:string;z:string}
 orientation?:{x:number;y:number;z:number;w:number}
}

export default function Universe({mode, running, speed, onSelect, worldId, sceneBodies, spatialFrames, spatialTileSizeM, focusedEntityId, activeSpatialFrameId, onViewportChange, onSimulationUpdate, onStreamConnected}:{mode:string;running:boolean;speed:number;onSelect:(b:Body)=>void;worldId?:string;sceneBodies?:Body[];spatialFrames?:SpatialSceneFrame[];spatialTileSizeM?:string;focusedEntityId?:string;activeSpatialFrameId?:string;onViewportChange?:(bounds:SpatialViewportBounds)=>void;onSimulationUpdate?:(message:SimulationStreamMessage)=>void;onStreamConnected?:()=>void}) {
 const host=useRef<HTMLDivElement>(null)
 const cameraRef=useRef<THREE.PerspectiveCamera|null>(null)
 const cameraTargetRef=useRef(new THREE.Vector3(0,0,0))
 const cameraActiveFrameRef=useRef<string|undefined>(undefined)
 const cameraCarryRef=useRef<{position:THREE.Vector3;target:THREE.Vector3;up:THREE.Vector3;activeFrameId?:string;metersPerSceneUnit:number}|null>(null)
 const [cameraFrameStatus,setCameraFrameStatus]=useState({frameId:activeSpatialFrameId??'',status:'ready'})
 const cameraTransitionRef=useRef<{from:THREE.Vector3;to:THREE.Vector3;targetFrom:THREE.Vector3;targetTo:THREE.Vector3;started:number;duration:number}|null>(null)
 const [sceneStats,setSceneStats]=useState({fps:0,visible:0,total:0,drawCalls:0})
 const [graphicsStatus,setGraphicsStatus]=useState<'ready'|'lost'>('ready')
 const objectsRef=useRef<{mesh:THREE.Mesh;meshes:THREE.Mesh[];lod:THREE.LOD;pivot:THREE.Group;b:Body}[]>([])
 const baseBodies=sceneBodies?.length?sceneBodies:bodies
 const spatialMetersPerSceneUnit=useMemo(()=>{
  const coordinates=(spatialFrames??[]).map(frame=>({x:Number(frame.position_m.x),y:Number(frame.position_m.y),z:Number(frame.position_m.z)}))
  const finite=coordinates.filter(position=>Number.isFinite(position.x)&&Number.isFinite(position.y)&&Number.isFinite(position.z))
  const requested=Number(spatialTileSizeM)
  return Math.max(Number.isFinite(requested)?requested:0,...finite.flatMap(position=>[Math.abs(position.x),Math.abs(position.y),Math.abs(position.z)]),1)/10
 },[spatialFrames,spatialTileSizeM])
 const spatialBodies=useMemo(()=>{
  if(!spatialFrames?.length)return [] as Body[]
  const coordinates=spatialFrames.map(frame=>({
   x:Number(frame.position_m.x),y:Number(frame.position_m.y),z:Number(frame.position_m.z),
  }))
  const scale=1/spatialMetersPerSceneUnit
  const colors:Record<string,string>={supercluster:'#ffca75',cluster:'#ffad67',group:'#f18b7a',galaxy:'#73c9ff',stellar_cluster:'#b99aff',star_system:'#ffe48a',planetary_body:'#74e5b1',city:'#ff85c8'}
  return spatialFrames.flatMap((frame,index)=>{
   const position=coordinates[index]
   if(!Number.isFinite(position.x)||!Number.isFinite(position.y)||!Number.isFinite(position.z))return []
   return [{
    entityId:'spatial-frame:'+frame.frame_id,parentId:null,entityType:'SPATIAL_FRAME',
    name:frame.frame_id,kind:'空间参考系 · '+frame.level,
    distance:0,size:.14,color:colors[frame.level]??'#9cc8ff',orbit:0,phase:0,
    position:{x:position.x*scale,y:position.y*scale,z:position.z*scale},
    orientation:frame.orientation,
    description:'父参考系局部坐标（米）：x='+frame.position_m.x+'，y='+frame.position_m.y+'，z='+frame.position_m.z+'。瓦片：'+frame.tile_key+'。当前场景按本次加载区域自动适配显示比例，不能与其他区域直接比较绝对尺度。',
   }]
  })
 },[spatialFrames,spatialMetersPerSceneUnit])
 const visibleBodies=useMemo(()=>[...baseBodies,...spatialBodies],[baseBodies,spatialBodies])
 const state=useRef({running,speed,mode,onSelect,onViewportChange,onSimulationUpdate,onStreamConnected})
 state.current={running,speed,mode,onSelect,onViewportChange,onSimulationUpdate,onStreamConnected}
 useEffect(()=>{
  if(!host.current) return
  const el=host.current
  const scene=new THREE.Scene()
  scene.background=new THREE.Color('#050914')
  scene.fog=new THREE.FogExp2('#050914',.012)
  const camera=new THREE.PerspectiveCamera(55,el.clientWidth/el.clientHeight,.1,1000)
  cameraRef.current=camera
  const carriedCamera=cameraCarryRef.current
  const cameraReferenceChanged=!!(carriedCamera && carriedCamera.activeFrameId && activeSpatialFrameId && carriedCamera.activeFrameId!==activeSpatialFrameId)
  const cameraScaleChanged=!!(carriedCamera && carriedCamera.metersPerSceneUnit!==spatialMetersPerSceneUnit)
  const cameraNeedsTransform=!!(carriedCamera && (cameraReferenceChanged || cameraScaleChanged))
  let cameraTransformCompleted=!cameraNeedsTransform
  if(carriedCamera){
   camera.position.copy(carriedCamera.position)
   cameraTargetRef.current.copy(carriedCamera.target)
   camera.up.copy(carriedCamera.up)
   if(cameraNeedsTransform)setCameraFrameStatus({frameId:activeSpatialFrameId??'',status:'pending'})
   else setCameraFrameStatus({frameId:activeSpatialFrameId??'',status:'ready'})
   cameraCarryRef.current=null
  }else{
   camera.position.set(0,8,17)
   cameraTargetRef.current.set(0,0,0)
  }
  if(!cameraNeedsTransform)cameraActiveFrameRef.current=activeSpatialFrameId
  camera.lookAt(cameraTargetRef.current)
  const renderer=new THREE.WebGLRenderer({antialias:true,alpha:false})
  renderer.setPixelRatio(Math.min(window.devicePixelRatio,1.5))
  renderer.domElement.style.touchAction='none'
  renderer.setSize(el.clientWidth,el.clientHeight)
  renderer.outputColorSpace=THREE.SRGBColorSpace
  if(cameraNeedsTransform)renderer.domElement.style.visibility='hidden'
  el.appendChild(renderer.domElement)
  let webglContextLost=false
  const handleContextLost=(event:Event)=>{
   event.preventDefault()
   webglContextLost=true
   setGraphicsStatus('lost')
  }
  const handleContextRestored=()=>{
   webglContextLost=false
   renderer.resetState()
   renderer.setSize(el.clientWidth,el.clientHeight)
   camera.updateProjectionMatrix()
   updateLodDistances()
   setGraphicsStatus('ready')
   scheduleViewport()
  }
  renderer.domElement.addEventListener('webglcontextlost',handleContextLost,false)
  renderer.domElement.addEventListener('webglcontextrestored',handleContextRestored,false)
  const group=new THREE.Group(); scene.add(group)
  const cameraTransformAbort=new AbortController()
  scene.add(new THREE.AmbientLight(0x7895bd,1.4))
  const sun=new THREE.PointLight(0xffffff,90,80); scene.add(sun)
  const starGeo=new THREE.BufferGeometry()
  const positions=new Float32Array(2400*3)
  for(let i=0;i<2400;i++){positions[i*3]=(Math.random()-.5)*100;positions[i*3+1]=(Math.random()-.5)*70;positions[i*3+2]=(Math.random()-.5)*100}
  starGeo.setAttribute('position',new THREE.BufferAttribute(positions,3))
  const stars=new THREE.Points(starGeo,new THREE.PointsMaterial({color:0x9bcfff,size:.055,transparent:true,opacity:.8}))
  scene.add(stars)
  const sunMesh=new THREE.Mesh(new THREE.SphereGeometry(.8,32,32),new THREE.MeshBasicMaterial({color:0xffd58a}))
  group.add(sunMesh)
  const sceneGroups=new Map<string,THREE.Group>()
  const sharedGeometries=new Map<number,THREE.SphereGeometry>()
  const objects=visibleBodies.map((b)=>{
   const pivot=new THREE.Group()
   if(b.orientation)pivot.quaternion.set(b.orientation.x,b.orientation.y,b.orientation.z,b.orientation.w).normalize()
   const parentGroup=b.parentId?sceneGroups.get(b.parentId):undefined
   ;(parentGroup??group).add(pivot)
   const radius=Math.max(.035,b.size)
   const lod=new THREE.LOD()
   lod.hysteresis=.12
   const meshes=[32,16,8].map((segments,index)=>{
    const material=new THREE.MeshStandardMaterial({color:b.color,roughness:.8,emissive:b.color,emissiveIntensity:.12})
    let geometry=sharedGeometries.get(segments)
    if(!geometry){geometry=new THREE.SphereGeometry(1,segments,Math.max(6,Math.floor(segments*.75)));sharedGeometries.set(segments,geometry)}
    const detail=new THREE.Mesh(geometry,material)
    detail.scale.setScalar(radius)
    if(b.distance>0)detail.position.x=b.distance
    else if(b.position)detail.position.set(b.position.x,b.position.y,b.position.z)
    detail.userData.body=b
    const detailDistance=Math.max(.5,radius/.14)
    lod.addLevel(detail,index===0?0:index===1?12*detailDistance:28*detailDistance)
    return detail
   })
   const mesh=meshes[0]
   pivot.add(lod)
   if(b.distance>0){
    const ring=new THREE.Mesh(new THREE.RingGeometry(Math.max(.01,b.distance-.008),b.distance+.008,100),new THREE.MeshBasicMaterial({color:0x55708f,side:THREE.DoubleSide,transparent:true,opacity:.38}))
    ring.rotation.x=-Math.PI/2;(parentGroup??group).add(ring)
   }
   mesh.userData.body=b
   if(b.entityId)sceneGroups.set(b.entityId,pivot)
   return {pivot,mesh,meshes,lod,b}
  })
  objectsRef.current=objects
  const updateLodDistances=()=>{
   const viewportHeight=Math.max(1,renderer.domElement.clientHeight)
   const focalPixels=viewportHeight/(2*Math.tan(THREE.MathUtils.degToRad(camera.fov/2)))
   objects.forEach(object=>{
    const radius=Math.max(.035,object.b.size)
    if(object.lod.levels.length>=3){
     object.lod.levels[1].distance=Math.max(.5,radius*focalPixels/32)
     object.lod.levels[2].distance=Math.max(1,radius*focalPixels/8)
    }
   })
  }
  updateLodDistances()
  const raycaster=new THREE.Raycaster(), pointer=new THREE.Vector2()
  const click=(e:MouseEvent)=>{const r=renderer.domElement.getBoundingClientRect();pointer.x=((e.clientX-r.left)/r.width)*2-1;pointer.y=-((e.clientY-r.top)/r.height)*2+1;raycaster.setFromCamera(pointer,camera);const hit=raycaster.intersectObjects(objects.map(o=>o.pivot),true)[0];if(hit)state.current.onSelect(hit.object.userData.body as Body)}
  renderer.domElement.addEventListener('click',click)
  let frame=0, time=0, raf=0, dragging=false, lastX=0,lastY=0
  const down=(e:PointerEvent)=>{dragging=true;lastX=e.clientX;lastY=e.clientY;renderer.domElement.setPointerCapture(e.pointerId)}
  const move=(e:PointerEvent)=>{if(!dragging)return;group.rotation.y+=(e.clientX-lastX)*.005;group.rotation.x+=(e.clientY-lastY)*.005;lastX=e.clientX;lastY=e.clientY}
  let viewportTimer:number|undefined
  const reportViewport=()=>{
   camera.updateMatrixWorld();group.updateMatrixWorld(true)
   const corners:THREE.Vector3[]=[]
   for(const depth of [-1,1])for(const y of [-1,1])for(const x of [-1,1]){
    corners.push(group.worldToLocal(new THREE.Vector3(x,y,depth).unproject(camera)))
   }
   const factor=spatialMetersPerSceneUnit
   const axes=['x','y','z'] as const
   const minima={x:Infinity,y:Infinity,z:Infinity}
   const maxima={x:-Infinity,y:-Infinity,z:-Infinity}
   for(const point of corners)for(const axis of axes){
    minima[axis]=Math.min(minima[axis],point[axis])
    maxima[axis]=Math.max(maxima[axis],point[axis])
   }
   const round=(value:number)=>Math.round(value*100)/100
   const bounds={
    min_x:String(Math.floor(minima.x*factor)),max_x:String(Math.ceil(maxima.x*factor)),
    min_y:String(Math.floor(minima.y*factor)),max_y:String(Math.ceil(maxima.y*factor)),
    min_z:String(Math.floor(minima.z*factor)),max_z:String(Math.ceil(maxima.z*factor)),
    meters_per_scene_unit:String(factor),
    key:axes.flatMap(axis=>[round(minima[axis]*factor),round(maxima[axis]*factor)]).join(':'),
   }
   state.current.onViewportChange?.(bounds)
  }
  const scheduleViewport=()=>{if(viewportTimer!==undefined)window.clearTimeout(viewportTimer);viewportTimer=window.setTimeout(reportViewport,350)}
  if(cameraNeedsTransform && carriedCamera){
   void (async()=>{
    try{
     const relativeTransform=cameraReferenceChanged
      ? await fetch('/api/v1/spatial/worlds/'+encodeURIComponent(worldId??'')+'/frames/'+encodeURIComponent(activeSpatialFrameId??'')+'/relative-position?origin_frame_id='+encodeURIComponent(carriedCamera.activeFrameId??''),{signal:cameraTransformAbort.signal}).then(async response=>{if(!response.ok)throw new Error('跨参考系相机变换失败：HTTP '+response.status);return response.json()})
      : {position_m:{x:'0',y:'0',z:'0'},orientation:{x:0,y:0,z:0,w:1}}
     const position=transformSpatialPoint(carriedCamera.position,carriedCamera.metersPerSceneUnit,spatialMetersPerSceneUnit,relativeTransform)
     const target=transformSpatialPoint(carriedCamera.target,carriedCamera.metersPerSceneUnit,spatialMetersPerSceneUnit,relativeTransform)
     const up=transformSpatialDirection(carriedCamera.up,relativeTransform)
     camera.position.set(position.x,position.y,position.z)
     cameraTargetRef.current.set(target.x,target.y,target.z)
     camera.up.set(up.x,up.y,up.z)
     camera.lookAt(cameraTargetRef.current)
     const distance=Math.max(1,camera.position.distanceTo(cameraTargetRef.current))
     camera.far=Math.max(1000,distance*4+100)
     camera.near=Math.max(.0001,camera.far/1e8)
     camera.updateProjectionMatrix()
     cameraTransformCompleted=true
     cameraActiveFrameRef.current=activeSpatialFrameId
     setCameraFrameStatus({frameId:activeSpatialFrameId??'',status:'transformed'})
     renderer.domElement.style.visibility='visible'
     scheduleViewport()
    }catch(error){
     if(error instanceof Error && error.name==='AbortError')return
     camera.position.set(0,8,17)
     cameraTargetRef.current.set(0,0,0)
     camera.up.set(0,1,0)
     camera.lookAt(cameraTargetRef.current)
     cameraTransformCompleted=true
     cameraActiveFrameRef.current=activeSpatialFrameId
     setCameraFrameStatus({frameId:activeSpatialFrameId??'',status:'fallback'})
     renderer.domElement.style.visibility='visible'
     scheduleViewport()
    }
   })()
  }else{
   setCameraFrameStatus({frameId:activeSpatialFrameId??'',status:'ready'})
  }
  const up=(e:PointerEvent)=>{dragging=false;if(renderer.domElement.hasPointerCapture(e.pointerId))renderer.domElement.releasePointerCapture(e.pointerId);scheduleViewport()}
  renderer.domElement.addEventListener('pointerdown',down);window.addEventListener('pointermove',move);window.addEventListener('pointerup',up)
  const wheel=(e:WheelEvent)=>{camera.position.z=THREE.MathUtils.clamp(camera.position.z+e.deltaY*.012,5,45);scheduleViewport()}
  el.addEventListener('wheel',wheel,{passive:true})
  const frustum=new THREE.Frustum()
  const projectionView=new THREE.Matrix4()
  let statsStarted=performance.now(),statsFrames=0
  const animate=()=>{raf=requestAnimationFrame(animate);if(webglContextLost)return;statsFrames++;if(state.current.running)time+=.002*state.current.speed
   const transition=cameraTransitionRef.current
   if(transition){
    const progress=THREE.MathUtils.clamp((performance.now()-transition.started)/transition.duration,0,1)
    const eased=progress*progress*(3-2*progress)
    camera.position.lerpVectors(transition.from,transition.to,eased)
    cameraTargetRef.current.lerpVectors(transition.targetFrom,transition.targetTo,eased)
    camera.lookAt(cameraTargetRef.current)
    if(progress>=1)cameraTransitionRef.current=null
   }
   objects.forEach(o=>{if(o.b.orbit>0)o.pivot.rotation.y=time*o.b.orbit+o.b.phase})
   camera.updateMatrixWorld()
   group.updateMatrixWorld(true)
   projectionView.multiplyMatrices(camera.projectionMatrix,camera.matrixWorldInverse)
   frustum.setFromProjectionMatrix(projectionView)
   let visibleCount=0
   objects.forEach(o=>{
    o.lod.update(camera)
    // 只隐藏当前天体LOD，不隐藏父级pivot，避免误隐藏仍在视野内的子天体。
    o.lod.visible=frustum.intersectsObject(o.mesh)
    if(o.lod.visible)visibleCount++
   })
   const statsNow=performance.now()
   if(statsNow-statsStarted>=500){setSceneStats({fps:Math.round(statsFrames*1000/(statsNow-statsStarted)),visible:visibleCount,total:objects.length,drawCalls:renderer.info.render.calls});statsFrames=0;statsStarted=statsNow}
   stars.rotation.y+=.00008
   renderer.render(scene,camera);frame++
  };animate()
  const resize=()=>{if(!el.isConnected)return;camera.aspect=el.clientWidth/el.clientHeight;camera.updateProjectionMatrix();renderer.setSize(el.clientWidth,el.clientHeight);updateLodDistances()}
  const observer=new ResizeObserver(resize);observer.observe(el)
  return ()=>{objectsRef.current=[];if(cameraRef.current)cameraCarryRef.current={position:group.worldToLocal(cameraRef.current.position.clone()),target:group.worldToLocal(cameraTargetRef.current.clone()),up:group.worldToLocal(cameraRef.current.position.clone().add(cameraRef.current.up)).sub(group.worldToLocal(cameraRef.current.position.clone())).normalize(),activeFrameId:cameraTransformCompleted?cameraActiveFrameRef.current:carriedCamera?.activeFrameId,metersPerSceneUnit:cameraTransformCompleted?spatialMetersPerSceneUnit:(carriedCamera?.metersPerSceneUnit??spatialMetersPerSceneUnit)};cameraRef.current=null;cameraTransformAbort.abort();if(viewportTimer!==undefined)window.clearTimeout(viewportTimer);cancelAnimationFrame(raf);observer.disconnect();renderer.domElement.removeEventListener('webglcontextlost',handleContextLost);renderer.domElement.removeEventListener('webglcontextrestored',handleContextRestored);renderer.domElement.removeEventListener('click',click);renderer.domElement.removeEventListener('pointerdown',down);el.removeEventListener('wheel',wheel);window.removeEventListener('pointermove',move);window.removeEventListener('pointerup',up);renderer.renderLists.dispose();renderer.dispose();el.removeChild(renderer.domElement);const geometries=new Set<THREE.BufferGeometry>();const materials=new Set<THREE.Material>();scene.traverse(o=>{if(o instanceof THREE.Mesh||o instanceof THREE.Points){if(!geometries.has(o.geometry)){geometries.add(o.geometry);o.geometry.dispose()}const m=o.material;for(const material of (Array.isArray(m)?m:[m]))if(!materials.has(material)){materials.add(material);material.dispose()}}})}
 },[visibleBodies,spatialTileSizeM,spatialMetersPerSceneUnit,activeSpatialFrameId])
 useEffect(()=>{
  if(!focusedEntityId||!cameraRef.current)return
  const target=objectsRef.current.find(object=>object.b.entityId===focusedEntityId)
  if(!target)return
  const point=new THREE.Vector3()
  target.pivot.getWorldPosition(point)
  const camera=cameraRef.current
  const distance=Math.max(5,target.b.size*8+4)
  cameraTransitionRef.current={
   from:camera.position.clone(),
   to:point.clone().add(new THREE.Vector3(distance*.45,distance*.28,distance)),
   targetFrom:cameraTargetRef.current.clone(),targetTo:point.clone(),
   started:performance.now(),duration:700,
  }
  camera.updateProjectionMatrix()
 },[focusedEntityId,visibleBodies])
 useEffect(()=>{
  if(!worldId)return
  let active=true, disconnect:(()=>void)|undefined
  void openSimulationStream(worldId,message=>{
   const target=objectsRef.current.find(object=>object.b.entityId===message.entity_id)
   if(target){
    const nextState=message.payload.state as Record<string,any>
    target.mesh.userData.simulationState=nextState
    target.mesh.userData.stateVersion=message.state_version
    const position=nextState.position
    if(position&&typeof position.x==='number'&&typeof position.y==='number'&&typeof position.z==='number'&&target.b.distance===0){
     target.lod.position.set(position.x,position.y,position.z)
    }
    if(typeof nextState.color==='string'&&/^#[0-9a-fA-F]{6}$/.test(nextState.color)){
     const material=target.mesh.material as THREE.MeshStandardMaterial
     material.color.set(nextState.color);material.emissive.set(nextState.color)
    }
   }
   state.current.onSimulationUpdate?.(message)
  }).then(close=>{
   if(active){disconnect=close;state.current.onStreamConnected?.()}
   else close()
  }).catch(error=>state.current.onSimulationUpdate?.({
   message_version:1,message_id:'connection-error',message_type:'STREAM_ERROR',
   world_id:worldId,simulation_tick:null,entity_id:'',event_id:null,state_version:0,
   payload:{world_id:worldId,entity_id:'',state:{error:error instanceof Error?error.message:'连接失败'},state_version:0,exists:false}
  }))
  return ()=>{active=false;disconnect?.()}
 },[worldId])
 return <div className="universe" ref={host} data-webgl-status={graphicsStatus} data-camera-reference-frame={cameraFrameStatus.frameId} data-camera-transform-status={cameraFrameStatus.status}>{graphicsStatus==='lost'&&<div role="status" aria-live="polite" style={{position:'absolute',left:'50%',top:'50%',transform:'translate(-50%,-50%)',zIndex:8,padding:'12px 18px',borderRadius:10,background:'rgba(5,9,20,.92)',border:'1px solid #55708f',color:'#dcecff'}}>图形上下文暂时丢失，正在等待浏览器恢复…</div>}<div className="scene-hint">按住拖动可旋转 · 滚动滚轮可缩放 · 点击天体或空间参考系查看信息{spatialFrames?.length?' · 当前已载入 '+spatialFrames.length+' 个空间节点':''}{activeSpatialFrameId?' · 当前观察参考系 '+activeSpatialFrameId:''}{focusedEntityId?' · 已定位 '+focusedEntityId.replace('spatial-frame:',''):''}</div><div className="scene-mode">{mode==='real'?'真实宇宙模式':mode==='fantasy'?'玄界模式':'双体系融合模式'}</div><div className="scene-stats" aria-label="三维场景性能监测" style={{position:'absolute',right:12,bottom:12,zIndex:4,padding:'6px 10px',borderRadius:8,background:'rgba(5,9,20,.78)',color:'#b9d8f5',fontSize:11,pointerEvents:'none'}}>FPS {sceneStats.fps} · 可见 {sceneStats.visible}/{sceneStats.total} · Draw {sceneStats.drawCalls}</div></div>
}
