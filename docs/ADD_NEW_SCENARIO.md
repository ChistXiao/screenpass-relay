# 新增一个场景模板（ADD_NEW_SCENARIO）

本项目把「屏幕现场渲染的码 → 网页」抽象为 profile（`config/*.json`）。新增场景 = 复制一个示例 profile，按下面清单改字段，再按 [CALIBRATION.md](CALIBRATION.md) 校准。**不需要改 Python 代码**，除非你要扩展新的采集源、新的码类型或新的界面动作。

## 1. 先做三个决定

| 问题 | 选 `window` | 选 `image_dir` |
| --- | --- | --- |
| 二维码从哪来？ | 应用窗口画面（`PrintWindow`） | 应用写入磁盘的图片（取目录里 mtime 最新的文件） |
| 二维码会自己变吗？ | 会：考虑动态后缀/`fallback_expire_ms`/tab 刷新；静态码无特殊处理 | 会：每次写入新文件/覆盖文件即可，服务自动跟随 |
| 需要统计旁边的数值吗？ | 可选 `counter.enabled=true` + OCR 依赖 | 不支持（OCR 只作用于 window 帧） |

| 问题 | 结论 |
| --- | --- |
| 页面是「首页 tab ↔ 二维码 tab」结构吗？ | 是：`actions.tab_refresh.enabled=true` 并校准坐标；否：`false` |
| 换码后屏幕数值不自动更新？ | 需要点页面刷新按钮：`actions.value_refresh.enabled=true` 并校准相对二维码的位置；否则 `false` |
| 窗口会切到别的页面导致没有二维码？ | 可开 `actions.decode_recovery.enabled=true`（配合 tab 坐标）；否则 `false` |
| 窗口会被最小化？ | `actions.restore_minimized=true` |

> **不要**为了强制刷新而恢复「最小化→恢复」bounce；那会破坏部分小程序计时器。本项目的刷新方式是 tab 往返（见 CALIBRATION）。

## 2. 复制模板并命名

```bat
copy config\desktop_payload_qr.example.json config\my_new_scenario.local.json
```

`config/*.local.json` 与 `config/my_*.json` 已被 `.gitignore` 忽略；真实场景配置不要提交。若要给仓库贡献一个**通用**示例，命名为 `config/<scenario>.example.json`，并确保其中只有占位/示例数据。

## 3. 最小必填字段

```json
{
  "profile": "my-scenario",
  "runtime_dir": "./runtime",
  "app": {
    "name": "我的场景",
    "brand_initial": "我",
    "subtitle": "一句话说明",
    "page_title": "我的场景",
    "qr_title": "二维码",
    "qr_hint": "请扫码",
    "footer": "我的场景 · 实时同步",
    "quota_total": 0,
    "show_events": false
  },
  "capture": {
    "mode": "window",
    "process_exe": "YourApp.exe",
    "window_title_contains": "窗口标题里稳定的一段文字"
  },
  "actions": {
    "restore_minimized": true,
    "tab_refresh": { "enabled": false },
    "value_refresh": { "enabled": false },
    "decode_recovery": { "enabled": false }
  },
  "counter": { "enabled": false },
  "auth": { "password_file": "./secrets/passwords.txt" },
  "server": { "port": 8795, "path_token": "auto" },
  "tunnel": { "provider": "none", "subdomain": "your-unique-subdomain" }
}
```

未写的键走 `screenpass/config.py` 的 `DEFAULTS`。相对路径按项目根解析。`runtime_dir` 每个同时运行的场景应不同，或至少 `server.port` 不同；否则会共用 `runtime/state`（token、事件、pid）并可能冲突。

## 4. 按场景打开可选功能

### 4.1 动态码（内容随时间变化）

