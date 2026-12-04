# 带外管理网限速 · 服务器开机画面演练台（Flask）

带外管理网（BMC/IPMI 通道）被限速后，值班员最关心的问题是：**按当前限速节奏，还要多少步、多久才能看到服务器的开机画面？**
本项目用一个 Flask 演练页把这件事变成可操作、可记账、可复测的模拟：

- 内置 **5 幅可切换的中文文本开机画面**（BIOS POST、RAID 自检、GRUB 菜单、Linux 内核日志、登录提示符，均为 UTF-8 文本）；
- 网页可设置**每步字节上限**并手动「推进一步」（也可开自动推进 + 每步间隔）；
- 后端按原始 UTF-8 字节把画面**切成段**下发（多字节汉字可能被切在段边界），浏览器按段收入装配缓冲，**收齐整幅后才整体解码、整屏显示**；
- 传输中途出现新画面时，两种策略都可演练：
  - `drain`：**发完旧画面再追最新**（旧幅完整上屏后接力最新幅，旧字节不作废）；
  - `preempt`：**放弃旧画面改发最新**（旧幅已发残片立即计入「累计作废已发字节」，新幅从字节 0 重新装配，残片绝不拼入下一幅）；
- **断线即停发**，最后一幅完整画面在终端上打「旧画面」徽章；断线时未收齐的残片已发字节计入作废；
- **重连后当前画面从第 0 字节重传**，连接世代 `conn_id` +1；旧连接管道里的迟到片段（确定性模拟为旧连接最后两段）到达浏览器时按 `conn_id`/`gen` 被拒收并计数；
- 页面给出**每步实发字节明细表**（步骤/时间/连接/画面/段序/偏移/本段字节/累计字节/备注）、**累计作废已发字节**与作废原因表、累计实发、拒收段数，以及「剩余字节 ÷ 每步上限 ≈ 还需步数/秒」的工期估算；
- 提供可启动的 **Docker Compose** 配置；配套 HTTP 端到端测试、前端装配器 Node 测试与 jsdom 全流程 DOM 冒烟。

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
| 可启动的 Docker Compose | `Dockerfile`（python:3.12-slim + gunicorn gthread 单 worker 8 线程 + healthcheck）、`docker-compose.yml`（8000 端口映射、健康检查、重启策略）、`.dockerignore`、`requirements.txt` |
| 实测中途换画面、断线重连 | 9 个 HTTP 端到端用例 + 命令行场景脚本 + jsdom 真实点击全流程，全部通过（见第四节） |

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
│   ├── screens.py             # 5 幅内置 UTF-8 开机画面与元数据
│   └── engine.py              # 演练引擎：分段/世代/策略/记账/断线重连/迟到片段
├── static/
│   ├── index 资源由 templates 提供
│   ├── receiver.js            # 浏览器分段装配器（UMD，可被 Node 直接测试）
│   ├── app.js                 # 页面主逻辑：API 编排、接收/拒收、渲染、自动推进
│   └── styles.css            # 深色 NOC 控制台主题
├── templates/
│   └── index.html             # 演练页结构
├── tests/
│   ├── test_drill_http.py     # 9 个 HTTP 端到端用例（stdlib + unittest）
│   ├── test_receiver.js       # 前端装配器 Node 测试（6 组）
│   ├── dom_smoke.js           # jsdom 真实 DOM 全流程点击冒烟（可选依赖）
│   ├── curl_scenario.py       # 命令行两大场景走查脚本（输出可作实测记录）
│   └── run_checks.sh         # 一键：起服务 → HTTP 测试 → Node 测试 → DOM 冒烟
└── reports/                   # 实测原始输出与服务日志
    ├── final-checks.txt       # 最终全套检查输出（9+6+8 全过）
    ├── curl-scenario.txt      # 换画/断线重连场景完整 transcript
    ├── dom-smoke.txt          # jsdom 冒烟通过记录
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
| POST | `/api/reset` | 重置整个演练会话（新 session、conn#1、默认 cap 96、清空账目） |

段对象：`{conn_id, gen, screen_id, seq, offset, length, data_b64}`；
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

---

## 六、余项 / 已知限制

1. **Docker 构建未在本沙箱实际执行**（环境无 Docker）。Compose/Dockerfile 已做
   静态校验并用同款 gunicorn 命令验证了应用入口；在有 Docker 的机器上请执行
   `docker compose up --build` 做一次最终冒烟（预期 `http://localhost:8000`
   可打开页面，`docker compose ps` 健康）。
2. 引擎为**单进程单演练房间**的内存状态（契合演练台用途与 Compose 单 worker
   设计）；若要多值班员同时演练或多副本部署，需要把 `DrillEngine` 状态外置
   （Redis/数据库）或启用会话粘性。
3. 网络层是**确定性步进模拟**：每步一段、段长 ≤ cap；「旧连接迟到片段」固定
   取断线前最后 2 段。未建模真实 RTT、抖动、随机丢包/重传与 TCP 序号；
   「多久能看到」以步数和可设的自动间隔秒数表达，不是对真实 BMC 通道的实测
   时延。
4. 前端已通过 jsdom 执行真实代码做交互验证，但未做真实浏览器截图/视觉回归；
   深色终端与响应式布局建议人工在浏览器里过一眼（Chromium/Firefox 均可，
   无外部资源依赖）。
5. `tests/dom_smoke.js` 依赖可选的 `jsdom`（`npm i jsdom` 后由
   `run_checks.sh` 自动检测运行；未安装时跳过）。其余测试仅依赖 Python 标准库
   与 Node 内置能力。
6. 按约定未执行 git commit；全部改动位于工作区（`git status` 可核对）。

---

## 七、复测命令一览

```bash
# 一键全套（自动起 8013 服务，结束自动清理）
./tests/run_checks.sh

# 仅 HTTP 端到端（先另开终端：PORT=8013 python3 app.py）
BASE_URL=http://127.0.0.1:8013 python3 tests/test_drill_http.py

# 仅前端装配器测试（零依赖）
node tests/test_receiver.js

# 命令行场景走查
python3 tests/curl_scenario.py

# jsdom DOM 冒烟（需先 npm install jsdom；指向已启动的服务）
NODE_PATH=<jsdom 的 node_modules 路径> BASE_URL=http://127.0.0.1:8013 node tests/dom_smoke.js

# 容器
docker compose up --build
```
