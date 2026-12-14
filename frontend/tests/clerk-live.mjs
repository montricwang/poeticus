// 显式运行的开发实例验收。测试邮箱不收信，每次创建两个独立的合成账号。
import assert from 'node:assert/strict'
import { randomBytes, randomUUID } from 'node:crypto'
import { setTimeout as delay } from 'node:timers/promises'
import { clerkSetup, setupClerkTestingToken } from '@clerk/testing/playwright'
import { chromium, expect } from '@playwright/test'
import { createServer } from 'vite'

assert.equal(process.env.POETICUS_CLERK_LIVE, '1')
assert(process.env.CLERK_SECRET_KEY?.startsWith('sk_test_'))
assert(process.env.VITE_CLERK_PUBLISHABLE_KEY?.startsWith('pk_test_'))
const api = 'http://127.0.0.1:19532'
assert.equal((await (await fetch(api + '/api/info')).json()).version, 'clerk-isolated-v090')
process.env.POETICUS_API_PROXY_TARGET = api
await clerkSetup({ dotenv: false })
const server = await createServer({ server: { host: '127.0.0.1', port: 19531, strictPort: true } })
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
page.setDefaultTimeout(30000)
const button = (name) => page.getByRole('button', { name, exact: true }).first()
const avatar = page.locator('.cl-userButtonTrigger')
const pair = 'pc' + randomBytes(5).toString('hex')
let mobile = false

async function capture(name) {
  const modal = page.locator('.cl-cardBox:visible').first()
  await expect(modal).toBeVisible()
  await page.evaluate(() => document.fonts.ready)
  // 首次打开时外部图标可能晚于字体到达。
  await expect
    .poll(() =>
      modal.locator('img').evaluateAll((images) => images.every((image) => image.complete)),
    )
    .toBe(true)
  const bounds = await modal.boundingBox()
  assert(bounds.x >= 0 && bounds.x + bounds.width <= page.viewportSize().width + 1)
  const title = modal.locator('.cl-headerTitle').first()
  await expect(title).toHaveCSS('font-family', /Noto Serif SC/)
  await expect(title).toHaveCSS('font-size', '20px')
  await expect(title).toHaveCSS('font-weight', '500')
  await page.screenshot({
    path: 'test-results/clerk/' + (mobile ? 'mobile-' : 'desktop-') + name + '.png',
    animations: 'disabled',
  })
}

// 令牌只留在浏览器中。与应用相同，每次都从当前会话取令牌。
async function request(path, method = 'GET', data, expected = 200) {
  const result = await page.evaluate(
    async ({ path, method, data }) => {
      const token = await window.Clerk.session?.getToken()
      const response = await fetch('/api/' + path, {
        method,
        headers: {
          ...(token ? { Authorization: 'Bearer ' + token } : {}),
          ...(data ? { 'Content-Type': 'application/json' } : {}),
        },
        body: JSON.stringify(data),
      })
      return { status: response.status, body: await response.json() }
    },
    { path, method, data },
  )
  assert.equal(result.status, expected, method + ' ' + path)
  return result.body
}

async function enter(user, signup) {
  await button(signup ? '注册' : '登录').click()
  const email = user + '+clerk_test@example.com'
  const form = page.locator('.cl-card')
  const field = form.locator(signup ? 'input[name=emailAddress]' : 'input[name=identifier]')
  await field.waitFor()
  await capture(signup ? 'signup' : 'signin')
  await field.fill(email)
  // 开发实例可能还要求用户名和密码，登录始终选邮箱验证码。
  if (signup) {
    if (await form.locator('[name=username]').isVisible())
      await form.locator('[name=username]').fill(user)
    if (await form.locator('[name=password]').isVisible())
      await form.locator('[name=password]').fill(randomBytes(20).toString('hex') + 'T7!')
  }
  await form.locator('.cl-formButtonPrimary').first().click()
  const code = page.getByText('输入邮箱验证码', { exact: true })
  const alternative = page.getByText('换一种登录方式', { exact: true })
  await code.or(alternative).first().waitFor()
  if (!(await code.isVisible())) {
    await alternative.first().click()
    await page
      .getByText(/发送验证码至/)
      .first()
      .click()
  }
  await code.waitFor()
  await capture(signup ? 'registration-code' : 'login-code')
  await form.locator('input[autocomplete=one-time-code],.cl-otpCodeField input').first().focus()
  await page.keyboard.type('424242', { delay: 50 })
  await avatar.waitFor()
  await page.getByText('记忆', { exact: true }).waitFor()
  const session = await request('auth/session', 'POST')
  assert.match(session.user_id, /^[a-f0-9-]{36}$/)
  assert.equal(session.memory_available, true)
  console.log(mobile ? 'mobile' : 'desktop', signup ? 'signup' : 'signin', 'verified')
  return session
}

