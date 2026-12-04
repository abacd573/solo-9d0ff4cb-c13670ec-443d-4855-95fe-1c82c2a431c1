# 带外管理网限速 · 服务器开机画面演练台（Flask）

带外管理网（BMC/IPMI 通道）被限速后，值班员最关心的问题是：**按当前限速节奏，还要多少步、多久才能看到服务器的开机画面？**
本项目用一个 Flask 演练页把这件事变成可操作、可记账、可复测的模拟：

- 内置 **6 幅可切换的中文文本开机画面**（BIOS POST、RAID 自检、GRUB 菜单、MemTest86+ 内存检测、Linux 内核日志、登录提示符，均为 UTF-8 文本；其中 MemTest86+ 为本轮启动演练选定内存检测项后改发的画面）；
- 网页可设置**每步字节上限**并手动「推进一步」（也可开自动推进 + 每步间隔）；
- 后端按原始 UTF-8 字节把画面**切成段**下发（多字节汉字可能被切在段边界），浏览器按段收入装配缓冲，**收齐整幅后才整体解码、整屏显示**；
- 传输中途出现新画面时，两种策略都可演练：
  - `drain`：**发完旧画面再追最新**（旧幅完整上屏后接力最新幅，旧字节不作废）；
  - `preempt`：**放弃旧画面改发最新**（旧幅已发残片立即计入「累计作废已发字节」，新幅从字节 0 重新装配，残片绝不拼入下一幅）；
- **断线即停发**，最后一幅完整画面在终端上打「旧画面」徽章；断线时未收齐的残片已发字节计入作废；
- **重连后当前画面从第 0 字节重传**，连接世代 `conn_id` +1；旧连接管道里的迟到片段（确定性模拟为旧连接最后两段）到达浏览器时按 `conn_id`/`gen` 被拒收并计数；
- 页面给出**每步实发字节明细表**（步骤/时间/连接/画面/段序/偏移/本段字节/累计字节/备注）、**累计作废已发字节**与作废原因表、累计实发、拒收段数，以及「剩余字节 ÷ 每步上限 ≈ 还需步数/秒」的工期估算；
- 提供可启动的 **Docker Compose** 配置；配套 HTTP 端到端测试、前端装配器 Node 测试与 jsdom 全流程 DOM 冒烟。

**第二轮新增「启动演练」**（本版主题）：在原网页内增加一个独立面板，复现值班员在带外限速下
「内存检测启动键能否赶在 GRUB 菜单关闭前送达」的竞速——开始前可设**菜单开放步数**与
**这组按键占用的链路字节数**（另有每步字节上限与两路调度顺序）；菜单一开放即按推进步计时，
菜单/按键在每步内**共享字节预算**，两边都待发时可选 `keys_first`（先送按键）或
`menu_first`（优先补齐菜单，余量给另一路）；**菜单未上屏也能提交一次按键**；
页面**分两列分别列出每步菜单/按键实发量**。最后一步收齐按键仍进入 MemTest86+ 内存检测画面，
到期未收齐则按默认项 Ubuntu 启动、丢弃剩余按键；选定启动项后的**下一步**才改发对应画面；
菜单仍须整幅收齐才上屏，已发字节照常入账。详见下文「一、功能对照表」新增行与
「三、运行方式 → 启动演练操作路径」。

---

## 一、完成的功能（与需求逐条对照）

