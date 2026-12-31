# 校准指南（CALIBRATION）

目标：把示例 profile 调整到你的应用上，使 `runtime/logs/server.log` 稳定出现 `QR updated: version=...`，必要时让 OCR 读数与事件记录正确。

> 约定：以下命令都在项目根目录执行；`config\my.local.json` 是你从示例复制出来的**本地 profile**（已被 `.gitignore` 忽略）。把示例里的窗口标题/进程/文案换成你的真实值，不要提交到 git。

## 0. 先明确你的采集方式

| 你的应用 | 用哪种模式 |
| --- | --- |
| 二维码只在屏幕画布上显示，磁盘没有缓存（微信小程序会员码/付款码等） | `capture.mode = "window"` |
| 应用会把二维码写成图片（缓存目录 / 导出文件 / 自己程序生成） | `capture.mode = "image_dir"` |
| 桌面客户端窗口，二维码自动轮换或静态展示 | `capture.mode = "window"`，通常关闭全部 `actions` 与 `counter` |

## 1. 窗口匹配（window 模式）

1. 打开目标程序并停留在二维码页面。
2. 任务管理器 →「详细信息」→ 找到该窗口所属进程的可执行文件名（例如 `YourApp.exe`），填入 `capture.process_exe`（大小写不敏感）。
3. 选取窗口标题中稳定的一段文字（不要选会变化的状态/数字），填入 `capture.window_title_contains`。
4. 验证是否能匹配到窗口：

```bat
python -c "from screenpass import server as S; print(S.find_target_window())" --config config\my.local.json
```

输出 `(hwnd, title)` 即匹配成功；输出 `None` 表示没找到（检查进程名/标题，或窗口是否可见）。

> `find_target_window()` 只枚举**可见**的顶层窗口；最小化窗口仍算可见，可以被恢复。若找不到，日志会反复出现 `capture issue: window_not_found`。
> 如果标题包含关系匹配到多个窗口，会优先取标题包含 `window_title_contains` 的窗口；否则回退到该进程的任意其他顶层窗口（排除主微信窗口）。建议让 `window_title_contains` 足够具体。

5. 验证能否抓到画面并解码：

```bat
python -c "from screenpass import server as S; import cv2; w=S.find_target_window(); hwnd=w[0] if w else None; a=S.grab_window(hwnd) if hwnd else None; print('frame', None if a is None else a.shape); cv2.imwrite('runtime/state/calib_window.png', a) if a is not None else None" --config config\my.local.json
```

打开 `runtime/state/calib_window.png`：应该是完整的窗口画面。若全黑 / 纯色，说明该窗口的渲染方式无法被 `PrintWindow` 抓取（DRM、部分 GPU 合成、某些 Electron 设置），可尝试：

- 让应用关闭硬件加速后重试；
- 改用 `image_dir` 模式（如果应用能导出缓存图片）；
- 或在 `screenpass/server.py` 的采集层替换为你的截图方案（保持 `capture_once` 返回 `arr` 与二维码 `pts` 的契约）。

> 运行服务时它也会把最近一次成功抓取的原始帧写到 `runtime/state/window_latest.jpg`，可直接用于排查。

## 2. 拿到二维码包围框（用于计算所有相对坐标）

保存窗口帧后，解码并打印二维码包围框与客户区尺寸：

```bat
python -c "from screenpass import server as S; import cv2, numpy as np, ctypes; w=S.find_target_window(); hwnd=w[0]; a=S.grab_window(hwnd); cv2.imwrite('runtime/state/calib_window.png', a); m=S.QrManager(); data,pts=m._decode(a); p=np.asarray(pts).reshape(-1,2); x0,y0=p.min(axis=0); x1,y1=p.max(axis=0); cr=S.wt.RECT(); S.user32.GetClientRect(hwnd, ctypes.byref(cr)); print('decoded', bool(data), 'len', len(data or '')); print('bbox_x0_y0_x1_y1', x0, y0, x1, y1, 'qrW', x1-x0, 'qrH', y1-y0); print('client', cr.right, cr.bottom)" --config config\my.local.json
```

记下：

- `bbox_x0_y0_x1_y1`、`qrW`、`qrH`（以窗口帧左上角为原点，**包含标题栏**）；
- `client`：客户区宽高（**不含**标题栏与边框）。

