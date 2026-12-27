# ChatGPT 无痕登录与 Token 提取

GitHub 仓库：<https://github.com/taiyangyukeji/chatgpt-token-studio>

当前版本：**v1.2.0**（版本号唯一来源为 `gettoken/version.py`，每次更新必须递增）

![ChatGPT Token Studio 主界面（示例数据）](docs/screenshot.png)

## Windows 桌面版

打包文件位于 `dist/ChatGPTTokenStudio.exe`。双击即可运行，无需安装 Python；电脑需要已安装 Microsoft Edge 或 Google Chrome。

选择卡密格式后，可直接粘贴批量卡密，**一行一个**（空行忽略）。界面校验全部卡密并显示数量，不会自动启动浏览器。点击 **开始提取** 后，严格从上到下依次登录，左侧和顶部显示当前账号及步骤。每项完整 Token 成功保存为 TXT 后，才从输入框删除该项卡密，并将邮箱添加到右侧 **已完成** 框；当前任务结束并关闭浏览器后自动处理下一项，直到全部完成。

TXT 默认以卡密邮箱命名，例如 `demo@example.com.txt`；同名文件存在时依次生成 `demo@example.com (2).txt` 等文件，保留已有结果。**单击已完成框中的邮箱**，即可使用系统默认程序打开该项保存的 Token TXT（也支持选中后按回车）。右侧继续显示最近一次提取的完整响应，可 **一键复制** 或 **另存为 TXT**。保存目录可在界面底部更改。

支持四类卡密：

| 类型 | 格式 |
| --- | --- |
| 原格式（保持兼容） | `账号----密码----2FA密钥` |
| 含邮箱密码与 2FA | `账号----密码----邮箱密码---2FA密钥`（最后也支持四个短横线） |
| 含邮箱密码，无 2FA | `账号----邮箱密码----密码` |
| 邮箱密码在前，含 2FA | `账号----邮箱密码----密码----2FA密钥` |

默认自动识别；三个字段时，第三字段能解析为有效 Base32 密钥则按原格式，否则受支持邮箱按第三类处理。四个字段且末字段为有效 2FA 密钥时，自动识别按“密码在前”的第二类处理；邮箱密码在前的第四类请在界面或 `--card-format mailtotp` 中手动选择。密码本身也可能符合 Base32，遇到歧义请手动选择格式。原格式末尾的字段说明仍会忽略。2FA 字段是可持续生成验证码的密钥，不是一次性的六位验证码。

邮箱自动取码仅支持 `mail.com`、`email.com`、`gmx.com`；`email.com` 通过 mail.com 登录。卡密含 2FA 密钥时优先使用账号密码登录：输入邮箱后若出现「检查你的收件箱」页面，自动点击「使用密码继续」（兼容按钮和链接），提交密码后再提交本机生成的 2FA 验证码完成登录。页面始终没有密码入口时，才在独立无痕标签页打开邮箱首页、点击登录、填写邮箱及邮箱密码，提交后至少等待 10 秒，再打开最新匹配的 OpenAI/ChatGPT 验证邮件并取码。仅含邮箱密码、不含 2FA 的第三类仍以邮件验证码为主。人机验证、邮箱额外验证或缺少 2FA 密钥时需要人工处理。

邮箱页保留至本次任务结束，不会在取码超时或页面短暂切换时单独关闭。程序兼容分行邮件列表、内嵌邮件正文和六格验证码输入；提交前核对完整六位数字确实已经填入。运行记录会分别显示查找邮件、读取正文、识别验证码、确认填入和提交阶段。自动取码失败时，无 2FA 的第三类账号保持邮件验证页面，可手动从保留的邮箱页复制验证码至 ChatGPT；任务完成、停止或整体超时后关闭本次无痕会话。

正文取码支持中文临时验证码模板、全角数字、分隔显示的数字及不可见字符。打开匹配邮件后仍无法通过正文读到验证码时，自动使用 Windows 本机 OCR 识别当前邮箱截图，最多尝试三次；兼容中文提示被 OCR 漏读但六位数字卡片清晰可见的情况。存在多个不同候选码时不自动提交。OCR 使用系统自带 Windows PowerShell 与 OCR 组件，无需 API 密钥、不调用外部大模型、不上传邮件或截图，截图临时文件在识别结束后清理。系统缺少 OCR 组件/语言时继续正文读取并保留邮箱供人工处理。