| 需求 | 实现 |
| --- | --- |
| Flask 演练页 | `app.py`（Flask 3）+ `templates/index.html` + `static/`，无外部 CDN/字体依赖，离线可用 |
| 内置几幅可切换文本开机画面 | `sim/screens.py` 内置 5 幅 UTF-8 文本画面（495–1054 B），页面卡片一键切换 |
| 可设每步字节上限并推进 | `POST /api/config {step_cap}`（1–65536 整数校验）；「推进一步」`POST /api/advance` 恰好产生一个 ≤ 上限的字节段；快捷值 32/64/96/128/256；另支持自动推进与间隔设置、空格键推进 |
| 浏览器按段收取 UTF-8 载荷 | 段以 base64 携带**原始字节切片**（可切断多字节字符），`static/receiver.js` 用 `Uint8Array` 拼接，收齐后 `TextDecoder('utf-8')` 整体解码 |
| 收齐一幅才整屏显示 | 装配器在 `received === total` 前不产出文本；终端 `<pre>` 只在整幅完成时 `textContent` 赋值 |
| 发完旧再追最新 | 策略 `drain`：旧幅继续发完（最后一段当步完成整幅上屏），随后自动接力排队中的最新幅；多次切换只保留最新排队目标（覆盖旧排队） |
| 放弃旧改发最新 | 策略 `preempt`：旧幅 `sent_bytes` 立即写入作废账，新幅 `gen+1` 从偏移 0 开始；前端收到 `frame_started` 即清空装配缓冲 |
| 已发出字节照常计入实发量 | 每步 `length/sent_bytes` 与 `totals.sent_bytes` 只增不减；被作废的段仍保留在每步明细表与累计实发中 |
| 作废残片不能拼进下一幅 | 服务端每幅传输有独立 `gen`；前端装配器校验 `conn_id + gen + screen_id + offset`，不符即拒收；Python/Node/jsdom 三层测试均断言新幅逐字还原、旧字节不进入新缓冲 |
| 断线就停发 | `POST /api/disconnect` 后置 `link_up=false`；`/api/advance` 返回 **409 LinkDownError**；前端禁用推进并停止自动推进 |
| 最后一幅完整画面标旧 | 断线时 `stale_screen_id = last_complete.screen_id`；终端显示闪烁的「旧画面 · 断线前最后完整幅」徽章并改为琥珀色；新完整幅上屏后标记自动清除 |
| 重连后从头传当前画面 | `POST /api/reconnect`：`conn_id+1`、`gen+1`、当前目标画面 `offset=0` 重建传输；实测重连后首段 `offset=0` |
| 丢弃旧连接迟到片段 | 断线时保留旧连接最后 2 段进入 `pending_late`，重连响应按「新连接事件 → 新装配事件 → 旧连接段」的顺序下发；前端按 `conn_id` 拒收、写日志、计数并 `POST /api/late-drop` 上报，统计卡实时更新 |
| 页面列出每步实发字节 | 「每步实发字节明细」表（9 列，粘性表头、自动滚底），服务端 `step_log` 为权威数据 |
| 累计作废的已发字节 | 顶部统计卡 + 「作废记录」表（步骤/时间/画面/连接/作废字节/原因），原因分 `preempt`（换画面放弃）与 `disconnect`（断线中断） |
| 可启动的 Docker Compose | `Dockerfile`（python:3.12-slim + gunicorn gthread 单 worker 8 线程 + healthcheck）、`docker-compose.yml`（8000 端口映射、健康检查、重启策略）、`.dockerignore`、`requirements.txt`；新模块/新脚本均在 `COPY . .` 上下文内 |
| **第二轮：启动演练参数设置** | 新引擎 `sim/bootdrill.py`（与原引擎并列的单房间状态机，独立锁/账目）；面板开始前可设 `menu_open_steps`（1–500，默认 20）、`key_bytes`（1–65536，默认 240）、`step_cap`（1–65536，默认 64）与 `priority`；非法参数 400 |
| **菜单开放即计时、按推进步计** | `POST /api/boot-drill/start` 后菜单开放于第 0 步；每次 `/api/boot-drill/advance` 推进一个开放步，第 N 个开放步结束做竞速裁决；顶栏式窗口计数 `open_step/N` 实时显示 |
| **菜单未上屏也能提交一次按键** | `POST /api/boot-drill/submit-keys` 在 `open` 阶段任意时刻可用（含第 0 步、菜单远未收齐时）；每轮仅一次，重复提交返回 **409 BootDrillConflict**；按键组是恰好 `key_bytes` 字节的确定性载荷（`build_key_payload`，可逐字节核对） |
| **菜单与按键共享每步字节上限** | 每步预算 `cap` 按优先级分配：`menu_first` 先切菜单、余量给按键；`keys_first` 先切按键、余量补菜单；优先流发完后剩余预算自动让给另一流，同一步可产生两个流段；运行中可 `POST /api/boot-drill/priority` 切换（下一步生效）、`/config` 改上限（历史行保留当时 cap） |
| **页面分别列出每步实发量** | 启动演练专属明细表 10 列：步骤/阶段/本步上限/**菜单实发**/**按键实发**/**启动画面实发**/本步合计/菜单累计·总/按键累计·总/备注；服务端 `step_log` 为权威数据，每步 `menu_bytes+key_bytes+result_bytes ≤ cap` |
| **最后一步收齐按键也进内存检测** | 第 N 步内按键流恰好收齐（`complete_step==N`、`exact_deadline=true`）仍裁决 `memtest`；裁决当步不发结果画面，**下一次 advance** 才从 offset 0 改发新增的 `memtest`（971 B）整幅，收齐逐字还原并整屏显示 |
| **到期未收齐按默认项启动、丢弃剩余按键** | 第 N 步结束按键未齐 → 裁决 `ubuntu-default`：剩余未发按键字节记 `key_dropped_bytes`（如 256 B 只发 139 B → 丢弃 117 B），菜单未发余量随关窗停发；下一次 advance 起改发 `kernel-boot`（773 B） |
| **菜单仍须收齐才上屏、已发字节照常入账** | 菜单走独立 `ByteStream` 装配，收齐 1013 B 才 `TextDecoder` 整体解码写入 `#bdMenuTerm`；未收齐（如 keys_first 下菜单仅发 8 B）终端保持占位；所有已发菜单/按键字节计入 `totals.sent_bytes`，丢弃只记未发送的剩余按键 |
| **第二轮前端装配与交互** | 新增 `static/bootdrill.js`：UMD `createStreamAssembler`（menu/keys/result 三条独立字节流、偏移校验、收齐才解码、`partial_b64` 刷新水化）+ 面板控制器（双终端、双进度条、结论横幅、5 项记账卡、明细表、迷你日志、自动推进、卡片内空格/→ 推进且不触发主页快捷键）；`templates/index.html` 新增整段 `#bootDrillCard`，`styles.css` 追加 `bd-*` 主题样式，无外部依赖 |
| 实测中途换画面、断线重连 | 9 个 HTTP 端到端用例 + 命令行场景脚本 + jsdom 真实点击全流程，全部通过（见第四节） |
| **第二轮实测与回归** | 新增引擎单测 11 例 + HTTP 端到端 5 例 + Node 装配测试 6 组 + jsdom 启动演练 3 段点击；`run_checks.sh` 一键全绿；两组规定试跑（恰好赶上 20/20 步、到期丢弃 117 B）25 条断言全过；并用 Dockerfile 同款 gunicorn 参数复跑全部 HTTP/DOM/场景（见第五节与 `reports/`） |