- 内容形如「固定前缀 + 十六进制时间戳」：保持 `code.dynamic_suffix_auto=true`，按 [CALIBRATION 第 6 节](CALIBRATION.md#6-动态码--有效期) 调整容差；`code.fallback_expire_ms` 设为应用的实际换码周期（毫秒）。
- 内容完全随机/服务端签名：`dynamic_suffix_auto=false`，页面直接展示最新解出的静态载荷（每次换码仍会更新）。
- 二维码图案本身每次重编码：默认会裁切屏幕帧中的真实图案（保真）；只有当裁切失败才用 `qrcode` 兜底重绘。

### 4.2 界面动作（仅 window 模式）

- `tab_refresh`：见上表与 CALIBRATION 第 3.2 节；坐标按**客户区**比例。
- `value_refresh`：见 CALIBRATION 第 3.3 节；坐标相对**二维码包围框**。
- `decode_recovery`：见 CALIBRATION 第 3.4 节。
- `restore_minimized`：最小化自动恢复（不抢焦点）。

不确定时全部关闭，先确认能稳定拿到 `QR updated`，再逐项打开并观察日志。

### 4.3 数值事件与额度（仅 window 模式）

1. `pip install -r requirements-ocr.txt`。
2. `counter.enabled=true`；按 CALIBRATION 第 4 节校准 `region`、`wide_region`、`blue_filter`、`min_score`。
3. 页面文案：`app.unit`、`app.event_label`、`app.history_title`、`app.event_confirmed`、`app.event_empty`、`app.history_empty`。
4. 额度：`app.quota_total` 设为总额度（如 400）；`app.show_events=true`。
5. 事件记录在 `runtime/state/<records_prefix>.jsonl/.csv`；重启从 JSONL 恢复；`quota_remaining = max(0, quota_total - Σamount)`。

> 注意：只记录**下降**事件；数值上升不记录；独立复核反对时不入账。若你的场景数值方向相反（例如余额增加才代表一次使用），需要修改 `CounterTracker.observe` 的判定并同步页面文案——属于代码扩展，不在默认配置范围。

### 4.4 密码

- `secrets/passwords.txt` 每行一个数字密码（默认 4 位；`auth.password_length` 可改），按自然日 00:00 从上到下轮换；用尽锁定；追加立即解锁（详见 README「访问密码与安全」）。
- 示例 `1234` 只是占位，请改掉；不要把真实密码文件提交。

### 4.5 公网入口

- 默认 `tunnel.provider="none"`（只本地访问）。需要固定公网入口时：
  1. `npm install`（localtunnel@2.0.2）；
  2. `tunnel.provider="localtunnel"`，`tunnel.subdomain` 填**自己唯一的**子域（不能是 `your-...` 占位）；
  3. 启动后入口写入 `runtime/state/public_url.json`：`https://<subdomain>.loca.lt/q/<token>/`；
  4. 首次浏览器访问按页面提示输入主机公网 IP 后 Continue（每客户端 IP 7 天一次）；掉线重连约需 30–60 秒释放期，域名不变。

## 5. 本地验收

```bat
python -m py_compile screenpass\*.py
python -m screenpass.workflow --config config\my_new_scenario.local.json start
python -m screenpass.workflow --config config\my_new_scenario.local.json status
```

- `runtime/logs/server.log`：`target window: ...`（或 `image_dir:` 日志）、`QR updated: version=...`、换码递增、无长期 `decode_failed`。
- 浏览器：登录门 → 实时码可扫 → 换码自动跟随 → 额度/历史（若启用）。
- 停止：`python -m screenpass.workflow --config config\my_new_scenario.local.json stop`。

## 6. 贡献一个通用示例（可选）

如果这个场景对别人也有价值，可以提交一个**完全脱敏**的 `config/<scenario>.example.json`：

- 不含真实应用名、门店名、窗口标题、域名、token、密码、二维码载荷、事件记录、截图；
- 窗口/进程/坐标用占位或明确标注“需校准”的示例值；
- README 的「示例配置」表格加一行；
- 不要提交 `runtime/`、`secrets/passwords.txt`、`config/*.local.json`。

## 7. 代码级扩展点（需要改 Python 时）

| 需求 | 位置 |
| --- | --- |
| 新的采集源（如定时截图 API、RTSP、另一套截图库） | `QrManager._grab_from_image_dir` / `capture_once` 中 window 分支；只需返回 `arr` 与解码出的 `payload`、`pts` |
| 新的码类型（非 QR） | `QrManager._decode` 与 `build_processed_png`/`render_qr_png`（当前使用 OpenCV `QRCodeDetector` + `qrcode`） |
| 新的动态后缀格式 | `parse_payload`（默认 10–14 位十六进制、`value≈ms×100`）；`render_dynamic_png` |
| 新的界面动作 | `QrManager._click_*` 系列，配置加到 `DEFAULTS["actions"]` |
| 事件方向/规则（上升也算事件等） | `CounterTracker.observe`；页面文案同步调整 |
| 新的密码规则 | `PasswordManager`；状态文件 `runtime/state/password_state.json` |
| 新的公网隧道 | 实现与 `screenpass/tunnel.py` 相同的“写 `runtime/state/public_url.json`、提供 `/healthz` 健康后发布”的守护，`tunnel.provider` 增加分支 |

改完后请同步更新 `tests/test_core.py`（纯 stdlib unittest，CI 在 windows-latest 3.11/3.12 上跑）。

## 8. 一个已脱敏的完整例子：桌面取件码（静态窗口，无 OCR）

```json
{
  "profile": "pickup-code",
  "runtime_dir": "./runtime",
  "app": {
    "name": "示例取件码",
    "brand_initial": "取",
    "subtitle": "桌面客户端取件码 · 实时转发",
    "page_title": "示例取件码",
    "qr_title": "取件码",
    "qr_hint": "请使用对应 App 扫描下方二维码取件",
    "footer": "ScreenPass Relay · 示例",
    "unit": "件",
    "quota_total": 0,
    "show_events": false,
    "notices": [
      "· 页面会自动同步桌面上显示的取件二维码。",
      "· 仅限本人授权设备使用，请勿公开分享链接。"
    ]
  },
  "capture": {
    "mode": "window",
    "process_exe": "ExamplePickup.exe",
    "window_title_contains": "取件码",
    "interval_active_s": 0.8,
    "interval_idle_s": 2.5
  },
  "actions": {
    "restore_minimized": true,
    "tab_refresh": { "enabled": false },
    "value_refresh": { "enabled": false },
    "decode_recovery": { "enabled": false }
  },
  "counter": { "enabled": false },
  "auth": { "password_file": "./secrets/passwords.txt" },
  "server": { "port": 8796, "path_token": "auto" },
  "tunnel": { "provider": "none", "subdomain": "your-unique-subdomain" }
}
```

校准：`capture.process_exe`、`capture.window_title_contains` 按你的客户端改；其余保持即可。验收标准：换码时 `version` 递增、页面约 1 秒内更新、二维码可扫。
