# 舆情采集工作台 (Media Spider)

Windows 本地单用户舆情采集工具，采用 **FastAPI + SQLite + Vue 3 + Naive UI** 架构，分阶段演进并面向未来 PyInstaller 单文件/目录 `.exe` 分发。

## 下载使用

- 最新发布包与更新日志见 [GitHub Releases](https://github.com/ArnoNum1/media_spider/releases/latest)。
- 完整发布包 `MediaSpider-<version>.zip` 内含 `MediaSpider.exe`、便携 `chrome/` 与 `版本.txt`，解压后双击 `MediaSpider.exe` 即可使用。
- 老版本升级：完全退出旧版程序后，仅替换同目录的 `MediaSpider.exe` 即可，`data/`、`profiles/`、`logs/`、`exports/` 与登录态都会保留。

## 第二阶段（当前）：浏览器管理 + 采集框架

- **内置有头浏览器管理**（`backend/app/browser/`）：
  - 仅从程序同级 `chrome/` 目录加载内置便携版 `chrome.exe` 与 `chromedriver.exe`（可用 `scripts/download_chrome.py` 准备）。
  - **浏览器身份模式**（`MEDIA_SPIDER_BROWSER_PROFILE=shared|isolated`，默认 `shared`）：
    - `shared`：**复用用户日常那个 Chrome profile**（默认用户数据目录 `%LOCALAPPDATA%\Google\Chrome for Testing\User Data`，可用 `MEDIA_SPIDER_CHROME_USER_DATA_DIR` 覆盖）。启动命令与双击完全一致——不传 `--user-data-dir`、不传 `--profile-directory`，站点看到的是同一个账号、同一个设备身份（Cookie jar、Local State、profile 历史），这正是「双击登录正常、工具唤起却提示账号异常」的根本解法。日常 Chrome 必须完全退出（工具检测到它占用该 profile 时直接报错，并提示可改用 isolated）；工具**不清理**用户的会话恢复文件与 Preferences，关闭时走 CDP `Browser.close` 优雅退出，避免在用户日常浏览器里留下「要恢复页面吗？」气泡。
    - `isolated`：每个平台使用各自的浏览器用户数据目录 `profiles/chrome_user_data/<platform>/` 与独立的 Cookie 快照 `profiles/cookies/<platform>.json`，Cookie 回灌时再按平台域名过滤——淘宝会话不会被注入京东浏览器，各平台在站点侧呈现为互不相干的独立设备。代价是设备身份全新，站点可能以「账号异常」拦截，因此不再作为默认。
    - shared 模式的 Cookie 快照另存为 `profiles/cookies/<platform>.shared.json`，与 isolated 快照物理隔离：日常浏览器的会话令牌绝不会被回灌进全新 profile（那正是风控最典型的「异地设备」特征）；shared 模式回灌时也只补齐缺失的 Cookie，不覆盖用户刚刷新出来的登录态。
    - 全局仍通过线程锁 + 进程文件锁确保同一时刻仅允许运行一个浏览器实例；严格禁止无头模式。
  - **手动启动模式的浏览器**（`backend/app/browser/manager.py`）：由本工具直接拉起内置 `chrome.exe`（与用户双击同一二进制、同样的命令行风格），ChromeDriver 只通过 DevTools 端口**接管**，不再由 ChromeDriver 启动浏览器——因此不会出现「正由自动化测试软件控制」信息栏、自动化扩展或自动化开关；除 `--user-data-dir`（仅 isolated 模式）与 `--remote-debugging-port` 外不附加任何启动参数，也不强制窗口尺寸。
  - 若该 profile 已被一个**未开启调试端口**的 Chrome 占用，工具会给出可直接复制的手动启动命令；用该命令启动后工具会自动接管同一实例。
  - **调试端口隐蔽**：WebDriver 必然要在本机开一个回环调试端口，而页面 JS 可以用 WebSocket 探测它（握手不受 CORS 限制）。因此端口取**随机高位端口**（不用易被优先探测的 9222），并在文档起始注入脚本中把页面发往回环地址的 WebSocket / fetch / XHR 全部改成与「本机没有调试器」一致的失败结果，使端口对站点不可见（`backend/app/browser/stealth.py`，由 `backend/tests/test_stealth_script_js.py` 以 Node 执行注入脚本验证，不开浏览器、不联网）。
  - isolated 模式启动前自动清理 Chrome 会话恢复文件（`Sessions/`、`Last Session`、`Current Session`、`Last Tabs`、`Current Tabs` 与 `Preferences` 崩溃恢复标志），保证每次空白页启动且完整保留 Cookies 与 Local Storage 登录态；shared 模式**跳过**该清理，不动用户日常浏览状态。
  - 反自动化：**只做最小干预**。禁用 Blink 自动化标志（`--disable-blink-features=AutomationControlled`，使 `navigator.webdriver` 为 false，与手动启动一致）；CDP `Page.addScriptToEvaluateOnNewDocument` 仅在该标志失效时兜底修正 `navigator.webdriver`（使用与真实 Chrome 相同的 accessor 形状、值 false），**不再伪造** `navigator.languages` / `plugins` / `mimeTypes`（真实 Chrome 本就自带，伪造值与原生值不一致反而是明显的自动化特征）。
  - **清除 driver 痕迹（京东「账号异常」根因，已复验通过）**：ChromeDriver 一旦 attach，就会在每个页面注入 8 个 `cdc_adoQpoasnfa76pfcZLmcfl_*` 全局变量——这是最著名的自动化指纹，一行 `"cdc_" in window` 即可判定自动化，服务端据此拦截（首页「当前页面异常」、登录时「账号异常」）。实测（2026-12-11）：零参数双击与「仅加调试端口」访问京东**均正常**，只有 attach 才被拦。因此注入脚本在页面任何脚本执行前删除 window / document 上的 driver 痕迹（`cdc_*`、`$cdc_*`、`__webdriver*`、`__driver*`、`__selenium*`、`$chrome_asyncScriptInfo` 等）；端口盲化包装器改用 **Proxy** 实现，`Function.prototype.toString` 仍报告 `[native code]`，包装器自身不构成指纹。
  - 后台保活与超时容错：内置窗口遮挡/锁屏防休眠参数；页面加载超时 30 秒后自动执行 `window.stop()` 停止加载且不抛异常。
  - 断连快速检测与容错：基于进程探活 + 本地 CDP `/json/list` 短超时探测（绕过系统代理，默认 0.5 秒超时、失败重试 2 次），用户手动关闭浏览器时快速抛出 `BrowserClosedError`，避免 WebDriver 长时间卡死；只有探测明确返回「无页面目标」或 Chrome/chromedriver 进程确实退出才判定浏览器已关闭，单次探测超时且进程仍存活时按瞬时卡顿记录 WARNING 并继续运行，避免误杀正在采集的任务。判定失败时异常消息与日志会附带具体原因（进程号、调试端口、探测结果）。
  - **任务运行期间不因网页保活断开自动退出**：关闭采集网页后后台会延迟退出，但只要仍有采集任务在运行就保持程序与浏览器存活，等任务结束后再关闭浏览器并退出，防止切屏、最小化或误关网页标签导致采集中断。
- **采集中断数据保全与断点恢复**（`backend/app/tasks/runner.py`）：
  - 采集过程中每批新增数据通过 `ctx.emit_rows` 即时追加写入 `data/recovery/task_<id>_<stamp>.jsonl` 断点文件（含每条记录），即使程序突发异常、被强杀或浏览器被关闭也不会丢失已采数据。
  - 任务结束时无论状态是成功、取消（含浏览器被关闭/任务被停止）还是失败，只要已采集到数据都会导出 Excel；浏览器被关闭时插件保留已采集条数并标记任务为 cancelled 而不是抛出异常丢弃数据。
  - 启动时自动扫描残留断点文件（`recover_pending_checkpoints`），按插件列定义导出为 `exports/recovered_task<id>_<stamp>.xlsx` 并写回对应执行记录的导出文件、条数与「断点恢复」说明；已有有效导出的断点仅清理不重复导出。
- **日志下载与诊断**：
  - 执行记录页提供「下载全部日志」（`GET /api/logs/export`，打包当天与历史日志为 zip）与日志弹窗内「下载任务日志」（`GET /api/records/{id}/logs/download`）。
  - 任务日志桥接 `media_spider.spider`、`media_spider.browser`、`media_spider.lifecycle`、`media_spider.launcher`、`media_spider.tasks.runner` 等 logger，并记录插件、链接数、身份模式、取消原因、导出结果与异常回溯，便于在用户环境定位问题。
- **采集框架与内置防风控**（`backend/app/spider/`）：
  - 脚本侧通过 `spider = SpiderFramework()` 无参构造，由平台上下文注入 `driver`。
  - 提供导航交互（`goto`/`click`/`click_text`/`input`/`wait`/`keyboard`/`exists`/`exists_text`，含滚至视口中央、JS 点击与 JS 注入兜底）、单次 JS 批量提取（`extract`/`extract_list`/`extract_table`）、标签页管理（`switch_tab`/`close_tab`/`close`）。
  - 框架统一内置防风控：操作前随机时延；页面滚动 `scroll_page` 与独立容器滚动 `scroll_container` 均采用纯 JS 分段平滑滚动，强制 2–5 秒随机滚动间隔、滚后随机停顿及每 20 次滚动 60–120 秒分批长冷却。

## 第一阶段：最小可运行骨架

- **后端服务**：FastAPI + SQLite（WAL 模式），提供健康检查 `/api/health` 与版本信息 `/api/version`，全部时间统一采用东八区时间（`Asia/Shanghai, UTC+8`）。
- **统一日志**：所有应用与 Uvicorn 日志统一输出至 `logs/app.log`，按东八区零点按天自动分割归档为 `logs/app-YYYY-MM-DD.log`。
- **前端界面**：Vue 3 + TypeScript + Naive UI，顶部导航包含四个核心入口：**仪表盘 / 自动化采集 / 执行记录 / 登录管理**。
- **路径可移植**：通过 `backend/app/core/paths.py` 自动区分开发目录与 PyInstaller 打包后的 `_MEIPASS` / `sys.executable` 目录，零硬编码路径，并支持通过 `MEDIA_SPIDER_HOME` 环境变量重定位运行数据目录。
- **本阶段边界**：不涉及具体采集插件与 Selenium 自动化采集逻辑。

## 目录结构

```text
media_spider/
├── run.py                    # 统一启动入口（支持自动打开浏览器、端口顺延与未来 exe 打包）
├── requirements.txt          # Python 依赖
├── backend/
│   ├── app/
│   │   ├── main.py           # FastAPI 应用工厂与前端静态资源托管
│   │   ├── api/health.py     # /api/health 与 /api/version 接口
│   │   ├── core/
│   │   │   ├── config.py     # 应用版本与环境配置
│   │   │   ├── paths.py      # 可移植路径解析（兼容开发态与 PyInstaller）
│   │   │   ├── timezone.py   # 东八区时间工具
│   │   │   └── logging.py    # 统一按天分割日志
│   │   └── db/database.py    # SQLite 初始化与健康检查
│   └── tests/test_phase1.py  # 第一阶段自动化测试
├── frontend/                 # Vue 3 + Vite + Naive UI 前端工程
├── data/                     # 运行期生成：SQLite 数据库
├── logs/                     # 运行期生成：按天分割日志
├── exports/                  # 预留：Excel 导出目录
├── profiles/                 # 预留：浏览器登录态目录
└── plugins/                  # 预留：采集插件目录
```

## 本地启动方式

### 1. 无黑窗启动（贴近未来 EXE `--noconsole` 双击体验，关闭网页后自动退出后台）

```powershell
# 构建前端静态产物
npm.cmd --prefix frontend run build

# 方式 A：直接双击根目录 start_silent.vbs（零黑窗、自动弹页、关页自动杀后台）
# 方式 B：命令行使用 pythonw 静默启动
.\.venv\Scripts\pythonw.exe run.py
```

### 2. 前后端分离热更新开发模式

```powershell
# 终端 1：启动后端（开发态禁用自动弹页与关页自动退出）
.\.venv\Scripts\python.exe run.py --no-browser --no-auto-shutdown

# 终端 2：启动 Vite 开发服务器（已代理 /api 至 127.0.0.1:8000）
npm.cmd --prefix frontend run dev
```

### 3. 运行自动化测试

```powershell
.\.venv\Scripts\python.exe -m pytest
```

### 4. 打包发布（干净分发包）

对齐原版 onefile 形态：PyInstaller 把后端 + `frontend/dist` + `configs` 打进单个 `MediaSpider.exe`（`--noconsole`），
外置只有便携 `chrome/`，运行数据（`data/`、`profiles/`、`logs/`、`exports/`）由程序首次启动时在 exe 同级目录自动创建。

```powershell
# 需要构建依赖（首次请确认后安装）
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt

# 完整构建：前端构建 → PyInstaller 生成 exe → 干净打包 → 校验 → 生成 zip
.\.venv\Scripts\python.exe scripts\build_release.py

# 复用已构建 exe，只做干净打包（可选）
.\.venv\Scripts\python.exe scripts\build_release.py --exe dist/MediaSpider.exe --skip-frontend
```

产物：

```
release/MediaSpider-<version>/
├── MediaSpider.exe
├── chrome/                # 仅便携 Chrome + ChromeDriver（自动剔除 debug.log / First Run）
└── 版本.txt
release/MediaSpider-<version>.zip
```

**干净包约定**：`scripts/build_release.py` 的 `verify_clean_release()` 会对产物做硬校验——只要出现 `profiles/`、
`chrome_user_data/`、`cookies/`、`session_cookies.json`、`*.shared.json`、`devtools_port`、`.browser.lock`、
`data/`、`logs/`、`exports/`、`*.db`、`*.xlsx`、`*.log`、`reference/`、`scripts/` 等任一项，就删除产物并报错退出，
保证发给用户的工具包不含任何本机采集数据、登录态或 Cookie 残留。

## 许可证

本项目采用 [MIT License](LICENSE) 开源。

## 使用声明

本项目为本地运行的数据采集辅助工具，仅用于学习与合法授权的数据采集场景；使用时请遵守目标平台的服务条款、robots 规则以及所在地区的法律法规。