额外做的健壮性/体验项：

- 页面刷新后通过 `state.active.partial_b64` 水化装配进度、用 `last_complete_screen` 恢复最后完整幅（极小小上限下也完整，见 test_09）；
- 所有控制接口对非法参数/非法状态返回 JSON 错误（400/409）；
- 引擎加 `threading.RLock`，适配 Flask 多线程与 gunicorn gthread；
- 键盘空格/→ 推进、日志最多保留 300 行、明细表滚动、响应式布局（≤1180px / ≤720px 断点）；
- 工期估算：剩余字节 / 每步上限 → 剩余步数；自动模式下按间隔估算秒数。

---

## 二、目录结构

```
/workspace
├── app.py                     # Flask 应用工厂与全部 HTTP 路由（容器入口 app:app）
├── requirements.txt           # Flask + gunicorn
├── Dockerfile                 # 容器镜像（gunicorn gthread，8000，healthcheck）
├── docker-compose.yml          # 一键启动配置（端口 8000）
├── .dockerignore
├── .gitignore
├── README.md                  # 本文件（含实测结果与余项）
├── sim/
│   ├── __init__.py
│   ├── screens.py             # 6 幅内置 UTF-8 开机画面与元数据（新增 memtest）
│   ├── engine.py              # 原演练引擎：分段/世代/策略/记账/断线重连/迟到片段
│   └── bootdrill.py           # 【新】启动演练引擎：菜单×按键共享每步上限的竞速状态机
├── static/
│   ├── index 资源由 templates 提供
│   ├── receiver.js            # 原画面浏览器分段装配器（UMD，可被 Node 直接测试）
│   ├── bootdrill.js          # 【新】启动演练三路字节流装配器（UMD）+ 面板控制器
│   ├── app.js                 # 原页面主逻辑：API 编排、接收/拒收、渲染、自动推进
│   └── styles.css            # 深色 NOC 控制台主题（含 bd-* 启动演练样式）
├── templates/
│   └── index.html             # 演练页结构（含 #bootDrillCard 启动演练面板）
├── tests/
│   ├── test_drill_http.py     # 原演练 9 个 HTTP 端到端用例（stdlib + unittest）
│   ├── test_boot_drill.py     # 【新】启动演练引擎直接单测 11 例（无需起服务）
│   ├── test_boot_drill_http.py# 【新】启动演练 HTTP 端到端 5 例（含两组规定试跑）
│   ├── test_receiver.js       # 原前端装配器 Node 测试（6 组）
│   ├── test_bootdrill.js      # 【新】启动演练装配器 Node 测试（6 组）
│   ├── dom_smoke.js           # jsdom 真实 DOM 全流程点击冒烟（原 8 段 + 启动演练 3 段）
│   ├── curl_scenario.py       # 原两大场景命令行走查脚本（输出可作实测记录）
│   ├── boot_drill_scenario.py # 【新】两组规定试跑 + keys_first 对照的走查脚本（25 条断言）
│   └── run_checks.sh         # 一键：起服务 → 全部 Python/Node 测试 → DOM 冒烟
└── reports/                   # 实测原始输出与服务日志
    ├── final-checks.txt       # 基线版本最终全套检查输出（9+6+8 全过）
    ├── boot-drill-checks.txt  # 【新】本版 run_checks 全量输出（9+11+5 HTTP/引擎 + 6+6 Node + DOM 11 段）
    ├── boot-drill-scenario.txt# 【新】两组规定试跑完整每步量表 transcript（Flask 入口）
    ├── boot-drill-scenario-gunicorn.txt # 【新】同款 gunicorn 入口复跑 transcript（25 断言）
    ├── container-entry-checks.txt       # 【新】Compose/Dockerfile 静态核对 + gunicorn 同款参数全量验证
    ├── curl-scenario.txt      # 换画/断线重连场景完整 transcript
    ├── dom-smoke.txt          # jsdom 冒烟通过记录（基线）
    └── receiver-test-output.txt
```

---

## 三、运行方式

### 方式 A：Docker Compose（推荐，与交付配置一致）

```bash
cd /workspace
docker compose up --build
# 浏览器打开 http://localhost:8000
# 停止：docker compose down
```

容器内以 `gunicorn --worker-class gthread --workers 1 --threads 8 --bind 0.0.0.0:8000 app:app`
运行；单 worker 保证内存中的演练引擎状态一致。镜像内置 `HEALTHCHECK`，Compose 也声明了健康检查。

### 方式 B：本地 Python 直接运行

```bash
cd /workspace
python3 -m pip install -r requirements.txt
python3 app.py                 # 默认 0.0.0.0:8000
# 或 PORT=8013 python3 app.py
```

> 本开发沙箱为 Python 3.11.2，未带 pip/root/Docker；实测时在隔离用户目录安装了
> Flask 3.1.3 / gunicorn 27.0.1（与 `requirements.txt` 兼容），并以
> `PYTHONPATH=<user-site>` 运行。

### 演练操作路径（约 3 分钟）

