# ZUFE 教务处登录助手

零构建依赖的 Manifest V3 浏览器扩展。管理员先在浏览器中登录教务处网页，再回到管理后台的「登录教务处以同步校内通知」弹窗，即可一键获取并保存登录凭证，无需手动按 F12 复制 Cookie。

## 安装（Chrome / Edge）

1. 打开 `chrome://extensions`（Edge 打开 `edge://extensions`）。
2. 开启页面右上角的「开发者模式」。
3. 点击「加载已解压的扩展程序」，选择本目录 `browser-extension/zufe-auth-helper`。
4. 回到管理后台页面刷新一次，再打开教务处登录弹窗。

## 使用

1. 在弹窗第 1 步点击「前往教务处网页登录 ↗」，完成统一身份认证。
2. 回到弹窗第 2 步，点击「一键获取并保存登录凭证」。
3. 弹窗提示保存成功后，即可继续使用通知同步。

如果尚未在教务处完成登录，扩展会提示「请先在浏览器中登录教务处网页」。

> 部署到线上域名时，需要在 `manifest.json` 的 `content_scripts.matches` 中显式添加对应域名（例如 `https://your-domain.example.com/*`），否则内容脚本不会在管理后台页面运行，弹窗将无法检测到扩展。

## 权限与安全说明

- 仅申请 `cookies` 权限与 `https://*.zufe.edu.cn/*` 主机权限，只读取教务处 `jwc.zufe.edu.cn` 与 `.zufe.edu.cn` 下的有效 Cookie。
- 内容脚本仅在页面存在 `<meta name="zufe-policy-rag" content="zufe-auth-helper">` 标识、顶层窗口、同源且 `event.source === window` 时响应固定握手消息。
- 扩展不读取、不保存管理后台登录 Token，也不向第三方发送任何数据；Cookie 只回传给当前管理后台页面用于调用本地后端保存会话。
- 未安装扩展时，仍可在弹窗折叠区「未安装扩展？手动导入」中粘贴 Cookie / cURL 内容或上传 `zufe_state.json`。
