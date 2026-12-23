const COOKIE_DOMAIN = 'zufe.edu.cn'
const JWC_URL = 'https://jwc.zufe.edu.cn/'
const RELEVANT_COOKIE_DOMAINS = new Set([
  'jwc.zufe.edu.cn',
  '.zufe.edu.cn',
  'zufe.edu.cn',
])

function normalizeSameSite(value) {
  if (value === 'lax') {
    return 'Lax'
  }
  if (value === 'strict') {
    return 'Strict'
  }
  if (value === 'no_restriction') {
    return 'None'
  }
  return undefined
}

function toPlaywrightCookie(cookie) {
  const mapped = {
    name: cookie.name,
    value: cookie.value,
    domain: cookie.domain,
    path: cookie.path || '/',
    expires: typeof cookie.expirationDate === 'number' ? cookie.expirationDate : -1,
    httpOnly: Boolean(cookie.httpOnly),
    secure: Boolean(cookie.secure),
  }
  const sameSite = normalizeSameSite(cookie.sameSite)
  if (sameSite) {
    mapped.sameSite = sameSite
  }
  return mapped
}

function isRelevantCookie(cookie, nowSeconds) {
  if (!cookie || !cookie.name || typeof cookie.value !== 'string' || !cookie.value) {
    return false
  }
  const domain = String(cookie.domain || '').trim().toLowerCase()
  if (!RELEVANT_COOKIE_DOMAINS.has(domain)) {
    return false
  }
  if (typeof cookie.expirationDate === 'number' && cookie.expirationDate <= nowSeconds) {
    return false
  }
  return true
}

async function collectZufeStorageState() {
  // 同时按父域与教务处页面读取，避免漏掉 host-only Cookie。
  const [domainCookies, jwcCookies] = await Promise.all([
    chrome.cookies.getAll({ domain: COOKIE_DOMAIN }),
    chrome.cookies.getAll({ url: JWC_URL }),
  ])
  const nowSeconds = Date.now() / 1000
  const seen = new Set()
  const cookies = []
  for (const cookie of [...domainCookies, ...jwcCookies]) {
    if (!isRelevantCookie(cookie, nowSeconds)) {
      continue
    }
    const key = [
      cookie.storeId || '',
      cookie.domain,
      cookie.path || '/',
      cookie.name,
      cookie.partitionKey ? cookie.partitionKey.topLevelSite || '' : '',
    ].join('|')
    if (seen.has(key)) {
      continue
    }
    seen.add(key)
    cookies.push(toPlaywrightCookie(cookie))
  }
  if (!cookies.length) {
    return { ok: false, error: '请先在浏览器中登录教务处网页' }
  }
  return {
    ok: true,
    storageState: { cookies, origins: [] },
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.type !== 'GET_ZUFE_COOKIES') {
    return undefined
  }
  if (sender.id !== chrome.runtime.id) {
    return undefined
  }
  collectZufeStorageState()
    .then(sendResponse)
    .catch((error) => {
      sendResponse({
        ok: false,
        error: `读取教务处 Cookie 失败：${(error && error.message) || '未知错误'}`,
      })
    })
  return true
})