1. 打开页面，顶部显示「链路正常 · conn #1 · 第 0 步」，终端显示操作提示；
2. 把每步上限设为 `32`（或点 32 快捷按钮），连续点「推进一步」：
   右侧日志逐段出现 `收段 #n ... off=... +32B → 装配 x/yB`，进度条增长；
   下方明细表逐行增加，累计实发同步；
3. 在某幅画面发到一半时，点击另一幅画面卡片：
   - 选「发完旧画面再追最新」：可看到旧幅先整屏显示（绿色「最新完整画面」），
     日志出现 `drain 策略：…排队追赶`，随后新幅从第 0 段开始；作废表始终为空；
   - 选「放弃旧画面改发最新」：日志出现 `画面…作废已发残片 N B`，
     统计卡「累计作废」变为 N B，作废表新增一行（原因：放弃旧画面（抢占）），
     终端随后只拼新画面；
4. 任意时刻点「模拟断线」：推进按钮禁用、链路 pill 变红、终端当前完整幅出现
   琥珀色「旧画面」徽章；再点「重连」：顶栏变为 `conn #2`，日志提示旧连接迟到
   片段被丢弃（紫色 drop 行）、拒收计数 +2；继续推进，当前画面从偏移 0 重新
   收齐，旧徽章消失；
5. 想看「多久」：终端下方估算行实时给出
   `剩余 X B；按 32 B/步估算还需 ceil(X/32) 步`；勾选「自动推进」并设间隔
   （如 800 ms）后还会给出约多少秒。例如 495 B 的登录画面在 32 B/步下
   需要 16 步（末段 15 B），800 ms/步约 12.8 秒。

### 启动演练操作路径（本轮新增，约 2 分钟）

页面中部新增紫色描边的「**启动演练 · GRUB 菜单关闭前，内存检测按键能否送达**」面板，
与上方原画面演练互不干扰（各自独立的引擎、步数与明细表）。

1. 开始前设置三个参数（面板默认值就是「恰好赶上」配方）：
   - **菜单开放步数** `20`：GRUB 倒计时按推进步计，第 20 步后菜单关闭；
   - **按键组链路字节数** `240`：`↓ ↓ ↓ Enter` 这组键在限速链路上占 240 B；
   - **每步字节上限** `64`：菜单流与按键流在同一步共享这 64 B 预算；
   - 调度顺序选「**优先补齐菜单 `menu_first`**」（另一个选项是「先送按键 `keys_first`」，
     开放窗口内切换会立即影响下一步分配）。也可直接点「填入预设：按键恰好赶上 / 到期未收齐」。
2. 点「**▶ 开始本轮启动演练**」：顶部窗口计数变为 `0/20`，菜单流开始待命；
   此时**菜单还没上屏、甚至一步都还没推进**，就可以点「**⌨ 提交内存检测按键（仅一次）**」
   （重复提交会被 409 拒绝）。
3. 点「**⏵ 推进一步（按步计时）**」（或勾选自动推进、设 600 ms 间隔；面板内
   空格/→ 也可推进且不会触发主页快捷键）。观察：
   - 两条进度条与「菜单累计/总、按键累计/总」；
   - 下方明细表**每步分别列出菜单实发与按键实发**（同一步两路之和 ≤ 64）；
   - 左侧 GRUB 终端在第 4 步（快参数）/第 16 步（64 B 配方）收齐 1013 B 后才整屏出现菜单。
4. **试跑 A · 按键恰好赶上**（预设配方 64 / 20 步 / 240 B / menu_first）：
   菜单前 15 步每步 64 B；第 16 步菜单末段 53 B + 按键余量 11 B，菜单收齐上屏；
   第 17–19 步按键各 64 B（累计 203）；**第 20 步（最后一步）按键发末段 37 B，
   240 B 恰好收齐** → 绿色横幅「第 20/20 步（最后一步）…进入内存检测」；
   再点一次推进（第 21 步起），右侧终端改发 **MemTest86+ 画面**（971 B，16 段收齐逐字还原）。
5. **试跑 B · 到期未收齐**（点「填入预设：到期未收齐」→ 开始 → 提交按键 → 推进 18 步；
   配方 64 / 18 步 / 256 B / menu_first）：菜单第 16 步收齐；按键到第 18 步只发出
   **139/256 B** → 琥珀色横幅「18 步到期…剩余 **117 B** 丢弃，按默认项 Ubuntu 启动」，
   记账卡「到期丢弃按键 117 B」；再推进一次，右侧终端改发 **Linux 内核启动日志**（773 B）。
6. 对照体验 `keys_first`：把调度切到「先送按键」并用小参数（如 32 / 8 步 / 248 B），
   按键会在第 8 步恰好收齐，但菜单只发出 8/1013 B——此时左侧菜单终端**保持占位不上屏**，
   直观体现「菜单仍须收齐才上屏」，而 8 B 已发字节仍在明细表与总实发中。
7. 「⟲ 结束 / 重置本轮」清空第二轮状态；「▶ 开始本轮」本身也会直接开新一轮覆盖旧轮。
   刷新页面后面板会用服务端 `partial_b64` 水化三路装配缓冲并恢复已完整的画面。

---

