(() => {
  const CHANNEL = 'zufe-auth-helper'
  const PAGE_MARKER_SELECTOR =
    'meta[name="zufe-policy-rag"][content="zufe-auth-helper"]'

  function hasPageMarker() {
    return Boolean(document.querySelector(PAGE_MARKER_SELECTOR))
  }

  function isTrustedMessage(event) {
    if (event.source !== window) {
      return false
    }
    if (event.origin !== window.location.origin) {
      return false
    }
    // 只在顶层页面响应，避免跨源 iframe 借用扩展能力。
    if (window.top !== window) {
      return false
    }
    if (!hasPageMarker()) {
      return false
    }
    const data = event.data
    if (!data || typeof data !== 'object') {
      return false
    }
    return (
      data.channel === CHANNEL &&
      (data.type === 'PING' || data.type === 'REQUEST_ZUFE_COOKIES') &&
      typeof data.requestId === 'string' &&
      data.requestId.length > 0 &&
      data.requestId.length <= 128
    )
  }

  function reply(payload) {
    window.postMessage({ channel: CHANNEL, ...payload }, window.location.origin)
  }

  window.addEventListener('message', (event) => {
    if (!isTrustedMessage(event)) {
      return
    }
    const { type, requestId } = event.data
    if (type === 'PING') {
      reply({ type: 'PONG', requestId })
      return
    }
    if (type !== 'REQUEST_ZUFE_COOKIES') {
      return
    }
    chrome.runtime
      .sendMessage({ type: 'GET_ZUFE_COOKIES' })
      .then((response) => {
        if (!response || response.ok !== true) {
          reply({
            type: 'ZUFE_COOKIES_RESULT',
            requestId,
            ok: false,
            errorCode: (response && response.errorCode) || 'NOT_LOGGED_IN',
            error:
              (response && response.error) ||
              '未检测到教务处登录状态，请先在浏览器中登录教务处网页',
          })
          return
        }
        reply({
          type: 'ZUFE_COOKIES_RESULT',
          requestId,
          ok: true,
          storageState: response.storageState,
        })
      })
      .catch(() => {
        reply({
          type: 'ZUFE_COOKIES_RESULT',
          requestId,
          ok: false,
          errorCode: 'EXTENSION_RELOAD_REQUIRED',
          error: '本地登录助手连接已断开，请刷新当前页面后重试',
        })
      })
  })
})()