运行中可以点击 **停止**，程序会取消当前任务、关闭本次无痕浏览器，并停止启动后续账号。任一项登录或保存失败时暂停队列，失败项及后续卡密保留在输入框，修正后可再次点击开始。已成功保存的结果保留在已完成框。卡密多行输入框运行时禁止编辑，卡密不会保存到桌面版设置或打包进 EXE；已完成列表仅在本次打开程序期间保留，TXT 文件持续保存在磁盘。加密会话保存在 `%LOCALAPPDATA%/ChatGPTTokenStudio/`；TXT 默认保存在用户文档目录的 `ChatGPTTokenStudio` 文件夹。桌面版沿用每步 2–6 秒随机等待、登录后至少等待 10 秒、每次全新无痕会话的规则。

从源码运行界面：

```powershell
.\.venv\Scripts\python.exe desktop.py
```

重新构建 EXE：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe build_windows.py
```

打包脚本只收集程序源码、运行库与图标；不收集 `.local/`、Token 文件、测试输出或卡密信息。

## 命令行版

Windows / Python 3.11+。每次启动全新的无痕浏览器上下文，输入账号，根据页面和凭据自动选择邮箱验证码或密码及本机 TOTP 验证。登录跳转回官网后至少等待 10 秒，再在同一浏览器的当前登录页面内请求 `https://chatgpt.com/api/auth/session`，读取并保存完整响应内容（含 `accessToken`）。

## 运行

在项目目录打开 PowerShell：

```powershell
.\setup.cmd
.\gettoken.cmd configure --card
.\gettoken.cmd login --out .\token.txt
```

配置时粘贴上述任一卡密，输入不回显。可用 `configure --card --card-format legacy`、`full`、`mail` 或 `mailtotp` 明确指定格式（默认 `auto`）。如果密码包含分隔符，使用 `.\gettoken.cmd configure` 分字段输入；此模式也可选填邮箱密码。

凭据已经配置过时，只需运行 `login`。默认使用已安装的 Microsoft Edge。要在登录成功后保留当前无痕窗口：

```powershell
.\gettoken.cmd login --keep-open
```

每次 `login` 都重新登录，不加载历史 Cookie、localStorage、浏览器目录或旧 token。关闭无痕上下文后本次浏览器状态丢弃，配置凭据和加密 token 保留。旧版留下的 `browser/`、`cookies.dpapi` 文件不会再加载或更新。

## 登录步骤

1. 打开新的无痕浏览器上下文并访问 ChatGPT。
2. 点击登录，输入邮箱。
3. 如果出现“检查你的收件箱 / 查看收件箱”，卡密含 2FA 时自动点击“使用密码继续”（兼容按钮、链接与文本），否则有受支持邮箱密码时自动登录邮箱提取邮件验证码。该验证码页面既可能在 auth.openai.com，也可能直接弹在 chatgpt.com 首页且地址栏不变，两种都按同样规则处理。
4. 输入配置的账号密码。
5. 根据验证器提示，在本机生成并提交 6 位 TOTP 验证码。
6. 登录跳转回 ChatGPT 后至少等待 10 秒，再从当前登录页面请求 session 地址。
7. 检查 `accessToken` 和账号邮箱，保存加密结果，并将完整响应原文保存为 TXT。

每次打开页面、点击、完成一个字段输入和提交表单后，分别随机等待 2–6 秒，再继续下一项操作。登录跳转回官网后至少等待 10 秒再读取 token。随机等待用于放慢操作、留出页面加载时间，不能保证网站将其识别为人工操作。

每种凭据或验证码最多自动提交一次，避免错误凭据反复提交。2FA 在本机使用 RFC 6238 SHA-1、30 秒、6 位参数生成，不向第三方验证码网站发送密钥。验证码剩余有效期不足以覆盖输入等待和提交时，会等待下一轮再填写。请保持 Windows 时间同步。无法识别的验证码框、缺少邮箱密码且无密码入口的邮件验证、手机确认、人机验证等步骤会等待人工处理。

提取沿用当前已登录页面的 Cookie，直接请求 session 地址，不额外打开标签页。只保存包含有效 accessToken 且账号匹配的 JSON 完整原文；HTML 验证或错误页面不会被写入 TXT。

手动完成整个登录流程并自动提取：

```powershell
.\gettoken.cmd login --manual --timeout 600
```

## Token 输出

默认同时保存 `.local/default/session.dpapi` 加密副本和项目目录下的 `token.txt` 完整原文。导出上次保存的完整响应原文：

```powershell
.\gettoken.cmd export --out .\token.txt
```

