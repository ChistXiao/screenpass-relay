# ScreenPass Relay · 屏码转发

把**只能显示在屏幕上的二维码**实时转发到手机可打开的网页：微信小程序会员码 / 取币码 / 付款码、桌面客户端收款码、取件码、排队码，以及任何会写入缓存图片目录的二维码。

> 典型问题：微信小程序把会员码画在 canvas 上，不落盘、没有缓存文件可读，但你又需要在另一台设备上打开它。ScreenPass Relay 在运行该程序的 Windows 主机上抓取窗口画面 → 解码二维码 → 通过带访问密码的网页实时展示，并自动跟随换码。

![页面预览（演示数据）](docs/preview.png)

> 预览图使用**模拟数据**（示例品牌“示例屏码转发”、示例事件），仓库内不含任何真实门店、账号、密码、二维码载荷或取币记录。

---

## 目录

- [核心特性](#核心特性)
- [适用场景](#适用场景)
- [架构](#架构)
- [环境要求](#环境要求)
- [安装](#安装)
- [快速开始 A：图片目录模式（自带 demo）](#快速开始-a图片目录模式自带-demo)
- [快速开始 B：微信小程序窗口模式](#快速开始-b微信小程序窗口模式)
- [快速开始 C：发布到公网（固定子域）](#快速开始-c发布到公网固定子域)
- [访问密码与安全](#访问密码与安全)
- [配置参考](#配置参考)
- [运行时数据与 API](#运行时数据与-api)
- [校准你的场景](#校准你的场景)
- [示例配置](#示例配置)
- [目录结构](#目录结构)
- [测试与 CI](#测试与-ci)
- [已知限制](#已知限制)
- [许可证](#许可证)
- [English summary](#english-summary)

---

## 核心特性

- **两种采集源，同一套服务端**
  - `window`：Win32 `PrintWindow` 抓取指定进程/标题的顶层窗口（含最小化恢复），适用于无缓存可读的小程序 canvas。
  - `image_dir`：轮询目录中最新的二维码图片（按 mtime），适用于会写缓存图片的应用。
- **二维码保真**：优先直接裁切屏幕帧中正在显示的二维码（保留原模块/掩码图案），裁切异常时才用 `qrcode` 按同一载荷兜底重绘；自检失败不拒绝新码。
- **动态码支持**：自动识别「静态载荷 + 10~14 位十六进制时间戳」后缀，按当前时间重新渲染。
- **密码门网页**：密码只在内存会话中保存（`Authorization: Bearer`）；刷新/重开页面需重新输入；显示实时二维码、预计剩余时间、当前码序与最近换码时间。
- **额度与事件（可选，依赖 OCR）**：以二维码为锚点读取界面上的数字（如余额/积分），连续两次一致且独立宽区域复核不反对时，记录「下降」事件；页面显示 总额度 / 当前已用 / 剩余 与全部历史记录（最新在上），重启后从 JSONL 恢复。
- **可开关的界面动作（窗口模式）**
  - 最小化自动恢复（`SW_SHOWNOACTIVATE`，不抢焦点）；
  - 页内 tab 往返（首页 → 目标 tab）触发 `onShow` 重新取码，**不使用**「最小化→恢复」这种会破坏小程序计时器的方式；
  - 点击界面上的数值刷新按钮并触发 OCR 加速窗口；
  - 连续解不到码时自动抬窗 + 点击目标 tab / tab 往返自救。
- **访问密码按自然日轮换**：每晚本地 00:00 切到密码文件的下一行；用尽锁定；追加新密码立即解锁；状态持久化、旧状态自动迁移。
- **固定子域公网入口（可选）**：内置 localtunnel 守护，只发布 `https://<subdomain>.loca.lt`；若服务端暂时给了随机名（旧会话未释放），杀掉重试，**链接不漂移**；公网 `/healthz` 连续失败自动重启隧道。`provider: "none"` 可完全关闭。
- **一键启停**：`python -m screenpass.workflow --config <profile> start|stop|restart|status`，基于 `psutil` 精确匹配本 profile 的本项目进程，不误杀其他程序。
- **完全配置驱动、默认脱敏**：品牌、文案、窗口标题、进程名、坐标比例、OCR 区域、颜色阈值、端口、token、子域、密码全部来自 profile；`runtime/`、`secrets/passwords.txt`、`config/*.local.json` 已被 `.gitignore` 排除。

---

## 适用场景

| 场景 | 采集模式 | 需要界面动作 | 需要 OCR 计数 | 参考 profile |
| --- | --- | --- | --- | --- |
| 微信小程序会员码 / 取币码（canvas，无缓存文件） | `window` | 是（按你的小程序校准） | 可选 | `config/wechat_member_qr.example.json` |
| 桌面客户端收款码 / 取件码 / 排队码 / 电子票 | `window` | 通常否（静态或自动轮换） | 否 | `config/desktop_payload_qr.example.json` |
| 应用会把二维码写到缓存目录/文件 | `image_dir` | 否 | 否 | `config/image_cache_relay.example.json`、`config/example.json` |
| 自己程序定期生成二维码 PNG 并希望网页可扫 | `image_dir` | 否 | 否 | 同上，配合 `examples/simulate_cache_feed.py` |
| 小程序码旁边有数值（余额/积分/次数）且希望统计 | `window` | 是 | 是 | `config/wechat_member_qr.example.json` |

> 三种示例 profile 只是**模板**：窗口标题、进程名、坐标、OCR 区域必须按你的应用校准，见[校准你的场景](#校准你的场景)。

---

## 架构

```
 ┌──────────────────────────────┐   PrintWindow    ┌──────────────────────────────┐
 │ 小程序 / 桌面应用窗口 (Win32) │ ───────────────▶ │                              │
 └──────────────────────────────┘                  │                              │
 ┌──────────────────────────────┐   glob newest    │      QrManager.capture       │
 │ 缓存图片目录 (*.png / *.jpg)  │ ───────────────▶ │  decode → parse_payload      │
 └──────────────────────────────┘                  │  crop / render → qr_latest   │
                                                   └──────────────┬───────────────┘
                                                                  │ (window 模式)
                          ┌───────────────────────────────────────┼─────────────────────────────┐
                          ▼                                       ▼                             ▼
              Tab 往返 / 刷新按钮点击                  RapidOCR 读数值(可选)          events.jsonl / .csv
              decode_failed 自救                       CounterTracker 两次一致+复核      历史恢复 + 额度统计
                                                                  │
                                                                  ▼
 ┌──────────────────────┐   HTTP /q/<token>/      ┌──────────────────────────────┐
 │ 浏览器 (手机/电脑)     │ ◀───────────────────── │ screenpass.server             │
 │ 密码门 → 实时码/额度   │   Bearer 会话            │ 密码轮换、限流、会话、/healthz │
 └──────────────────────┘                          └──────────────▲───────────────┘
                                                                  │ 转发 127.0.0.1:<port>
                                                   ┌──────────────┴───────────────┐
                                                   │ screenpass.tunnel (可选)      │
                                                   │ localtunnel 固定子域守护        │
                                                   └──────────────▲───────────────┘
                                                                  │
                                          https://<subdomain>.loca.lt/q/<token>/
```

---

## 环境要求

- **Windows 10 / 11 x64**（当前服务端模块在导入时绑定 Win32 API，窗口模式与 `image_dir` 模式均面向 Windows）
- **Python 3.10+**（CI 覆盖 3.11、3.12）
- **Node.js 18+**：仅当使用内置 localtunnel 公网隧道时需要
- 现代浏览器（Edge / Chrome / Safari）查看页面
- 可选：`rapidocr-onnxruntime`（仅额度/事件计数需要，单线程加载）

---

## 安装

```bat
git clone <your-repo-url> screenpass-relay
cd screenpass-relay

python -m venv .venv
.venv\Scripts\activate

:: 基础依赖（抓屏、解码、二维码重绘、进程管理）
pip install -r requirements.txt

:: 需要 OCR 计数时（会包含基础依赖）
pip install -r requirements-ocr.txt

:: 复制密码示例并改成你自己的密码（该文件已被 .gitignore 忽略）
copy secrets\passwords.example.txt secrets\passwords.txt

:: 仅当使用 localtunnel 公网入口时需要
npm install
```

> `secrets/passwords.example.txt` 里的 `1234` 只是占位示例；**发布到公网前务必修改**。

也可以不创建虚拟环境，直接用系统 Python 安装依赖。

---

## 快速开始 A：图片目录模式（自带 demo）

无需任何真实小程序或真实数据，用模拟二维码流体验完整链路：

```bat
:: 终端 1：每 5 秒往 runtime\inbox 写一张新二维码（example.invalid 的演示载荷）
python examples\simulate_cache_feed.py --out runtime\inbox --interval 5

:: 终端 2：启动（默认 profile 为 config\example.json，端口 8790，tunnel.provider=none）
python -m screenpass.workflow --config config\example.json start
```

1. 启动输出会给出本地入口：`http://127.0.0.1:8790/q/<token>/`（token 自动生成在 `runtime/state/token.txt`）。
2. 浏览器打开该地址，输入 `secrets/passwords.txt` 中的密码（按示例复制后为 `1234`）。
3. 页面显示实时二维码；终端 1 每次写入新码，页面约 1 秒内自动更新，码序 `#N` 递增。
4. 停止：

```bat
python -m screenpass.workflow --config config\example.json stop
```

不想后台运行也可以前台启动：`python -m screenpass.server --config config\example.json`（Ctrl+C 退出）。

---

## 快速开始 B：微信小程序窗口模式

1. 复制一份本地 profile（已被 `.gitignore` 忽略，不会误提交）：

   ```bat
   copy config\wechat_member_qr.example.json config\wechat_member_qr.local.json
   ```

2. 编辑 `config\wechat_member_qr.local.json`，至少修改：
   - `app.*`：名称、副标题、页面标题、二维码标题/提示、页脚、事件与历史文案、单位、`quota_total`、提示语 `notices`；
   - `capture.window_title_contains`：小程序窗口标题里的一段文字（示例为 `示例小程序`，必须换掉）；
   - `capture.process_exe`：小程序窗口所属进程名（桌面微信小程序通常为 `WeChatAppEx.exe`，以任务管理器「详细信息」为准，大小写不敏感）；
   - `auth.password_file`：默认 `./secrets/passwords.txt`，按需修改。
3. 安装 OCR 依赖（额度/事件功能需要）：`pip install -r requirements-ocr.txt`。
4. 在电脑端打开目标小程序并停留在二维码页面，然后启动：

   ```bat
   python -m screenpass.workflow --config config\wechat_member_qr.local.json start
   ```

5. 浏览器打开输出的本地入口，输入当日密码。日志 `runtime/logs/server.log` 会打印匹配到的窗口：`target window: hwnd=... title='...'`。
6. 如果窗口标题/进程、tab 坐标或 OCR 区域与你的小程序不一致，按 [docs/CALIBRATION.md](docs/CALIBRATION.md) 校准；示例中的坐标来自一个约 521×979 客户区的小程序窗口，**不能直接假定适用于其他窗口尺寸或 DPI**。

> 示例 profile 的 `app.*` 文案只是演示（“示例会员码”“币”等），请按你的场景改写；它们不包含任何真实品牌。

---

## 快速开始 C：发布到公网（固定子域）

1. 在你的本地 profile 中设置：

   ```json
   "tunnel": {
     "provider": "localtunnel",
     "subdomain": "your-unique-subdomain",
     "health_interval_s": 30,
     "health_fails_to_restart": 2,
     "release_wait_s": 15,
     "start_timeout_s": 30
   }
   ```

   把 `subdomain` 改成**你自己唯一的**名字（小写字母、数字、连字符；先到先得，且不要用占位值 `your-...`，否则守护会拒绝启动）。例如 `my-relay-7xk2`。

2. 安装 Node 依赖并启动：

   ```bat
   npm install
   python -m screenpass.workflow --config config\wechat_member_qr.local.json start
   ```

3. 守护会做：
   - 用 `--subdomain <你的子域>` 启动 localtunnel；
   - 只接受固定主机名，若服务端返回随机名则杀掉客户端、等待 `release_wait_s` 后重试，**不会把随机名写入** `runtime/state/public_url.json`；
   - 固定主机名公网 `/healthz` 检查通过后才发布入口：`https://<你的子域>.loca.lt/q/<token>/`；
   - 之后每 `health_interval_s` 秒检查公网 `/healthz`；客户端退出或连续 `health_fails_to_restart` 次失败 → 杀客户端 → 等待 → 重连同名子域。

4. **首次访问提示**：localtunnel 免费通道对真实浏览器（按客户端 IP，每 7 天）会显示一次 `Tunnel website ahead!` 页面。把页面显示的主机公网 IP 填入 `IP Address` 框并点 `Continue`，即可进入本站密码门。脚本/API 请求不会遇到此页。

5. **重连窗口**：localtunnel 服务端在客户端断开后约 30–60 秒才释放同名子域；期间守护每 15 秒重试，固定链接短暂 502 后自动恢复，**域名不变**。

> 免费 localtunnel 是尽力而为的服务。若要长期稳定，建议把服务放在你自己的反向代理/内网穿透之后（例如 frp、Cloudflare Tunnel、带 TLS 的反向代理），将 `tunnel.provider` 设为 `"none"`，自行把 `https://你的域名/q/<token>/` 指向本地 `server.host:server.port`。无论用哪种入口，都请保留**密码门 + 随机路径 token**，不要直接裸奔端口。

环境变量（可选）：

| 变量 | 作用 |
| --- | --- |
| `SCREENPASS_CONFIG` | 默认 profile 路径（`--config` 优先） |
| `SCREENPASS_HOST` / `SCREENPASS_PORT` | 覆盖 `server.host` / `server.port` |
| `SCREENPASS_TOKEN` | 覆盖路径 token（≥8 字符） |
| `SCREENPASS_PASSFILE` | 覆盖 `auth.password_file` |
| `SCREENPASS_NODE` | localtunnel 使用的 `node` 可执行文件（默认从 PATH 找） |
| `SCREENPASS_LT_RUNNER` | `localtunnel/bin/lt.js` 路径（默认项目下 `node_modules`） |

---

## 访问密码与安全

### 密码文件与轮换

- 文件路径：`auth.password_file`（默认 `./secrets/passwords.txt`，相对路径按**项目根目录**解析；`secrets/passwords.txt` 被 git 忽略，只有 `passwords.example.txt` 入库）。
- 每行一个纯数字密码；长度由 `auth.password_length` 决定（默认 4）。空行、`#` 注释行忽略；行内可带注释（会提取独立的一组数字）。支持 UTF-8（含 BOM）、GB18030、UTF-16 自动识别。
- **按自然日轮换**：从第一条开始，每个本地自然日使用一行；**每晚 00:00** 自动切到下一条。
  - 新装/无状态文件：第一条当日生效，至次日 00:00。
  - 列表用尽：进入锁定，登录返回 `423 expired`。
  - 用尽后在文件末尾追加新密码并保存：下一条**立即生效**并持续到当天结束，之后每晚 00:00 继续按顺序切换。
  - 一次追加多条：后续每天 00:00 依次切换；若中途跨过多天，会按经过天数顺序推进，不足则锁定。
  - 状态持久化在 `runtime/state/password_state.json`（`index`、`day`、`activated_at_ms`、`locked`、`updated_at`）；兼容旧版仅含 `activated_at_ms` 的状态并迁移为自然日；重启不丢失。
- 文件修改实时生效（按 mtime 与内容变化重载），无需重启服务。

### 会话

- 登录成功返回随机 `sid`（`secrets.token_urlsafe(24)`），页面仅保存在 JS 内存中；所有 `/api/*` 需 `Authorization: Bearer <sid>`。
- 会话有效期 = `min(auth.session_ttl_h 小时, 距下一个 00:00 的剩余时间)`；密码轮换（`epoch` 变化）会立即使旧会话失效。
- 刷新/重开页面即回到密码门（不写 cookie/localStorage）。
- 登录失败限流：`auth.fail_window_min` 分钟内失败 `auth.max_failures` 次 → 封禁 `auth.block_min` 分钟（返回 429 + `Retry-After`）；错误响应延迟 `auth.error_delay_ms`。

### 路径 token 与入口

- 所有页面与 API 都在 `/q/<token>/` 下；`/healthz` 无鉴权但只暴露 `{ok, service, synced, gate}`。
- `server.path_token` 为 `"auto"` 时，首次启动生成 `secrets.token_urlsafe(9)` 并写入 `runtime/state/token.txt`；也可填固定值（≥8 字符）或通过 `SCREENPASS_TOKEN` 指定。
- 公网链接包含 token，请像对待密码一样保管；不要提交 `runtime/`。
- 页面响应带 CSP、`X-Frame-Options: DENY`、`no-store` 等安全头；品牌文案由服务端 HTML 转义后注入。

### 仓库脱敏

- 仓库内**没有**真实门店名、真实 URL/子域、token、密码、二维码载荷、取币/事件记录、截图或本机用户名路径；`docs/preview.png` 是用模拟数据现场生成的演示截图。
- `runtime/`、`secrets/passwords.txt`、`secrets/*.txt`（除示例）、`config/*.local.json`、`config/my_*.json`、`.env*`、`node_modules/`、`__pycache__/` 均已忽略。
- 发布前可运行仓库自检（见[测试与 CI](#测试与-ci)）确认没有把运行数据带入提交。

---

## 配置参考

配置为 `config/*.json`，所有键都有默认值（见 `screenpass/config.py` 的 `DEFAULTS`），profile 只需覆盖需要的项。相对路径按项目根目录解析，不依赖当前工作目录。`--config` 未指定时使用 `SCREENPASS_CONFIG`，否则 `config/example.json`。

### `app` — 页面文案与展示

| 键 | 说明 |
| --- | --- |
| `name` / `brand_initial` / `subtitle` / `page_title` | 页面品牌名、圆形 Logo 字、副标题、`<title>` |
| `qr_title` / `qr_hint` / `footer` | 二维码卡片标题、提示语、页脚 |
| `event_label` / `event_empty` / `event_confirmed` | 「本次变动」标题、无事件文案、确认后缀 |
| `history_title` / `history_empty` | 历史记录标题、空列表文案 |
| `unit` | 单位（币 / 点 / 积分…），同时用于事件与额度 |
| `quota_total` | 总额度；`> 0` 才显示额度三格；`0` 表示不启用 |
| `show_events` | 是否显示事件卡（同时要求 `counter.enabled=true`） |
| `gate_title` / `gate_hint` / `gate_button` / `gate_foot` | 密码门文案 |
| `notices` | 字符串数组，渲染在二维码卡片下方（HTML 转义，`<br>` 分隔） |

### `capture` — 采集

| 键 | 说明 |
| --- | --- |
| `mode` | `"window"` 或 `"image_dir"` |
| `window_title_contains` | 窗口标题需包含的片段（window 模式） |
| `process_exe` | 目标进程可执行文件名（window 模式，大小写不敏感） |
| `interval_active_s` / `interval_idle_s` | 有网页访问或刚换码时 / 无访问时的抓取间隔（秒） |
| `viewer_active_window_s` | 一次 API 请求后视为「有访问」的窗口（秒） |
| `on_demand_max_age_s` | API 触发按需抓取的最小间隔（秒） |
| `ok_grace_ms` | 最近一次成功解码后仍视为 `ok` 的宽限（毫秒） |
| `title_refresh_every_s` / `fast_window_s` | 窗口句柄重查间隔 / 换码后快速抓取窗口（秒） |
| `image_dir.directory` | 图片目录（image_dir 模式） |
| `image_dir.pattern` | glob 模式，默认 `*.png`（可 `*.jpg` / `*.bmp` 等） |
| `image_dir.min_interval_s` | image_dir 模式最小抓取/按需间隔（秒） |

### `code` — 二维码解析与重绘

| 键 | 说明 |
| --- | --- |
| `dynamic_suffix_auto` | 是否自动识别动态时间戳后缀 |
| `dynamic_tolerance_ms` | 后缀时间与当前时间的容差（毫秒，默认 4000） |
| `fallback_expire_ms` | 页面倒计时与过期刷新判定的基准有效期（默认 120000；生产经验是固定 120s 优于自适应放大） |
| `render_box_size` / `render_border` | 兜底重绘的模块像素 / 静区模块数 |
| `crop_pad` / `crop_margin` | 裁切二维码时的外扩留白像素 / 紧边额外像素 |

### `actions` — 窗口界面动作（仅 window 模式，均可关闭）

| 键 | 说明 |
| --- | --- |
| `restore_minimized` | 窗口最小化时用 `SW_SHOWNOACTIVATE` 恢复（不抢焦点） |
| `tab_refresh.enabled` | 是否启用「首页 tab → 目标 tab」往返刷新 |
| `tab_refresh.home_tab` | 首页 tab 坐标占客户区比例 `[x, y]`（0~1） |
| `tab_refresh.target_tab` | 二维码页 tab 坐标占客户区比例 `[x, y]` |
| `tab_refresh.wait_s` | 两次点击间隔（秒） |
| `tab_refresh.trigger_stale_s` | 同码超过多少秒未变时触发 tab 往返（实际阈值取它与 `1.35 × fallback_expire_ms` 的较大值） |
| `tab_refresh.retry_after_s` | 两次超时刷新之间最小间隔（秒） |
| `value_refresh.enabled` | 是否在换码后点击「刷新数值」按钮 |
| `value_refresh.button_rel_qr` | 按钮相对二维码包围框的偏移 `[dx/qrW, dy/qrH]` |
| `value_refresh.second_click_s` | 第二次补点延迟（秒） |
| `value_refresh.ocr_boost_s` | 换码/点击后 OCR 加速窗口（秒） |
| `decode_recovery.enabled` | 连续解不到码时是否自动自救 |
| `decode_recovery.after_failures` / `interval_s` | 连续失败多少次后触发 / 两次自救最小间隔（秒） |

> 自救动作交替执行：「抬窗 + 点目标 tab」与「首页→目标 tab 往返」；`tab_refresh.enabled=false` 时只抬窗不点击。
> 注意：服务端**不再使用**「最小化→恢复」强制刷新——在原始场景中它破坏了小程序计时器并导致窗口停在没有二维码的页面。`tab` 往返是更安全的刷新方式；若你的应用不是 tab 结构，请关闭 `tab_refresh` 并依赖应用自身的自动换码。

### `counter` — OCR 数值计数（可选）

| 键 | 说明 |
| --- | --- |
| `enabled` | 是否启用（关闭时不加载 OCR、不读数值、不写事件；历史仍可加载用于展示） |
| `ocr_min_interval_s` / `ocr_periodic_interval_s` | OCR 最小间隔 / 非加速期兜底间隔（秒） |
| `region.center_rel_qr` | 窄读区域中心相对二维码 `[dx/qrW, dy/qrH]`（`dx` 为相对二维码左上角） |
| `region.half_width_rel_qr` / `half_height_rel_qr` | 窄读区域半宽 / 半高（相对二维码宽高） |
| `wide_region.x0_rel_qr` / `x1_rel_qr` / `y0_rel_qr` / `y1_rel_qr` | 独立复核用的宽区域（相对二维码包围框） |
| `blue_filter.b_minus_r_gt` / `b_gt` / `b_minus_g_gt` | 数值文字颜色掩码（BGR 空间）；默认适配蓝色数字，其他颜色请调整或放宽 |
| `margin_px` / `scale` | 掩码外扩像素 / 放大倍数 |
| `min_score` | OCR 置信度阈值（默认 0.80） |
| `records_prefix` | 事件文件名前缀（默认 `events` → `events.jsonl` / `events.csv`） |

### `auth` / `server` / `tunnel`

| 键 | 说明 |
| --- | --- |
| `auth.password_file` | 密码文件路径（默认 `./secrets/passwords.txt`） |
| `auth.fail_window_min` / `max_failures` / `block_min` | 限流窗口 / 次数 / 封禁时长（分钟） |
| `auth.session_ttl_h` | 会话最长小时数（默认 12；实际还受当日 00:00 密码轮换限制） |
| `auth.error_delay_ms` | 登录失败延迟（毫秒） |
| `auth.password_length` | 每行密码位数（默认 4，至少 4） |
| `server.host` / `server.port` | 本地监听地址 / 端口（默认 `127.0.0.1:8791`） |
| `server.path_token` | `"auto"` 或固定 token（≥8 字符） |
| `server.page_template` | 页面模板路径（默认 `./web/page.html`） |
| `tunnel.provider` | `"none"`（不启动公网隧道）或 `"localtunnel"` |
| `tunnel.subdomain` | localtunnel 固定子域（必填真实唯一值；占位值会导致守护退出） |
| `tunnel.health_interval_s` / `health_fails_to_restart` | 公网健康检查间隔 / 连续失败阈值 |
| `tunnel.release_wait_s` / `start_timeout_s` | 子域释放等待 / 启动拿到 URL 的超时（秒） |

---

## 运行时数据与 API

### `runtime/` 布局（不提交）

```
runtime/
├─ inbox/                      # image_dir 默认目录（示例）
├─ state/
│  ├─ qr_latest.png            # 当前二维码缓存（裁切或重绘）
│  ├─ window_latest.jpg        # 最近一次成功抓取的原始帧（排查用）
│  ├─ history.log              # 换码历史
│  ├─ token.txt                # path_token=auto 时自动生成
│  ├─ password_state.json      # 密码轮换状态
│  ├─ server.pid / tunnel.pid / tunnel_child.pid
│  ├─ events.jsonl / events.csv # 事件记录（counter 开启时）
│  ├─ counter_anomalies.log    # 预留
│  └─ public_url.json          # 隧道发布的 {base, entry, updated_at}
└─ logs/
   ├─ server.log               # 服务详细日志
   ├─ server_stdout.log        # workflow 启动的 stdout/stderr
   ├─ tunnel.log               # 隧道守护日志
   └─ tunnel_stdout.log
```

### HTTP 接口（都在 `/q/<token>/` 下）

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/q/<token>/` | 否（返回密码门页面） | 模板渲染后的 HTML |
| POST | `/q/<token>/api/login` | 否 | JSON `{"password":"..."}` → `{ok, sid, expires_in_ms}`；错误 401；锁定/失效 423；限流 429 |
| GET | `/q/<token>/api/status` | Bearer | 状态；同时触发按需抓取 |
| GET | `/q/<token>/api/qr.png` | Bearer | 当前二维码 PNG（`image/png`，`no-store`） |
| GET | `/q/<token>/api/withdrawals` 或 `/api/events` | Bearer | 事件快照：`{ok,count,total,quota_total,quota_used,quota_remaining,records,events}`；`records` 最新在前 |
| GET | `/healthz` | 否 | `{ok:true, service:"screenpass", synced, gate:"password"}` |

`/api/status` 主要字段：

- 健康与码：`ok`、`error_code`、`version`、`mode`（`static`/`dynamic`）、`dynamic`、`expire_ms`、`remaining_ms`、`first_seen_ms`、`last_change_ms`、`change_time_text`、`server_now_ms`、`last_decode_age_ms`、`code_id`、`source`（`window`/`image_dir`）、`window_title`。
- 计数与诊断：`consecutive_failures`、`captures_total`、`changes_total`、`stale_raises_total`、`restores_total`、`balance_refresh_clicks`、`ocr_enabled`、`counter_enabled`。
- 事件与额度：`balance`（最近稳定读数）、`events_count`/`events_total`、`last_event`、`quota_total`/`quota_used`/`quota_remaining`。
- 兼容别名：`withdrawals_count`、`withdrawals_total`、`last_withdrawal`、`store`、`app_name`。

事件字段（`events.jsonl` 每行一个）：`event: "change"`、`id`、`time`（事件时间；若换码发生在 8 秒内则用换码时间）、`amount`（下降量）、`balance_before`、`balance_after`、`qr_version`、`qr_refresh_time`、`detected_at`、`ts_ms`、`verified`（独立复核 `true`/`false`/`null`）、`ocr_score`。`events.csv` 使用通用表头：`序号,事件时间,变动数量,变动前数值,变动后数值,关联码序号,换码时间,记录时间,数值复核`。

额度：`quota_used = Σ amount`，`quota_remaining = max(0, quota_total - quota_used)`；服务重启时从 `events.jsonl` 恢复 `count/total` 与最近记录。

---

## 校准你的场景

完整步骤见 [docs/CALIBRATION.md](docs/CALIBRATION.md)，新增 profile 的清单见 [docs/ADD_NEW_SCENARIO.md](docs/ADD_NEW_SCENARIO.md)。核心原则：

1. **窗口匹配**：先用任务管理器确认进程名；把窗口标题里稳定的一段写入 `capture.window_title_contains`。启动后看 `runtime/logs/server.log` 的 `target window: hwnd=... title='...'`。找不到窗口会看到 `capture issue: window_not_found`。
2. **能否抓到画面**：看 `runtime/state/window_latest.jpg`。若全黑，说明该窗口的渲染方式不被 `PrintWindow` 支持（DRM 保护、部分 GPU 合成）；可改用 `image_dir` 模式，或在你的环境里用采集卡/截图方案替换采集层。
3. **tab 坐标**：`tab_refresh.home_tab` 与 `target_tab` 是**相对窗口客户区**的比例坐标。用截图工具量出点击中心 `(x, y)`，除以客户区宽高即得。坐标必须按你的窗口尺寸/DPI 重新测量。
4. **数值刷新按钮**：`value_refresh.button_rel_qr` 相对二维码包围框：`dx/qrW`、`dy/qrH`。不点它时，数值可能只在应用自身刷新时更新；不需要就设为 `enabled:false`。
5. **OCR 区域**：`counter.region`（窄读）与 `wide_region`（独立复核）都以二维码包围框为锚点，单位是二维码宽/高的比例；先用 `window_latest.jpg` 观察数字位置再微调。颜色过滤默认针对蓝色数字，其他颜色调整 `blue_filter` 或放宽（例如把 `b_minus_r_gt`、`b_minus_g_gt` 调小或设为负值以包含灰黑文字）。
6. **验证**：`/api/status` 的 `balance` 出现 `counter baseline: N` 日志后说明 OCR 正常；触发一次数值变化后应看到 `counter event recorded: #1 amount=...`；页面额度与历史同步更新。

> **快速判断适配是否成功**：`runtime/logs/server.log` 中出现 `QR updated: version=...` 且 `/api/status` 的 `ok=true`、`version` 随应用换码递增、`last_decode_age_ms` 保持在较小值。

---

## 示例配置

| 文件 | 模式 | 说明 |
| --- | --- | --- |
| `config/example.json` | `image_dir` | 默认 profile，端口 8790，`tunnel.provider=none`，配合 `examples/simulate_cache_feed.py` 开箱即用 |
| `config/image_cache_relay.example.json` | `image_dir` | 图片缓存目录转发的完整模板，端口 8790 |
| `config/wechat_member_qr.example.json` | `window` | 微信小程序类（canvas，无缓存）模板：OCR 计数、额度 400、tab/刷新/自救动作均开启；标题/进程/坐标需校准 |
| `config/desktop_payload_qr.example.json` | `window` | 桌面客户端二维码模板（收款码/取件码/排队码类），不启用 OCR 与界面动作，端口 8792 |
| `secrets/passwords.example.txt` | — | 仅含占位 `1234`，复制为 `secrets/passwords.txt` 后修改 |

---

## 目录结构

```
screenpass-relay/
├─ screenpass/
│  ├─ __init__.py
│  ├─ config.py            # DEFAULTS、deep_merge、路径解析、load_config
│  ├─ server.py            # 采集(窗口/图片目录)、QR、OCR 计数、密码/会话、HTTP 服务
│  ├─ tunnel.py            # localtunnel 固定子域守护（provider=none 可关）
│  └─ workflow.py          # start / stop / restart / status（psutil 精确匹配本 profile）
├─ web/page.html           # 页面模板（{{PLACEHOLDER}} + 注入 APP_JSON）
├─ config/                 # 示例 profile
├─ secrets/passwords.example.txt
├─ examples/simulate_cache_feed.py
├─ scripts/start.bat|stop.bat|status.bat
├─ tests/test_core.py      # 18 项 unittest（含 image_dir 端到端）
├─ docs/
│  ├─ preview.png          # 模拟数据演示截图
│  ├─ CALIBRATION.md       # 校准指南
│  └─ ADD_NEW_SCENARIO.md  # 新增场景清单
├─ .github/workflows/ci.yml
├─ requirements.txt / requirements-ocr.txt
├─ package.json            # localtunnel@2.0.2（仅公网入口需要）
├─ .gitignore / LICENSE / README.md
```

---

## 测试与 CI

```bat
python -m compileall -q screenpass tests examples
python -m unittest discover -s tests -v
```

当前 18 项测试覆盖：

- 配置深合并、示例 profile 路径解析；
- 密码自然日轮换（跨日、推进、用尽锁定、追加解锁、旧状态迁移、持久化、文件热更新）；
- `CounterTracker`（任意下降量入账、独立复核否决、增加不记录、历史恢复、倒序快照、额度计算）；
- 二维码渲染/校验往返、动态后缀解析、合成帧裁切自检；
- 页面模板占位符全部替换、HTML 转义、注入配置解析；
- **image_dir 端到端**：临时目录起真实子进程 → `/healthz` → 登录 → 首码解码 → 鉴权 401 → `/api/qr.png` 可解码 → 写入新码 → 版本递增并解出新载荷。

CI：`.github/workflows/ci.yml` 在 `windows-latest` 上以 Python 3.11 / 3.12 运行字节编译与全部测试。

本地浏览器冒烟（可选，需安装 Playwright 与 Edge/Chrome）：使用 demo 配置验证了 登录门 → 实时二维码 → 倒计时 → 额度 400/30/370 → 两条历史（#2→#1）→ 错误密码提示 → 错误路径 404，页面无 JS 错误、无控制台错误。

发布前自检建议：

```bat
git status --short
git ls-files runtime secrets config
```

应只看到 `secrets/passwords.example.txt` 与 `config/*.example.json` / `config/example.json`，**不包含** `runtime/`、`secrets/passwords.txt`、`config/*.local.json`、`node_modules/`。

---

## 已知限制

- **Windows 专用**：服务端在导入时绑定 `user32/gdi32/kernel32`（Win32）。尚未适配 macOS/Linux；如需在 Linux 上仅跑 `image_dir` 模式，需要给 Win32 绑定加平台护栏。
- **窗口抓取依赖 `PrintWindow`**：对 GPU 合成/DRM/部分 Electron 与自定义绘制窗口可能得到黑帧或旧帧；先检查 `window_latest.jpg`。
- **坐标与区域是校准值**：示例里的 tab、刷新按钮、OCR 区域来自某个具体小程序窗口；不同 DPI、窗口大小、页面改版都会失效，需按文档重测。动作是固定比例坐标，不是图像识别。
- **OCR 计数不是强一致**：连续两次读数一致 + 宽区域独立复核可降低误记，但不能杜绝（如数字被遮挡、字体/颜色变化、快速连续变化）。`quota_*` 是观测汇总，不是账本。
- **动态码启发式**：仅识别 10~14 位十六进制、值约为 `当前毫秒时间 × 100` 的后缀；其他格式请关闭 `dynamic_suffix_auto` 或按需扩展 `parse_payload`。
- **localtunnel 免费服务**：有首次访问 IP 确认页、子域释放延迟（约 1 分钟）、偶发不稳定；长期使用请自建入口并把 `provider` 设为 `none`。
- **模板与示例**：`web/page.html` 是单页原生 JS；文案/单位/额度完全由 profile 注入。页面展示的是最新一张二维码，不保留历史二维码图。
- **OCR 为可选依赖**：未安装 `rapidocr-onnxruntime` 或加载失败时服务照常运行，`/api/status` 的 `ocr_enabled=false`，不会生成新事件，但历史事件与额度仍可显示。
- **仅转发你有权访问的内容**：本项目不绕过任何访问控制、不破解应用、不替代官方接口；请只用于本人已授权设备与数据，并遵守所用在线服务的条款。

---

## 发布到 GitHub

本仓库已初始化 Git 并推送到 GitHub（`https://github.com/ChistXiao/screenpass-relay`）。若你基于本模板创建自己的仓库，发布前请确认 `git status` 里没有运行数据或真实配置：

```bat
git init
git add .
git status --short          :: 应只包含源码、示例配置、文档、测试与 .github
git commit -m "Initial public release of ScreenPass Relay"
```

然后在 GitHub 新建空仓库，添加远端并推送：

```bat
git branch -M main
git remote add origin https://github.com/<your-account>/screenpass-relay.git
git push -u origin main
```

推送前确认以下内容**不在**提交里：`runtime/`、`secrets/passwords.txt`、任何 `config/*.local.json` / `config/my_*.json`、`node_modules/`、`.env*`、`__pycache__/`、真实截图/日志/二维码。

---

## 许可证

[MIT](LICENSE) © 2026 ChistXiao and ScreenPass Relay contributors

---

## English summary

**ScreenPass Relay** relays a QR code that only exists on screen (e.g. a WeChat mini-program canvas with no readable cache file) to a password-gated web page. It captures either a configured desktop window via Win32 `PrintWindow` or the newest image in a cache directory, decodes/re-encodes the QR, optionally OCRs a numeric value (balance/credits) and records confirmed decreases against a quota, and serves a small responsive page plus JSON API. Passwords rotate at local midnight; sessions live in memory; an optional localtunnel supervisor keeps a fixed `https://<subdomain>.loca.lt` entry. Everything — branding, copy, window selectors, click coordinates, OCR regions, ports, tokens and subdomains — comes from a JSON profile; the repo ships only generic example profiles and simulated demo data. Windows 10/11 + Python 3.10+ (Node 18+ only for the built-in tunnel). Run `python -m unittest discover -s tests -v` for the 18-test suite (including a real `image_dir` end-to-end case). Licensed under MIT.
