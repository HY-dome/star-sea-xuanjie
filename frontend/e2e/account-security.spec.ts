import { test, expect } from '@playwright/test'
import { randomBytes } from 'node:crypto'
import { transformSpatialDirection, transformSpatialPoint } from '../src/spatialCamera'

test('独立账户登录、会话撤销、成员密码重置与自助改密', async ({ page, request }) => {
  test.setTimeout(90000)
  const cameraPoint = transformSpatialPoint(
    { x: 3, y: 0, z: 0 }, 1000, 100,
    { position_m: { x: '1000', y: '0', z: '0' }, orientation: { x: 0, y: 0, z: 0, w: 1 } },
  )
  expect(cameraPoint.x).toBeCloseTo(20, 10)
  expect(cameraPoint.y).toBeCloseTo(0, 10)
  expect(cameraPoint.z).toBeCloseTo(0, 10)
  const rotatedCameraPoint = transformSpatialPoint(
    { x: 0, y: 1, z: 0 }, 1, 1,
    { position_m: { x: '0', y: '0', z: '0' }, orientation: { x: 0, y: 0, z: 0.7071067811865476, w: 0.7071067811865476 } },
  )
  expect(rotatedCameraPoint.x).toBeCloseTo(1, 10)
  expect(rotatedCameraPoint.y).toBeCloseTo(0, 10)
  const rotatedCameraUp = transformSpatialDirection(
    { x: 0, y: 1, z: 0 },
    { position_m: { x: '0', y: '0', z: '0' }, orientation: { x: 0, y: 0, z: 0.7071067811865476, w: 0.7071067811865476 } },
  )
  expect(rotatedCameraUp.x).toBeCloseTo(1, 10)
  expect(rotatedCameraUp.y).toBeCloseTo(0, 10)
  const adminPassword = 'Admin-' + randomBytes(24).toString('hex')
  const editorPassword = 'Editor-' + randomBytes(24).toString('hex')
  const resetPassword = 'Reset-' + randomBytes(24).toString('hex')
  const nextAdminPassword = 'Changed-' + randomBytes(24).toString('hex')
  const username = 'e2e.admin'

  const bootstrap = await request.post('/api/auth/bootstrap', {
    data: { username, password: adminPassword },
    headers: { Authorization: 'Bearer ' + process.env.XUANJIE_ADMIN_TOKEN },
  })
  expect(bootstrap.status()).toBe(200)

  await page.goto('/')
  await page.getByRole('button', { name: '资料管理' }).click()
  await page.getByLabel('账户名').fill(username)
  await page.getByLabel('账户密码').fill(adminPassword)
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByText(/当前账户：e2e\.admin/).first().first()).toBeVisible()

  // 在真实 Chromium 浏览器中验证数据库测试宇宙、短时票据、WebSocket和模拟周期。
  const adminTokenForStream = await page.evaluate(() => sessionStorage.getItem('xuanjie_admin_token'))
  expect(adminTokenForStream).toBeTruthy()
  const streamWorld = 'XH-TEST-UNIVERSE-E2E-WS'
  const fixtureCreate = await request.post('/api/v1/world/test-fixtures/' + streamWorld, {
    headers: { Authorization: 'Bearer ' + adminTokenForStream },
  })
  expect(fixtureCreate.status()).toBe(200)
  expect((await fixtureCreate.json()).entity_count).toBe(18)
  const fixtureResponse = await request.get('/api/v1/world/test-fixtures/' + streamWorld)
  expect(fixtureResponse.status()).toBe(200)
  const fixture = await fixtureResponse.json()
  const planet = fixture.entities.find((entity: any) => entity.kind === 'PLANET')
  expect(planet).toBeTruthy()
  const streamEntity = planet.entityId

  const streamTicketResponse = await request.post('/api/auth/ws-ticket', {
    headers: { Authorization: 'Bearer ' + adminTokenForStream },
  })
  expect(streamTicketResponse.status()).toBe(200)
  const streamTicket = (await streamTicketResponse.json()).ticket
  await page.evaluate(async ({ worldId, ticket }) => {
    await new Promise<void>((resolve, reject) => {
      const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
      const socket = new WebSocket(protocol + '//' + location.host +
        '/api/v1/simulation/stream?world_id=' + encodeURIComponent(worldId) +
        '&ticket=' + encodeURIComponent(ticket))
      ;(window as any).__simulationSocket = socket
      ;(window as any).__simulationMessages = []
      socket.onmessage = event => (window as any).__simulationMessages.push(JSON.parse(String(event.data)))
      socket.onopen = () => resolve()
      socket.onerror = () => reject(new Error('WebSocket 连接失败'))
    })
  }, { worldId: streamWorld, ticket: streamTicket })
  const streamEvent = await request.post('/api/v1/simulation/events', {
    headers: { Authorization: 'Bearer ' + adminTokenForStream },
    data: {
      world_id: streamWorld,
      entity_id: streamEntity,
      event_type: 'STATE_PATCH',
      payload: { patch: { population: 77, simulation_tick: 1 } },
      idempotency_key: 'e2e-websocket-state-event',
      expected_state_version: planet.stateVersion,
      scheduled_tick: 1,
    },
  })
  expect(streamEvent.status()).toBe(200)
  const streamTick = await request.post('/api/v1/simulation/worlds/' + streamWorld + '/ticks/1/execute', {
    headers: { Authorization: 'Bearer ' + adminTokenForStream },
  })
  expect(streamTick.status()).toBe(200)
  expect((await streamTick.json()).event_count).toBe(1)
  await expect.poll(async () => page.evaluate(() => (window as any).__simulationMessages.length)).toBe(1)
  const streamMessage = await page.evaluate(() => (window as any).__simulationMessages[0])
  expect(streamMessage.message_type).toBe('ENTITY_STATE_UPDATED')
  expect(streamMessage.entity_id).toBe(streamEntity)
  expect(streamMessage.state_version).toBe(2)
  const updatedFixture = await (await request.get('/api/v1/world/test-fixtures/' + streamWorld)).json()
  expect(updatedFixture.entities.find((entity: any) => entity.entityId === streamEntity).state.simulation_tick).toBe(1)
  await page.evaluate(() => (window as any).__simulationSocket.close())

  // 验证实际页面能加载数据库实体，并通过页面按钮推进下一周期。
  await page.getByRole('button', { name: '宇宙总览' }).click()
  await page.getByRole('button', { name: '载入测试宇宙' }).click()
  await expect(page.getByText(/实时状态流已连接/)).toBeVisible()

  // 专项验收浏览器空间参考系面板：真实保存父子节点并读取叶节点的高精度绝对坐标。
  const spatialRoot = 'XH-TEST-FRAME-E2E-ROOT'
  const spatialChild = 'XH-TEST-FRAME-E2E-GALAXY'
  await expect(page.getByText(/多尺度空间参考系目录/)).toBeVisible()
  await page.getByLabel('参考系ID').fill(spatialRoot)
  await page.getByLabel('空间层级').selectOption('universe')
  await page.getByLabel('物理单位').selectOption('pc')
  await page.getByLabel('x坐标').fill('100000000000000000000')
  await page.getByRole('button', { name: '保存参考系' }).click()
  await expect(page.getByText(new RegExp('参考系已保存：' + spatialRoot))).toBeVisible()
  await page.getByLabel('参考系ID').fill(spatialChild)
  await page.getByLabel('父参考系').selectOption(spatialRoot)
  await page.getByLabel('空间层级').selectOption('galaxy')
  await page.getByLabel('物理单位').selectOption('ly')
  await page.getByLabel('x坐标').fill('2')
  await page.getByLabel('姿态四元数 z').fill('0.7071067811865476')
  await page.getByLabel('姿态四元数 w').fill('0.7071067811865476')
  await page.getByRole('button', { name: '保存参考系' }).click()
  await expect(page.getByText(new RegExp('参考系已保存：' + spatialChild))).toBeVisible()
  await page.getByRole('button', { name: '读取子树 ' + spatialRoot }).click()
  const subtreePanel = page.getByLabel('空间子树视图')
  await expect(subtreePanel.getByText(new RegExp(spatialChild))).toBeVisible()
  await page.getByLabel('瓦片边界 max_x').fill('40000000000000000')
  await page.getByLabel('瓦片尺寸').fill('10000000000000000')
  await page.getByRole('button', { name: '加载空间瓦片' }).click()
  const tilePanel = page.getByLabel('空间瓦片结果')
  await expect(tilePanel.getByText(new RegExp(spatialChild))).toBeVisible()
  await expect(tilePanel.getByText(/tile-root|XH-TEST-FRAME-E2E-ROOT/)).toBeVisible()
  await expect(page.getByText(/当前已载入 1 个空间节点/)).toBeVisible()
  await tilePanel.getByRole('button', { name: '定位坐标' }).first().click()
  await expect(page.getByText(new RegExp('已定位 ' + spatialChild))).toBeVisible()
  await expect(page.getByLabel('三维场景性能监测')).toBeVisible()
  const viewportLoadCounter = page.getByLabel('相机视野加载计数')
  const viewportLoadsBefore = Number((await viewportLoadCounter.textContent())?.match(/\d+/)?.[0] ?? 0)
  await page.getByRole('button', { name: '开启相机视野自动加载' }).click()
  const viewportTileRequest = page.waitForRequest(request => {
    const url = new URL(request.url())
    return url.pathname.endsWith('/tiles') &&
      url.searchParams.has('min_z') && url.searchParams.has('max_z') &&
      url.searchParams.get('min_z') !== '-1000000' &&
      url.searchParams.get('max_z') !== '1000000'
  })
  const universeCanvas = page.locator('.universe canvas')
  const canvasBounds = await universeCanvas.boundingBox()
  if (!canvasBounds) throw new Error('三维画布未生成布局边界')
  await page.mouse.move(canvasBounds.x + canvasBounds.width / 2, canvasBounds.y + canvasBounds.height / 2)
  await page.mouse.down()
  await page.mouse.move(canvasBounds.x + canvasBounds.width / 2 + 36, canvasBounds.y + canvasBounds.height / 2 + 18, { steps: 3 })
  await page.mouse.up()
  const viewportRequest = new URL((await viewportTileRequest).url())
  expect(Number(viewportRequest.searchParams.get('min_z'))).toBeLessThan(Number(viewportRequest.searchParams.get('max_z')))
  await expect.poll(async () => Number((await viewportLoadCounter.textContent())?.match(/\d+/)?.[0] ?? 0)).toBeGreaterThan(viewportLoadsBefore)
  await expect(page.getByText(/空间瓦片已加载：本批命中/)).toBeVisible()
  const contextLossSupported = await universeCanvas.evaluate(canvas => {
    const gl = canvas.getContext('webgl2') ?? canvas.getContext('webgl')
    const extension = gl?.getExtension('WEBGL_lose_context')
    if (!extension) return false
    ;(canvas as HTMLCanvasElement & { __webglLossExtension?: { restoreContext: () => void } }).__webglLossExtension = extension
    extension.loseContext()
    return true
  })
  expect(contextLossSupported).toBeTruthy()
  await expect(page.locator('.universe')).toHaveAttribute('data-webgl-status', 'lost')
  await universeCanvas.evaluate(canvas => {
    const extension = (canvas as HTMLCanvasElement & { __webglLossExtension?: { restoreContext: () => void } }).__webglLossExtension
    extension?.restoreContext()
  })
  await expect(page.locator('.universe')).toHaveAttribute('data-webgl-status', 'ready', { timeout: 15000 })
  await expect(page.getByLabel('三维场景性能监测')).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  const mobileCanvasBounds = await universeCanvas.boundingBox()
  expect(mobileCanvasBounds?.width ?? 0).toBeGreaterThan(0)
  expect(mobileCanvasBounds?.height ?? 0).toBeGreaterThan(0)
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.getByRole('button', { name: '关闭相机视野自动加载' }).click()
  await page.getByRole('button', { name: '卸载已加载空间节点' }).click()
  await expect(page.getByText('已卸载当前空间瓦片节点；场景对象随之释放。')).toBeVisible()
  await expect(page.getByLabel('空间瓦片结果')).toHaveCount(0)
  const spatialChild2 = 'XH-TEST-FRAME-E2E-GALAXY-2'
  await page.getByLabel('参考系ID').fill(spatialChild2)
  await page.getByLabel('父参考系').selectOption(spatialRoot)
  await page.getByLabel('空间层级').selectOption('galaxy')
  await page.getByLabel('物理单位').selectOption('ly')
  await page.getByLabel('x坐标').fill('3')
  await page.getByRole('button', { name: '保存参考系' }).click()
  await expect(page.getByText(new RegExp('参考系已保存：' + spatialChild2))).toBeVisible()
  await page.getByRole('button', { name: '加载空间瓦片' }).click()
  await expect(tilePanel.getByText(new RegExp(spatialChild2))).toBeVisible()
  await expect(page.getByText(/当前已载入 2 个空间节点/)).toBeVisible()
  await page.getByRole('button', { name: spatialChild + ' · 星系' }).click()
  await expect(page.getByText(/"precision": "decimal-string"/)).toBeVisible()
  const spatialPosition = await page.locator('pre').filter({ hasText: 'position_m' }).textContent()
  expect(spatialPosition).toContain('18921460945161600')
  expect(spatialPosition).toContain('0.707106781186548')
  const relativeGalaxyResponse = await request.get(
    '/api/v1/spatial/worlds/XH-TEST-UNIVERSE-001/frames/' + spatialChild +
    '/relative-position?origin_frame_id=' + spatialRoot,
  )
  expect(relativeGalaxyResponse.status()).toBe(200)
  expect(Number((await relativeGalaxyResponse.json()).position_m.x)).toBeCloseTo(18921460945161600, 0)
  const spatialPlanet = 'XH-TEST-FRAME-E2E-PLANET'
  await page.getByLabel('参考系ID').fill(spatialPlanet)
  await page.getByLabel('父参考系').selectOption(spatialChild)
  await page.getByLabel('空间层级').selectOption('planetary_body')
  await page.getByLabel('物理单位').selectOption('km')
  await page.getByLabel('x坐标').fill('1')
  await page.getByRole('button', { name: '保存参考系' }).click()
  await expect(page.getByText(new RegExp('参考系已保存：' + spatialPlanet))).toBeVisible()
  const relativePlanetResponse = await request.get(
    '/api/v1/spatial/worlds/XH-TEST-UNIVERSE-001/frames/' + spatialPlanet +
    '/relative-position?origin_frame_id=' + spatialChild,
  )
  expect(relativePlanetResponse.status()).toBe(200)
  expect(Number((await relativePlanetResponse.json()).position_m.x)).toBeCloseTo(1000, 8)
  await page.getByRole('button', { name: '进入参考系 ' + spatialChild, exact: true }).click()
  await expect(page.getByText(new RegExp('当前观察参考系 ' + spatialChild))).toBeVisible()
  await expect(page.getByText(/当前已载入 1 个空间节点/)).toBeVisible()
  await expect(page.locator('.universe')).toHaveAttribute('data-camera-transform-status', 'transformed')
  await expect(page.locator('.universe')).toHaveAttribute('data-camera-reference-frame', spatialChild)
  await page.getByRole('button', { name: '进入参考系 ' + spatialRoot, exact: true }).click()
  await expect(page.getByText(new RegExp('当前观察参考系 ' + spatialRoot))).toBeVisible()
  await expect(page.locator('.universe')).toHaveAttribute('data-camera-transform-status', 'transformed')
  await expect(page.locator('.universe')).toHaveAttribute('data-camera-reference-frame', spatialRoot)

  // 在隔离测试宇宙中建立1000个数据库空间节点，验证分页加载、三维实例化和批量卸载。
  const spatialToken = await page.evaluate(() => sessionStorage.getItem('xuanjie_admin_token'))
  expect(spatialToken).toBeTruthy()
  const spatialWorld = 'XH-TEST-UNIVERSE-001'
  for (let batch = 0; batch < 1000; batch += 20) {
    const writes = await Promise.all(Array.from({ length: 20 }, (_, offset) => {
      const index = batch + offset
      return request.put(
        '/api/v1/spatial/worlds/' + spatialWorld + '/frames/XH-TEST-LOAD-' + String(index).padStart(4, '0'),
        { headers: { Authorization: 'Bearer ' + spatialToken }, data: {
          parent_frame_id: spatialRoot, level: 'galaxy', unit: 'm',
          position: { x: String(index * 1000), y: '0', z: '0' },
          orientation: { x: 0, y: 0, z: 0, w: 1 },
        } },
      )
    }))
    for (const write of writes) expect(write.status()).toBe(200)
  }
  await page.getByLabel('瓦片边界 min_x').fill('0')
  await page.getByLabel('瓦片边界 max_x').fill('2000000')
  await page.getByLabel('瓦片尺寸').fill('1000000')
  await page.getByRole('button', { name: '进入参考系 ' + spatialRoot, exact: true }).click()
  await expect(page.getByText(/命中 1000 个节点/)).toBeVisible()
  await expect(page.getByText(/当前已载入 500 个空间节点/)).toBeVisible()
  await page.getByRole('button', { name: '加载本批下一页' }).click()
  await expect(page.getByText(/当前已载入 1000 个空间节点/)).toBeVisible()
  await expect(page.getByLabel('三维场景性能监测')).toContainText('/1018')
  await page.getByRole('button', { name: '卸载已加载空间节点' }).click()
  await expect(page.getByText('已卸载当前空间瓦片节点；场景对象随之释放。')).toBeVisible()

  await page.getByRole('button', { name: '推进周期 1' }).click()
  await expect(page.getByText(/模拟周期 1 已完成/)).toBeVisible()
  await page.getByRole('button', { name: '保存完整快照' }).click()
  await expect(page.getByText(/完整世界快照已保存/)).toBeVisible()
  await page.getByRole('button', { name: '推进周期 2' }).click()
  await expect(page.getByText(/模拟周期 2 已完成/)).toBeVisible()
  await page.getByRole('button', { name: '检查快照差异' }).click()
  await expect(page.getByText(/快照差异：/)).toBeVisible()
  await page.getByRole('button', { name: '恢复完整世界' }).click()
  await expect(page.getByText(/完整世界恢复完成：状态 18 项，拓扑实体 18 项，关系 17 条/)).toBeVisible()
  await page.getByRole('button', { name: '检查快照差异' }).click()
  await expect(page.getByText(/当前世界与快照完全一致/)).toBeVisible()
  await page.getByRole('button', { name: '查看事件历史' }).click()
  await expect(page.getByText(/世界历史已载入：/)).toBeVisible()
  await page.getByRole('button', { name: '资料管理' }).click()

  const secondLogin = await request.post('/api/auth/login', { data: { username, password: adminPassword } })
  expect(secondLogin.status()).toBe(200)
  const secondToken = (await secondLogin.json()).access_token
  await page.getByRole('button', { name: '查看我的登录设备' }).click()
  await expect(page.getByText('其他会话')).toBeVisible()
  await page.locator('.admin-history-item').filter({ hasText: '其他会话' }).getByRole('button', { name: '撤销此会话' }).click()
  const revokedSession = await request.get('/api/auth/me', { headers: { Authorization: 'Bearer ' + secondToken } })
  expect(revokedSession.status()).toBe(401)

  await page.getByPlaceholder('例如：story.editor').fill('e2e.editor')
  await page.getByLabel('初始密码').fill(editorPassword)
  await page.getByRole('button', { name: '创建独立账户' }).click()
  await expect(page.getByText('已创建账户：e2e.editor')).toBeVisible()

  const editorRow = page.locator('.admin-history-item').filter({ hasText: 'e2e.editor' })
  await editorRow.getByLabel('重置e2e.editor的密码').fill(resetPassword)
  await editorRow.getByRole('button', { name: '重置密码' }).click()
  await expect(page.getByText(/密码已重置/)).toBeVisible()
  const editorLogin = await request.post('/api/auth/login', { data: { username: 'e2e.editor', password: resetPassword } })
  expect(editorLogin.status()).toBe(200)

  await page.getByLabel('当前密码').fill(adminPassword)
  await page.getByLabel('新密码').fill(nextAdminPassword)
  await page.getByRole('button', { name: '修改密码并退出所有设备' }).click()
  await expect(page.getByText('密码已修改，所有会话均已撤销，请重新登录。')).toBeVisible()
  await expect(page.getByLabel('账户名')).toBeVisible()
  const oldAdminLogin = await request.post('/api/auth/login', { data: { username, password: adminPassword } })
  expect(oldAdminLogin.status()).toBe(401)
  await page.getByLabel('账户名').fill(username)
  await page.getByLabel('账户密码').fill(nextAdminPassword)
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByText(/当前账户：e2e\.admin/).first()).toBeVisible()

  const finalAdminLogin = await request.post('/api/auth/login', { data: { username, password: nextAdminPassword } })
  expect(finalAdminLogin.status()).toBe(200)
  const adminToken = (await finalAdminLogin.json()).access_token
  const adminHeaders = { Authorization: 'Bearer ' + adminToken }
  const reviewerPassword = 'Reviewer-' + randomBytes(24).toString('hex')
  const readonlyPassword = 'Readonly-' + randomBytes(24).toString('hex')
  const reviewerCreated = await request.post('/api/admin/accounts', {
    headers: adminHeaders,
    data: { username: 'e2e.reviewer', password: reviewerPassword, role: 'REVIEWER' },
  })
  expect(reviewerCreated.status()).toBe(200)
  const readonlyCreated = await request.post('/api/admin/accounts', {
    headers: adminHeaders,
    data: { username: 'e2e.readonly', password: readonlyPassword, role: 'READ_ONLY' },
  })
  expect(readonlyCreated.status()).toBe(200)
  const record = await request.post('/api/v1/content/ingest', {
    headers: adminHeaders,
    data: { filename: 'e2e-review-record.md', content: '浏览器角色权限验收资料' },
  })
  expect(record.status()).toBe(200)
  const recordId = (await record.json()).id
  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page.getByLabel('账户名')).toBeVisible()
  // 先独立验证审核员凭据，再通过真实会话恢复流程加载角色界面，避免浏览器自动填充干扰本段角色权限断言。
  const reviewerLogin = await request.post('/api/auth/login', {
    data: { username: 'e2e.reviewer', password: reviewerPassword },
  })
  expect(reviewerLogin.status()).toBe(200)
  const reviewerToken = (await reviewerLogin.json()).access_token
  await page.evaluate((token) => sessionStorage.setItem('xuanjie_admin_token', token), reviewerToken)
  await page.reload()
  await page.getByRole('button', { name: '资料管理' }).click()
  await expect(page.getByText(/当前账户：e2e\.reviewer/).first()).toBeVisible()
  const reviewerHeaders = { Authorization: 'Bearer ' + reviewerToken }
  const reviewerIngest = await request.post('/api/v1/content/inspect', {
    headers: reviewerHeaders,
    data: { filename: 'reviewer-denied.md', content: '审核员不能导入' },
  })
  expect(reviewerIngest.status()).toBe(403)
  const reviewerAction = await request.post('/api/v1/content/records/' + recordId + '/review', {
    headers: reviewerHeaders,
    data: { action: 'MARK_STRUCTURED', note: 'E2E 审核员权限检查' },
  })
  expect(reviewerAction.status()).toBe(200)

  const reviewerAccountId = (await reviewerCreated.json()).account.id
  const roleChanged = await request.patch('/api/admin/accounts/' + reviewerAccountId, {
    headers: adminHeaders,
    data: { role: 'READ_ONLY' },
  })
  expect(roleChanged.status()).toBe(200)
  const reviewerRevoked = await request.get('/api/auth/me', { headers: reviewerHeaders })
  expect(reviewerRevoked.status()).toBe(401)

  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page.getByLabel('账户名')).toBeVisible()
  await page.getByLabel('账户名').fill('e2e.readonly')
  await page.getByLabel('账户密码').fill(readonlyPassword)
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByText(/当前账户：e2e\.readonly/).first()).toBeVisible()
  const readonlyToken = await page.evaluate(() => sessionStorage.getItem('xuanjie_admin_token'))
  expect(readonlyToken).toBeTruthy()
  const readonlyHeaders = { Authorization: 'Bearer ' + readonlyToken }
  const readonlyWrite = await request.post('/api/v1/content/inspect', {
    headers: readonlyHeaders,
    data: { filename: 'readonly-denied.md', content: '只读用户不能写入' },
  })
  expect(readonlyWrite.status()).toBe(403)
})