> 注意 `QrManager()` 在 window 模式且 `counter.enabled=true` 时会初始化 OCR（首次约数秒）。仅做坐标校准时可临时用 `counter.enabled=false` 的 profile。

## 3. 校准界面动作（按需）

### 3.1 最小化恢复

`actions.restore_minimized = true` 时，窗口最小化后会用 `SW_SHOWNOACTIVATE` 恢复（不抢焦点）。若你的程序不需要（或恢复会改变页面状态），设为 `false`。

### 3.2 tab 往返刷新（`tab_refresh`）

用于「二维码只在 onShow 时重新拉取」的小程序页面。动作是：点底部/侧边的**首页 tab** → 等待 `wait_s` → 点**二维码页 tab**。坐标是**相对客户区**的比例：

```
home_tab   = [ click_x_in_client / client_w , click_y_in_client / client_h ]
target_tab = [ click_x_in_client / client_w , click_y_in_client / client_h ]
```

测量方法：在应用运行时对**客户区**截图（或从整窗截图里去掉标题栏/边框），量出两个 tab 点击中心的像素坐标，再除以 `client` 宽高。示例值 `[0.176, 0.956]`、`[0.503, 0.928]` 来自一个约 521×979 客户区的小程序窗口，**不要直接套用到其他窗口尺寸或 DPI**。

- 如果页面不是 tab 结构（桌面客户端、单页应用）：设 `tab_refresh.enabled = false`。此时启动不再强制切页，超时不再触发 tab 往返；`decode_recovery` 在失败时只会抬窗。
- `trigger_stale_s` 与 `fallback_expire_ms`：同码超过 `max(trigger_stale_s, 1.35 × fallback_expire_ms/1000)` 秒仍未变化时，执行一次 tab 往返；两次之间至少间隔 `retry_after_s` 秒。
- 原始项目经验：**不要用「最小化→恢复」强制刷新**。实测那会破坏小程序自身计时器（自然换码停止、甚至停在无二维码页面）。本项目已移除该做法；若你的应用确实需要不同的刷新方式，请改 `screenpass/server.py` 中 `QrManager` 的动作函数，而不是恢复最小化 bounce。

验证：日志出现 `tab click: home at client (x,y)` / `tab click: target at client (x,y)`，随后 1–3 秒内出现 `QR updated: version=...`。长期 `stale_raises_total` 增长而不换码，说明坐标不对或该页面不响应合成点击（`PostMessage`）。可先手动用同样坐标点击确认；若应用不响应 `PostMessage`，需要改用真实输入方案（这超出本项目默认实现）。

### 3.3 数值刷新按钮（`value_refresh`）

用于「换码后屏幕数值不自动更新，需要点一下页面上的刷新/更新按钮」的场景。`button_rel_qr` 是按钮中心**相对二维码包围框**的偏移，以二维码宽/高为单位，原点为二维码左上角：

```
button_rel_qr = [ (button_x - bbox_x0) / qrW , (button_y - bbox_y0) / qrH ]
```

其中按钮坐标在**与二维码相同的窗口帧坐标系**里测量（都含标题栏即可，比例不变）。

- 触发时机：每次检测到新码后 0.35 秒点一次，`second_click_s` 秒后再补点一次；同时把 OCR 加速窗口延长 `ocr_boost_s` 秒。
- 不需要就设 `value_refresh.enabled = false`（例如静态码、应用自己会刷新数值）。

### 3.4 解码失败自救（`decode_recovery`）

连续 `after_failures` 次 `decode_failed`（且距上次自救 ≥ `interval_s` 秒）时，抬窗并交替执行：点目标 tab / tab 往返。适用于窗口被切到别的页面（首页、弹窗）导致画面里没有二维码。对于没有 tab 的应用建议关闭；或确保 `tab_refresh.enabled=false` 时只抬窗。

## 4. 校准 OCR 数值读取（`counter`，可选）

前提：安装 `pip install -r requirements-ocr.txt`（RapidOCR，单线程）。仅 window 模式启用；`counter.enabled=true` 且 `image_dir` 模式下不会加载 OCR。