## 四、HTTP 接口（均返回 JSON；中文不转义）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 演练页 HTML |
| GET | `/static/<file>` | `app.js` / `receiver.js` / `styles.css` |
| GET | `/api/health` | 健康检查 `{ok:true,screens:5}` |
| GET | `/api/screens` | 5 幅画面完整正文与元数据 |
| GET | `/api/state` | 权威快照：配置、链路/世代、活动传输、最后完整幅（含正文）、统计、`step_log`、`discard_log`、事件、`partial_b64` |
| POST | `/api/config` | `{"step_cap": 32}` 设置每步字节上限（1–65536）；非法返回 400 |
| POST | `/api/advance` | 推进一步；返回 `{items:[segment…,event…], step_row, state}`；断线时 409 |
| POST | `/api/switch` | `{"screen_id":"kernel-boot","policy":"drain\|preempt"}` |
| POST | `/api/disconnect` | 断线；返回事件与 `late_segments`（旧连接末 2 段） |
| POST | `/api/reconnect` | 重连；`items` 顺序为 `reconnected → frame_started → 旧迟到段…` |
| POST | `/api/late-drop` | 浏览器上报拒收段数 `{"count":n}` |
| POST | `/api/reset` | 重置整个原演练会话（新 session、conn#1、默认 cap 96、清空账目） |
| GET | `/api/boot-drill/state` | 启动演练权威快照：阶段 `idle/open/result/done`、参数、menu/keys/result 三流进度（含 `partial_b64`）、`decision`、`totals`、`step_log`、`events` |
| POST | `/api/boot-drill/start` | 开新一轮：`{"menu_open_steps":20,"key_bytes":240,"step_cap":64,"priority":"menu_first\|keys_first"}`（均可缺省，缺省即示范配方）；返回 `{items:[boot_started],state}`；非法参数 400 |
| POST | `/api/boot-drill/submit-keys` | 提交一次按键组（仅 open 阶段；第 0 步可提交）；重复/已裁决返回 **409 BootDrillConflict** |
| POST | `/api/boot-drill/advance` | 推进一步：open 阶段按优先级分配两路预算并裁决（收齐按键→memtest；到 N 步未齐→默认项），result 阶段发选定画面段；返回 `{items,step_row,state}` |
| POST | `/api/boot-drill/priority` | 开放窗口内切换 `{"priority":"keys_first\|menu_first"}`；已裁决后 409 |
| POST | `/api/boot-drill/config` | 改本轮每步上限 `{"step_cap":c}`（对后续步生效，行内保留当时 cap） |
| POST | `/api/boot-drill/reset` | 清空第二轮，回到 `phase=idle` |

启动演练的 item 形状：段为 `{kind:"bd_segment", stream:"menu|keys|result",
segment:{round_id,stream,seq,offset,length,data_b64}}`（`data_b64` 是原始字节切片，
菜单/结果为 UTF-8 画面字节、按键为确定性载荷）；事件为 `{kind:"bd_event",
event:{type:"boot_started|boot_keys_submitted|boot_keys_completed|boot_menu_completed|
boot_priority_changed|boot_cap_changed|boot_decision|boot_result_started|
boot_result_completed|boot_advance_idle", ...}}`。`boot_decision` 含
`item`（`memtest` / `ubuntu-default`）、`reason`（`keys_collected` /
`deadline_default`）、`open_step`、`menu_open_steps`、`exact_deadline`、
`key_dropped_bytes`、`menu_unsent_bytes`。

原演练段对象：`{conn_id, gen, screen_id, seq, offset, length, data_b64}`；
事件类型：`frame_started / frame_completed / frame_aborted / switch_queued /
switch_noop / switch_after_complete / switch_offline / link_down / stale_marked /
reconnected / advance_idle / reset`。

---

## 五、实测结果（已在本环境真实执行）

环境：Linux x86_64，Python 3.11.2，Flask 3.1.3，gunicorn 27.0.1，Node v22.23.4，
jsdom 24.1.3（仅 DOM 冒烟使用）。原始输出见 `reports/`。

### 1. 一键全套（`NODE_PATH=<jsdom> ./tests/run_checks.sh`）—— 全部通过

- **HTTP 端到端 9/9 OK**（`reports/final-checks.txt`）：
  - `test_01` 页面/静态资源/5 幅画面库；
  - `test_02` 字节上限校验（0、负数、超大、字符串、布尔、缺参均 400）；
  - `test_03` 单幅完整传输：每段 ≤ cap、偏移严格衔接、每步实发之和 = 画面字节
    （bios-post 1054 B @64B/步）、累计列与前缀和一致、接收端整体还原逐字相同；
  - `test_04` **drain 中途换画**：3 步后切 kernel-boot，段序列为「全部 A 段 →
    全部 B 段」，两幅均逐字收齐，`discard_log=[]`、作废 0 B，总实发 = A+B；
  - `test_05` **preempt 中途换画**：raid-ctrl 发 4 步（128 B）后切 login-prompt，
    `frame_aborted.discarded_bytes=128`、作废表 1 条 `reason=preempt`、新幅 495 B
    逐字还原、旧段重放被 gen 规则拒收、旧 4 步明细仍在实发账中
    （总实发 = 128 + 495，累计作废 = 128）；
  - `test_06` **断线重连 + 迟到片段**：完整发完 bios（1054 B）→ 切 kernel 发 3 段
    （96 B）→ 断线：`stale=bios-post`、disconnect 作废 96 B、预留 2 个 conn=1
    迟到段；断线中 advance 得 **409 LinkDownError**；重连后 conn=2、新 gen、
    当前幅 offset=0；接收端按顺序处理后 2 个旧段全部 `conn` 拒收并上报
    `late_dropped=2`；重连后 16 段（首段 offset=0、全部 conn=2/新 gen）收齐
    kernel 773 B 逐字一致，`stale` 清除；总账
    `sent = 1054 + 96 + 773 = 1923 B`、`discarded = 96 B`；
  - `test_07` 从未收齐完整幅即断线：`stale=null`、disconnect 作废照记、重连后
    迟到段拒收、grub-menu 1013 B 最终收齐；
  - `test_08` 重置清零（步数/日志/账目/conn/cap/活动幅全部回初始）；
  - `test_09` cap=1 极端切分下 `partial_b64` 等于已发字节前缀，刷新水化后偏移衔接。