TXT 内容是 session 地址返回的完整 JSON 原文，保留全部字段、嵌套结构、空白与换行，不添加工具元数据。`expires` 是 session 响应给出的到期时间，可能与 token 自身有效期不同，也无法保证服务端不会提前撤销。

导出文件是明文，请仅供受信任的本机程序使用。文件已存在时默认不覆盖。需要更新现有文件：

```powershell
.\gettoken.cmd export --out .\token.txt --force
```

`export` 只导出本地结果，不联网验证。需要新的登录提取时运行 `login`，输出到一个尚不存在的文件名；内部加密 token 会自动更新。

## 数据与其他参数

```powershell
.\gettoken.cmd --version
.\gettoken.cmd status
.\gettoken.cmd --account personal configure --card
.\gettoken.cmd --account personal login --out .\personal-token.txt
```

`--account` 区分本地凭据和 token 文件，不复用浏览器会话。`--data-dir <目录>` 可指定数据根目录；这两个参数放在子命令前面。

默认数据：

| 路径 | 内容 |
| --- | --- |
| `.local/<account>/credentials.dpapi` | Windows 当前用户 DPAPI 加密的账号、密码、可选邮箱密码和 2FA 密钥 |
| `.local/<account>/session.dpapi` | DPAPI 加密的完整响应原文及校验元数据 |
| `.local/<account>/browser.lock` | 同一账号的进程锁，进程结束后自动释放 |

`.local/` 和默认 `token.txt` 已加入 Git 忽略。自定义明文导出文件名需要自行忽略。加密文件通常只能由配置时的 Windows 用户在同一电脑解密。

默认使用 Edge。Chrome 可指定 `login --channel chrome`。Playwright Chromium 需先安装：

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
.\gettoken.cmd login --channel chromium
```

## 测试

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -v
```

测试使用虚构凭据，浏览器请求全部由本地路由处理，覆盖四类卡密与手动格式选择、三个邮箱域名取码、邮箱失败回退、邮件验证码后追加 TOTP、密码入口（按钮和链接）、至少 10 秒的读取等待、当前登录页面提取与完整原文保存、下一次运行不保留 Cookie 或 localStorage、人工邮箱验证、加密和输出保护。离线页面不能代替真实邮箱账号的在线联调；提供方页面变化或额外验证可能需要人工处理。

官网页面和 session 内部接口可能变化；无法识别的页面需要人工接管。网页登录 token 不能直接作为官方 API Key 使用。

参考：[Playwright 无痕上下文](https://playwright.dev/python/docs/api/class-browser#browser-new-context)、[RFC 6238](https://www.rfc-editor.org/rfc/rfc6238)、[Windows DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)。

## 版本与更新记录

版本号只在 `gettoken/version.py` 中维护，界面、命令行 `--version`、`status` 输出、EXE 文件属性与打包说明均自动读取该值。

- 每次更新（新功能、修复、界面调整）都必须修改 `__version__` 并在下表追加一行记录。
- 采用语义化版本：修复递增补丁号（`1.1.0` → `1.1.1`），新功能递增次版本号（`1.1.1` → `1.2.0`），不兼容变更递增主版本号（`1.2.0` → `2.0.0`）。
- 重新打包后同步更新 GitHub Release 的版本号与安装包。

| 版本 | 日期 | 更新内容 |
| --- | --- | --- |
| v1.2.0 | 2026-12-27 | 界面左下角新增 GitHub 源码链接，单击用默认浏览器打开项目仓库 |
| v1.1.0 | 2026-12-27 | 新增统一版本号模块；新增 `--version` 参数与 `status` 版本字段；窗口标题、EXE 文件属性和打包说明显示版本号；README 增加版本记录 |
| v1.0.0 | 2026-12-27 | 首个公开版本：桌面版批量提取、四类卡密自动识别、邮箱取码与 2FA、完整 Token 保存为 TXT |

## 免责声明

- 本项目仅用于浏览器自动化与登录流程的学习和研究，请勿用于未经授权的账号访问、账号买卖或任何违反目标网站服务条款的行为。
- 使用者应确保对所登录账号拥有合法使用权，并自行承担凭据、Token 与本机数据的保管责任。因使用本项目导致的账号封禁、凭据泄露或其他损失，作者不承担责任。
- 本项目与 OpenAI、Microsoft、mail.com、email.com、gmx.com 等平台无关联，也未获得其授权或认可。
- 仓库不包含任何真实账号、卡密或 Token，请勿将本地生成的 `.local/`、`token*.txt`、`token.json` 等文件提交到公开仓库。

## 许可证

本项目基于 [MIT License](LICENSE) 开源。