读的就是二维码旁边某个**纯数字**字段（余额、积分、次数…）。默认实现假设：

- 数值位于二维码下方；
- 文字为蓝色（BGR 过滤：`B-R > 45`、`B > 120`、`B-G > 15`）。

### 4.1 区域

- 窄读区域 `region`：中心相对二维码左上角 `center_rel_qr = [dx/qrW, dy/qrH]`，半宽/半高 `half_width_rel_qr`、`half_height_rel_qr`（相对 qrW/qrH）。
  - 例：二维码左上角在 `(x0, y0)`，`center_rel_qr=[-0.45, 2.115]`、`half_width_rel_qr=0.35`、`half_height_rel_qr=0.155` 对应窗口帧中 `x∈[x0-0.80·qrW, x0-0.10·qrW]`、`y∈[y0+1.96·qrH, y0+2.27·qrH]`。
- 复核宽区域 `wide_region`：`x0_rel_qr/x1_rel_qr` 相对二维码左边，`y0_rel_qr/y1_rel_qr` 相对二维码上边；用于在更宽范围内重新检测+识别，独立核对窄读结果。
- 把 `runtime/state/window_latest.jpg` 里对应区域裁出来看是否正好框住数字；框太小/偏了会读不到或读错位。

### 4.2 颜色与阈值

- 若数值不是蓝色：调整 `blue_filter`，把 `b_minus_r_gt`、`b_gt`、`b_minus_g_gt` 放宽（例如 `-40, 60, -40` 可包含多数灰黑文字；具体以你的画面为准）。
- `min_score`：OCR 置信度阈值，默认 0.80。字体小/压缩严重时可适当降低（如 0.65），但误读风险上升。
- `margin_px`：掩码外扩像素；`scale`：识别前放大倍数（默认 2）。

### 4.3 记录规则（了解即可）

1. 连续两次 OCR 读数相同才成为一个候选；候选与上次稳定值不同才进入判定。
2. 首次稳定值只作为基线（日志 `counter baseline: N`），不记录事件。
3. 候选小于基线时（下降 ≥1）才记录事件；增加不记录（日志 `counter increased ...`）。
4. 记录前调用独立复核（宽区域 detect+recognize）：复核值不同（`False`）则**不入账**，继续观察；复核读不到（`None`）不阻止记录。
5. 事件写入 `<records_prefix>.jsonl` 与 `.csv`；服务重启后从 JSONL 恢复 `count/total` 与最近记录；`quota_*` 由事件汇总得出。

对应日志：

- `counter baseline: N` — OCR 正常，已建立基线；
- `counter change to N not committed: independent OCR disagreed` — 复核不一致，未入账；
- `counter event recorded: #id amount=... before=... after=...` — 已记录事件；
- `RapidOCR init failed (...); counter tracking disabled` — OCR 依赖缺失/加载失败（服务仍可运行）。

### 4.4 页面文案与额度

- `app.unit`：单位（“币”“点”“积分”…）。
- `app.quota_total`：总额度；`> 0` 才显示三格；`0` 隐藏。
- `app.show_events` 与 `counter.enabled` 同时为真才显示事件卡（本次变动 + 历史记录）。
- `app.event_label`、`app.history_title`、`app.event_confirmed`、`app.event_empty`、`app.history_empty`、`app.quota_*_label` 目前额度三格的“总额度/当前已用/剩余”是页面内置通用文案；如需改字可编辑 `web/page.html`（保留 `{{...}}` 占位符与 `id`）。

## 5. 校准 `image_dir` 模式

- `capture.image_dir.directory`：应用写缓存图片的目录（相对项目根或绝对路径）。
- `capture.image_dir.pattern`：默认 `*.png`；也可 `*.jpg`、`*.jpeg`、`*.bmp` 或更具体的模式。
- `capture.image_dir.min_interval_s`：最小抓取间隔；`interval_active_s`/`interval_idle_s` 决定后台循环周期。
- 读取逻辑：每次取目录里 **mtime 最新**的匹配文件，`cv2.imdecode` 后解码二维码；解不到会保持上一版并记录 `decode_failed`。
- 应用写文件应尽量原子（写临时文件再重命名），避免读到写了一半的图片；本项目的模拟器就是这么做的。
- 不支持多 QR 同图选择：一张图里只取检测器返回的第一个/主二维码；若你的场景一图多码，需要扩展。