- **前端装配器 Node 测试 6 组全过**（`tests/test_receiver.js`，直接 require
  浏览器同一份 `static/receiver.js`）：1/2/3/7/16/64 字节任意边界切分（含被
  切断的 3 字节汉字与制表符）均整幅还原；收齐前无文本；旧 conn 拒收；
  gen/screen 不符拒收；偏移断裂拒收；reset/seed 可用。
- **jsdom 真实 DOM 全流程冒烟 8/8 通过**（`tests/dom_smoke.js`，加载真实
  `index.html + receiver.js + app.js` 并模拟点击）：卡片渲染 → cap=32 推进
  4 步累计 128 B → 选 preempt 点 login 卡片，作废 128 B 入表 → 推进 16 步整屏
  显示 login 正文且新鲜徽章出现 → 断线后 pill 变红/旧徽章出现/推进禁用 →
  重连 conn#2、2 个迟到片段被拒收计数 → 再推进 16 步从头收齐、徽章翻转 →
  重置归零；无页面脚本错误。

### 2. 命令行场景走查（`python3 tests/curl_scenario.py`，完整记录 `reports/curl-scenario.txt`）

关键实测数字（cap=32）：

```
场景 A（preempt）：
  推进 4 步 bios-post：active=bios-post@128/1054B sent=128 discard=0
  切换 login-prompt(preempt)：frame_aborted 作废 128 B（reason=preempt）
                             frame_started login gen=2 conn=#1 total=495
  收齐 login：495 B，与源画面逐字一致 = True
  最终：step=20 sent=623(=128 旧 + 495 新) discard=128
  明细：step1-4 为 bios off 0/32/64/96 len 32；step5 起 login off=0；
        step20 login off=480 len=15 cum=623（末段不足上限）

场景 B（断线重连）：
  完整发送 bios-post 1054 B，整幅一致 = True
  切 kernel-boot 发 3 段：kernel@96/773B
  断线：stale_screen_id=bios-post；disconnect 作废 96 B；
        late_segments=2 段 conn=[1,1]
  断线中推进：HTTP 409 LinkDownError
  重连响应 items 顺序：reconnected → frame_started → segment → segment
  接收端丢弃旧连接片段 2 段：(conn 不符, conn=1, seq=2/3)
  重连后首个新段偏移 = 0；kernel 773 B 逐字一致 = True
  最终：conn=#2 step=61 sent=1923(=1054+96+773) discard=96 late_dropped=2
```

### 3. 容器入口等价验证

沙箱内**没有 docker CLI/守护进程**（`docker: command not found`，无
`/var/run/docker.sock`），因此未能实际 `docker compose build/up`。已完成的替代核对：

- `docker-compose.yml` 经 PyYAML 解析，服务名/构建上下文/`8000:8000` 端口/
  healthcheck/restart 策略均正确；`Dockerfile` 关键指令（基础镜像、requirements
  安装、`CMD ["gunicorn", ..., "app:app"]`、HEALTHCHECK）核对无误；
- 用 **Dockerfile 中完全相同的 gunicorn 参数**（`--worker-class gthread
  --workers 1 --threads 8 --bind 0.0.0.0:8000 app:app`，本机改绑 8014）启动
  最终代码：`/api/health` 200、`/api/reset` 正常，且对该 WSGI 服务跑完 9 个
  HTTP 用例全部 OK（早期一次验证；最终代码再次启动验证 health/reset 通过）。

### 4. 实测中发现并修复的问题（如实记录）

- 首轮测试有 2 个用例失败，定位为**测试脚本自身**初始化假设错误（重置后默认
  激活第 1 幅，用例却直接对第 2/3 幅推进）；已改为显式 `select_screen`，
  并顺带把引擎优化为「preempt 时旧幅 0 字节已发则不写 0 字节作废记录」。
- jsdom DOM 冒烟抓到一个**真实前端缺陷**：`disconnect/reconnect/reset` 三个按钮
  的 `api()` 调用未传 body，`fetch` 默认发 GET，命中只允许 POST 的路由返回
  405（Python 测试因都显式传 `{}` 未覆盖）。已修复为显式 POST，DOM 全流程
  随即通过；同时让迟到片段拒收上报后用服务端状态即时刷新计数卡。

### 5. 第二轮「启动演练」实测（本版新增，已在本环境真实执行）

环境同上文（Python 3.11.2；另在隔离目录 `/tmp/pylibs` 安装 Flask 3.1.3 /
gunicorn 27.0.1 / PyYAML 6.0.4，jsdom 24 装于 `/tmp/jsdomenv`）。

**（a）一键全套 `PYTHONPATH=/tmp/pylibs NODE_PATH=/tmp/jsdomenv/node_modules PORT=8015 ./tests/run_checks.sh`
—— `ALL CHECKS PASSED`，原始输出 `reports/boot-drill-checks.txt`：**

