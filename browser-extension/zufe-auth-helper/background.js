const COOKIE_DOMAIN = 'zufe.edu.cn'
const JWC_HTTPS_URL = 'https://jwc.zufe.edu.cn/'
const JWC_HTTP_URL = 'http://jwc.zufe.edu.cn/'
const JWC_NOTICE_URL =
  'https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1026'
const AUTH_HOST_RE = /(?:auth|cas|ids|sso)/i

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

function cookieHost(cookie) {
  return String((cookie && cookie.domain) || '')
    .trim()
    .toLowerCase()
    .replace(/^\.+/, '')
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
  const host = cookieHost(cookie)
  if (host !== COOKIE_DOMAIN && !host.endsWith(`.${COOKIE_DOMAIN}`)) {
    return false
  }
  if (typeof cookie.expirationDate === 'number' && cookie.expirationDate <= nowSeconds) {
    return false
  }
  return true
}

function isJwcOrAuthCookie(cookie) {
  const host = cookieHost(cookie)
  return (
    host === 'jwc.zufe.edu.cn' ||
    host === COOKIE_DOMAIN ||
    AUTH_HOST_RE.test(host)
  )
}

async function resolveStoreOption(sender) {
  const tabId = sender && sender.tab && sender.tab.id
  if (typeof tabId !== 'number' || !chrome.cookies.getAllCookieStores) {
    return {}
  }
  try {
    const stores = await chrome.cookies.getAllCookieStores()
    const matched = stores.find(
      (store) => Array.isArray(store.tabIds) && store.tabIds.includes(tabId),
    )
    if (matched && matched.id) {
      return { storeId: matched.id }
    }
  } catch {
    // 读取商店列表失败时回退默认 store。
  }
  return {}
}

async function queryPartitionedCookies(storeOpt) {
  try {
    return await chrome.cookies.getAll({
      domain: COOKIE_DOMAIN,
      partitionKey: {},
      ...storeOpt,
    })
  } catch {
    // 较旧 Chromium 内核不支持 partitionKey 筛选时静默跳过。
    return []
  }
}

async function collectZufeStorageState(sender) {
  const storeOpt = await resolveStoreOption(sender)
  // 同时覆盖父域、HTTPS/HTTP 教务处页面与分区存储，避免漏掉非 Secure 或 host-only 状态。
  const [domainCookies, httpsCookies, httpCookies, noticeCookies, partitionedCookies] =
    await Promise.all([
      chrome.cookies.getAll({ domain: COOKIE_DOMAIN, ...storeOpt }),
      chrome.cookies.getAll({ url: JWC_HTTPS_URL, ...storeOpt }),
      chrome.cookies.getAll({ url: JWC_HTTP_URL, ...storeOpt }),
      chrome.cookies.getAll({ url: JWC_NOTICE_URL, ...storeOpt }),
      queryPartitionedCookies(storeOpt),
    ])
  const nowSeconds = Date.now() / 1000
  const seen = new Set()
  const cookies = []
  for (const cookie of [
    ...domainCookies,
    ...httpsCookies,
    ...httpCookies,
    ...noticeCookies,
    ...partitionedCookies,
  ]) {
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
  if (!cookies.length || !cookies.some(isJwcOrAuthCookie)) {
    return {
      ok: false,
      errorCode: 'NOT_LOGGED_IN',
      error: '未检测到教务处登录状态，请先点击第 1 步前往教务处网页完成登录',
    }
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
  collectZufeStorageState(sender)
    .then(sendResponse)
    .catch(() => {
      sendResponse({
        ok: false,
        errorCode: 'PERMISSION_ERROR',
        error: '扩展读取登录状态失败，请在浏览器扩展管理页重新加载本扩展后重试',
      })
    })
  return true
})