## 6. 动态码 / 有效期

- 若二维码内容是「固定前缀 + 十六进制时间戳（10~14 位，约为当前毫秒×100）」：保持 `code.dynamic_suffix_auto=true`，页面每次请求会按当前时间重新生成带后缀的码（`render_dynamic_png`）。
- 容差 `dynamic_tolerance_ms` 默认 4000ms；若应用时钟与主机偏差较大可放宽。
- 静态码请设 `dynamic_suffix_auto=false`，避免把恰好符合十六进制/时间特征的后缀误判。
- `fallback_expire_ms` 决定倒计时与「超时未换码」判定；默认 120000（2 分钟）。若你的应用换码周期不同，改成对应毫秒数（例如 60 秒 → 60000）。

## 7. 启动后的验收清单

1. `runtime/logs/server.log` 出现 `target window: hwnd=... title='...'`（window 模式）或 `image_dir:` 源（image 模式）。
2. 出现 `QR updated: version=1 ...`，随后随应用换码 `version` 递增。
3. `/api/status`：`ok=true`、`error_code=""`、`last_decode_age_ms` 较小、`consecutive_failures=0`。
4. 浏览器：密码门 → 实时码（可扫）→ 倒计时与码序 → 若启用：额度三格、事件卡与历史记录。
5. 换码后 1~2 秒内页面自动更新（无需手动刷新）。
6. 若启用 tab/value 动作：日志中对应 `tab click:` / `value refresh click sent`，且不出现长时间 `decode_failed`。

## 8. 常见问题排查

| 现象 | 可能原因与处理 |
| --- | --- |
| `window_not_found` | 进程名/标题不对，或窗口不可见；用第 1 节命令验证；确认 `process_exe` 是窗口所属进程（小程序是 `WeChatAppEx.exe` 而不是主微信进程） |
| `window_minimized` | 恢复失败；检查 `actions.restore_minimized=true`，或手动恢复窗口 |
| `capture_failed empty/black frame` | `PrintWindow` 抓不到（DRM/GPU 合成）；关闭应用硬件加速、改用 image_dir，或替换采集层 |
| `decode_failed no qr in frame` | 窗口停在无码页面（用 `decode_recovery`/手动切回）；码被遮挡/太小；`window_latest.jpg` 确认画面 |
| 长期不换码、`stale_raises_total` 增长 | 应用自身不轮换（静态码正常）；或 tab 坐标不对；或应用不接受 `PostMessage` 合成点击 |
| `render_failed` | 裁切与 `qrcode` 兜底都失败；检查 `code.render_*` 配置与载荷是否合法 |
| `image_not_found` | 目录/模式不对或应用没写文件；确认目录存在且有匹配文件 |
| 页面一直“等待新内容…” | 查看 `/api/status` 的 `error_code` 与 `consecutive_failures`；多为 window/抓屏问题 |
| `ocr_enabled=false` | 未安装 `rapidocr-onnxruntime` 或加载失败；看 `server.log` 的 `RapidOCR init failed` |
| 有 `counter baseline` 但从不记事件 | 数值没有下降（或一直在涨）；窄区域/颜色阈值不对；复核一直判不一致（看 `not committed` 日志） |
| 登录提示密码失效（423） | 密码列表用尽（按自然日已走到末尾）或当天未配置；在密码文件末尾追加新密码并保存即可立即解锁 |
| 公网 502 / 无法访问 | localtunnel 客户端掉线，守护正在等子域释放重连（约 1 分钟）；看 `runtime/logs/tunnel.log`；或用 `tunnel.provider=none` + 自建入口 |
| 首次公网访问出现 “Tunnel website ahead!” | 正常：填入页面显示的主机公网 IP，点 Continue；同一客户端 IP 7 天内不再出现 |

## 9. 安全提醒

- 校准用的 `config\*.local.json`、`runtime/`（含真实二维码帧、token、事件记录）与 `secrets/passwords.txt` 都不要提交。
- 公网入口务必保留密码门 + 随机路径 token；密码文件按需轮换；不要把带 token 的链接发到公开群。
