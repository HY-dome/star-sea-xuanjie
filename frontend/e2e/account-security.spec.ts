import { test, expect } from '@playwright/test'
import { randomBytes } from 'node:crypto'

test('独立账户登录、会话撤销、成员密码重置与自助改密', async ({ page, request }) => {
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
