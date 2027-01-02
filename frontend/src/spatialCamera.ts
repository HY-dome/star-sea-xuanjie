import * as THREE from 'three'

export type SpatialPoint = { x: number; y: number; z: number }
export type RelativeFrameTransform = {
  position_m: { x: string; y: string; z: string }
  orientation: { x: string | number; y: string | number; z: string | number; w: string | number }
}

/**
 * 将旧观察参考系中的场景点变换到新参考系。
 * 坐标差和姿态变换来自后端Decimal相对变换API；这里只处理相机附近的局部向量。
 */
export function transformSpatialPoint(
  point: SpatialPoint,
  oldMetersPerSceneUnit: number,
  newMetersPerSceneUnit: number,
  transform: RelativeFrameTransform,
): SpatialPoint {
  if (!Number.isFinite(oldMetersPerSceneUnit) || oldMetersPerSceneUnit <= 0 ||
      !Number.isFinite(newMetersPerSceneUnit) || newMetersPerSceneUnit <= 0) {
    throw new Error('参考系场景比例必须是正的有限数值')
  }
  if (![point.x, point.y, point.z].every(Number.isFinite)) {
    throw new Error('相机局部坐标必须是有限数值')
  }
  const translation = new THREE.Vector3(
    Number(transform.position_m.x),
    Number(transform.position_m.y),
    Number(transform.position_m.z),
  )
  const orientation = new THREE.Quaternion(
    Number(transform.orientation.x),
    Number(transform.orientation.y),
    Number(transform.orientation.z),
    Number(transform.orientation.w),
  )
  if (![translation.x, translation.y, translation.z, orientation.x, orientation.y,
    orientation.z, orientation.w].every(Number.isFinite) || orientation.lengthSq() < 1e-12) {
    throw new Error('相对参考系变换包含无效数值')
  }
  const oldPointMeters = new THREE.Vector3(point.x, point.y, point.z)
    .multiplyScalar(oldMetersPerSceneUnit)
  const newPointMeters = oldPointMeters.sub(translation)
    .applyQuaternion(orientation.normalize().invert())
  newPointMeters.divideScalar(newMetersPerSceneUnit)
  return { x: newPointMeters.x, y: newPointMeters.y, z: newPointMeters.z }
}

export function transformSpatialDirection(
  direction: SpatialPoint,
  transform: RelativeFrameTransform,
): SpatialPoint {
  if (![direction.x, direction.y, direction.z].every(Number.isFinite)) {
    throw new Error('相机朝向向量必须是有限数值')
  }
  const orientation = new THREE.Quaternion(
    Number(transform.orientation.x),
    Number(transform.orientation.y),
    Number(transform.orientation.z),
    Number(transform.orientation.w),
  )
  if (![orientation.x, orientation.y, orientation.z, orientation.w].every(Number.isFinite) ||
      orientation.lengthSq() < 1e-12) {
    throw new Error('相对参考系姿态包含无效数值')
  }
  const mapped = new THREE.Vector3(direction.x, direction.y, direction.z)
    .applyQuaternion(orientation.normalize().invert())
    .normalize()
  return { x: mapped.x, y: mapped.y, z: mapped.z }
}