- 原演练 HTTP 端到端 **9/9 OK**（回归无破坏，画面库变为 6 幅后用例全过）；
- 启动演练引擎直接单测 **11/11 OK**（`tests/test_boot_drill.py`，不起服务）：
  参数严格校验、两组规定试跑、keys_first 边界、第 0 步提交/重复 409、
  运行中切优先级/上限、重置、`partial_b64` 水化衔接、6 组随机参数不变量；
- 启动演练 HTTP 端到端 **5/5 OK**（`tests/test_boot_drill_http.py`）：
  面板资源与 6 画面健康检查、400/409 契约、两组试跑的完整 HTTP+三路镜像还原、
  在线优先级/上限/重置；
- 前端装配器 Node 测试：原 `test_receiver.js` **6/6**、新 `test_bootdrill.js` **6/6**；
- jsdom 真实 DOM 冒烟 **11 段全过、无页面脚本错误**：原 8 段全流程 + 启动演练
  「恰好赶上」UI 全流程（填 6/280/256 快参数 → 开始 → 第 0 步提交 → 6 步后
  绿色横幅、菜单整屏上屏、第 6 行菜单 0/按键 13/合计 13 分列正确、统计
  1,013 B 与 280 B → 再 4 步收齐 memtest 整屏、阶段完成）+「到期未收齐」
  UI 全流程（expire 预设 18/256/64 → 18 步后琥珀横幅含 `117 B` 与 Ubuntu、
  丢弃统计 117 B、下一步标题切换为 Linux 内核启动日志）。

**（b）两组规定试跑（`python3 tests/boot_drill_scenario.py`，完整每步量表
`reports/boot-drill-scenario.txt`；gunicorn 入口复跑 transcript
`reports/boot-drill-scenario-gunicorn.txt`，25 条 `[PASS]`、0 `[FAIL]`）：**

```
试跑 A【按键恰好赶上】 cap=64 N=20 K=240 priority=menu_first，第 0 步提交按键
  step 1–15：菜单各 +64 B（按键 0）
  step 16 ：菜单 +53 B（1013 收齐上屏）＋按键 +11 B
  step 17–19：菜单 0，按键各 +64 B（按键累计 203/240）
  step 20 ：菜单 0，按键 +37 B → 240/240 恰在最后一步收齐（exact_deadline=True）
  决策 memtest(keys_collected)；总账 sent=1253 = 菜单 1013 + 按键 240，丢弃 0
  下一步（step 21）起改发 memtest：首段 off=0 len=64；971 B 共 16 段逐字还原一致

试跑 B【到期未收齐】 cap=64 N=18 K=256 priority=menu_first，第 0 步提交按键
  step 1–15：菜单各 +64；step 16：菜单 +53 收齐（1013）＋按键 +11
  step 17/18：按键各 +64 → 到期时按键 139/256，未收齐
  决策 ubuntu-default(deadline_default)；剩余 117 B 按键丢弃（key_dropped=117）
  总账 sent=1152 = 菜单 1013 + 按键 139（丢弃的 117 B 从未发送）
  下一步起改发 kernel-boot：首段 off=0；773 B 逐字还原一致

对照 C【先送按键边界】 cap=32 N=8 K=248 priority=keys_first
  step 1–7 按键各 +32；step 8 按键 +24 恰收齐 248、余量 8 B 给菜单
  → memtest(exact)；菜单仅 8/1013 B、镜像端无文本（未收齐不上屏），8 B 已入账
```

**（c）容器入口等价核对（`reports/container-entry-checks.txt`）：** 本沙箱仍无
docker CLI/守护进程（`docker: command not found`、无 `/var/run/docker.sock`、
禁止 user namespace），故未能实际 `docker compose up`。已用 PyYAML 解析
`docker-compose.yml`（服务/构建上下文/`8000:8000`/healthcheck/restart 正确）、
逐条核对 `Dockerfile` 指令，并**以 Dockerfile CMD 完全相同的 gunicorn 参数**
（`--worker-class gthread --workers 1 --threads 8`，仅本机改绑 127.0.0.1:8014）
启动最终代码：`/api/health` 200（screens=6），原 HTTP 9/9、启动 HTTP 5/5、
jsdom 11 段、场景 25 断言全部通过。gunicorn 日志中
`/home/node/.gunicorn Permission denied` 是沙箱以 uid 1001 运行所致；
容器内以 root 运行（python:3.12-slim 默认）不会出现。

**（d）本轮开发中实测发现并修复的问题（如实记录）：**

- 新异常最初直接继承 `ValueError`，未接入 Flask 已注册的 `DrillError` 处理器，
  重复提交等返回了 500 而非 409；改为 `BootDrillError(DrillError)`、
  `BootDrillConflict(BootDrillError)` 并扩展错误处理器后，HTTP 契约测试通过。
- `/api/boot-drill/config` 路由把引擎返回的 `{ok,state}` 信封又包了一层
  `state`，HTTP 测试取 `state.step_cap` 得 `KeyError`；改为直接透传引擎信封。
- jsdom 冒烟首次运行因 npm 缓存目录 `/home/node/.npm` 属主不可写而装不上
  jsdom；改用 `npm install --cache /tmp/npmcache` 装入隔离目录并以
  `NODE_PATH` 指向运行。