async function account() {
  await avatar.click()
  await page.getByText('管理账号', { exact: true }).click()
  await page.getByText('主邮箱', { exact: true }).first().waitFor()
  await capture('account')
  await page.keyboard.press('Escape')
  await page.locator('.cl-cardBox:visible').first().waitFor({ state: 'hidden' })
}

async function signOut() {
  await avatar.click()
  await page.getByText('退出登录', { exact: true }).click()
  await button('登录').waitFor()
  await expect(page.getByText('记忆', { exact: true })).toHaveCount(0)
  await request('conversations', 'GET', undefined, 401)
}

const chat = (conversation_id, question) =>
  request('chat', 'POST', {
    conversation_id,
    turn_number: 1,
    context: { id: 'example', title: '秋思' },
    poem: '枯藤老树昏鸦。',
    question,
  })

try {
  await server.listen()
  await setupClerkTestingToken({ page })
  const settings = page.waitForResponse((r) =>
    r.url().startsWith('https://' + process.env.CLERK_FAPI + '/v1/environment'),
  )
  await page.goto('http://127.0.0.1:19531')
  const environment = await (await settings).json()
  assert(
    environment.auth_config.test_mode &&
      environment.display_config.instance_environment_type === 'development',
  )
  const a = await enter(pair + 'a', true)
  assert.equal(a.memory_opt_in, false)
  await account()
  await page.getByText('记忆', { exact: true }).click()
  page.once('dialog', (d) => d.accept())
  const checkbox = page.getByRole('checkbox', { name: '开启私人长期记忆' })
  const [consent] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/api/auth/memory-preference')),
    checkbox.click(),
  ])
  assert.equal((await consent.json()).memory_opt_in, true)
  await expect(checkbox).toBeChecked()
  const origin = randomUUID()
  await chat(origin, '我最喜欢的宋代词人是姜夔。请只回复好的。')
  const source = 'conversations/' + origin
  const { messages } = await request(source)
  assert.equal(messages.length, 2)
  let record
  for (let i = 0; i < 60 && !record; i++) {
    await delay(1000)
    record = (await request('memories')).memories.find((m) => m.memory.includes('姜夔'))
  }
  assert(record)
  assert.deepEqual(
    record.trigger_message_ids,
    messages.map((m) => m.id),
  )
  await button('查看记忆').click()
  await button('查看来源').click()
  await expect(page.locator('details[open]')).toContainText('姜夔')
  await page.getByText('记忆', { exact: true }).click()
  await signOut()
  mobile = true
  await page.setViewportSize({ width: 390, height: 844 })
  await page.emulateMedia({ colorScheme: 'dark' })
  const b = await enter(pair + 'b', true)
  assert.notEqual(a.user_id, b.user_id)
  assert.equal(b.memory_opt_in, false)
  await account()
  assert.deepEqual((await request('conversations')).conversations, [])
  assert.deepEqual((await request('memories')).memories, [])
  await request(source, 'GET', undefined, 404)
  await request(source, 'DELETE', undefined, 404)
  await request('memories/' + record.id, 'PATCH', { text: '未授权更正' }, 405)
  await request('memories/' + record.id, 'DELETE', undefined, 404)
  await expect(page.locator('body')).not.toContainText('姜夔')
  await signOut()
  assert.deepEqual(await enter(pair + 'a', false), { ...a, memory_opt_in: true })
  assert.deepEqual((await request(source)).messages, messages)
  assert.match((await chat(randomUUID(), '我最喜欢的宋代词人是谁？')).answer, /姜夔/)
  await signOut()
  mobile = false
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.emulateMedia({ colorScheme: 'light' })
  assert.deepEqual(await enter(pair + 'b', false), b)
  await signOut()
  console.log(
    'PASS: email codes, logout, UUIDs, private chat, consent, sources, isolation and recall',
  )
} finally {
  await browser.close()
  await server.close()
}