- DOM 冒烟自身两处断言笔误被真实页面执行抓出并修正：GRUB 源文该行是
  `Memory test (memtest86+ 6.00)`（闭括号在版本号后），原标记
  `Memory test (memtest86+)` 不可能匹配；`toLocaleString('zh-CN')` 把
  1013 显示为 `1,013 B`，断言改为去逗号包含。均为测试侧问题，应用行为正确。
- `boot_keys_completed` 事件漏带 `menu_open_steps`，前端日志一度显示
  `第 6/undefined 步`；已补字段，横幅/状态本就取快照中的正确值。

---

## 六、余项 / 已知限制

1. **Docker Compose 构建/启动仍未在本沙箱实际执行**（环境无 docker CLI、无
   `/var/run/docker.sock`、无 root/sudo、禁止 user namespace，无法运行守护进程）。
   本轮已把核对做到等价强度：`docker-compose.yml` 经 PyYAML 解析且字段正确、
   `Dockerfile` 指令逐条核对；并用 **Dockerfile CMD 完全相同的 gunicorn 参数**
   （gthread / 1 worker / 8 threads，仅改绑 127.0.0.1:8014）跑通最终代码的
   全部 HTTP 用例、jsdom DOM 与两组试跑（`reports/container-entry-checks.txt`）。
   在有 Docker 的机器上请执行 `docker compose up --build` 做最终冒烟
   （预期 `http://localhost:8000` 打开页面，页面中部即「启动演练」面板，
   `docker compose ps` 健康；容器内 gunicorn 以 root 运行，无沙箱里的
   `/home/node/.gunicorn` 权限提示）。
2. 两轮演练引擎（`DrillEngine` 与 `BootDrillEngine`）都是**单进程单房间**的
   内存状态（契合演练台用途与 Compose 单 worker 设计；二者各自独立计数、
   互不影响）；若要多值班员同时演练或多副本部署，需要把状态外置
   （Redis/数据库）或启用会话粘性。
3. 网络层是**确定性步进模拟**：原演练每步一段、段长 ≤ cap；启动演练每步在
   菜单/按键（及结果画面）间按优先级分配同一预算，两路字节切片与偏移均为
   确定性计算；「旧连接迟到片段」固定取断线前最后 2 段。未建模真实 RTT、
   抖动、随机丢包/重传与 TCP 序号；「多久能看到/能否赶上」以步数和可设的
   自动间隔秒数表达，不是对真实 BMC 通道的实测时延。
4. 前端已通过 jsdom 执行真实代码做交互验证（含新面板全部按钮与两条试跑路径），
   但未做真实浏览器截图/视觉回归；深色终端、双终端与响应式布局建议人工在
   浏览器里过一眼（Chromium/Firefox 均可，无外部资源依赖）。
5. `tests/dom_smoke.js` 依赖可选的 `jsdom`（`npm install jsdom` 后由
   `run_checks.sh` 自动检测运行；未安装时跳过）。其余测试仅依赖 Python 标准库
   （引擎单测甚至不需要 Flask）与 Node 内置能力。本沙箱实测用的隔离环境为
   `PYTHONPATH=/tmp/pylibs`（Flask/gunicorn/PyYAML）与
   `NODE_PATH=/tmp/jsdomenv/node_modules`（jsdom 24，npm 缓存需指到可写目录）。
6. 按约定未执行 git commit；全部改动位于工作区（基线归档的索引呈「暂存删除 +
   工作区未跟踪」状态，可用 `git status` 与 `git diff HEAD -- <file>` 核对）。

---

## 七、复测命令一览

```bash
# 一键全套（自动起 8013 服务，结束自动清理；含两轮全部 Python/Node/DOM 测试）
./tests/run_checks.sh
# 若系统 Python 无 Flask：先把 Flask/gunicorn 装到隔离目录，再
# PYTHONPATH=<site-packages> NODE_PATH=<jsdom node_modules> ./tests/run_checks.sh
# 可指定端口：PORT=8015 ./tests/run_checks.sh

# 原演练 HTTP 端到端 9 用例（先另开终端：PORT=8013 python3 app.py）
BASE_URL=http://127.0.0.1:8013 python3 tests/test_drill_http.py

# 启动演练引擎单测 11 例（无需服务、无需 Flask）
python3 tests/test_boot_drill.py

# 启动演练 HTTP 端到端 5 例（需先启动服务）
BASE_URL=http://127.0.0.1:8013 python3 tests/test_boot_drill_http.py

# 前端装配器 Node 测试（零依赖）
node tests/test_receiver.js
node tests/test_bootdrill.js

# 两轮命令行场景走查（输出即实测记录）
python3 tests/curl_scenario.py
python3 tests/boot_drill_scenario.py          # 两组规定试跑 + keys_first 对照，25 条断言

# jsdom DOM 冒烟（需先 npm install jsdom；指向已启动的服务）
NODE_PATH=<jsdom 的 node_modules 路径> BASE_URL=http://127.0.0.1:8013 node tests/dom_smoke.js

# 容器（在有 Docker 的机器上；本沙箱无守护进程，未实际执行）
docker compose up --build
# 容器入口等价验证（无 Docker 时）：用 Dockerfile 同款参数启动
PYTHONPATH=<flask 所在路径> python3 -m gunicorn \
  --worker-class gthread --workers 1 --threads 8 --bind 127.0.0.1:8014 app:app
```
