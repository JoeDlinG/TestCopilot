# AITestLab — 项目工作记录

> 记录从项目启动到当前的所有关键工作、里程碑和技术决策。

---

## 2026-12-05: 品牌图标 + 关闭界面即退出后台 + 启动最小化（v2.3.18）

### 范围

本版是一次「桌面使用体验」收口，三项都是用户直接提出的问题：

1. **软件图标仍是旧的红色方框波形图**，与界面里的 TestCopilot 标识不一致；
2. **关掉界面窗口后后台进程还在跑**，`AITestLab.exe` 与 8000 端口不释放，下次启动会被
   「已有实例」逻辑接管，看起来像新版本没生效；
3. **启动后黑色控制台窗口抢在前台**，像启动失败。

分支 `TestCopilot_LabApp`。三项改动不涉及业务逻辑，但触及打包链路（spec / NSIS / 静态资源），
因此按 SOP 重新打包并做安装版冒烟。

### 1. 应用图标改为 TestCopilot 品牌标识

| 项 | 改前 | 改后 |
|---|---|---|
| exe 图标 | `backend/static/aitestlab.ico`（红色圆角方块 + 白色波形，`make_icon.py` 生成） | `backend/assets/app.ico`（石墨底 + 仪器蓝括号 + 琥珀对勾，16/20/24/32/40/48/64/128/256 九档） |
| 安装/卸载向导图标 | `static\aitestlab.ico` | `assets\app.ico` |
| 桌面/开始菜单快捷方式 | 依赖 exe 图标缓存 | `CreateShortcut` 显式传 `IconFile` + index 0，覆盖旧缓存 |
| 浏览器标签 / app 窗口任务栏 | `logo-32.png`（旧标记） | `logo-32/64/180.png` + `apple-touch-icon.png` 全部由同一母版重出，`index.html` 声明三个尺寸 |

- 品牌母版来自 `docs/brand/testcopilot-mark.svg`（viewBox 48，stroke 6，`#2296C4` + `#E8A33D`），
  但 `docs/brand/` 在 `.gitignore` 里，干净 clone 拿不到。因此 `backend/make_icon.py` 改为
  **用 Pillow 按 SVG 几何直接描边绘制**（拐角按 8px 半径采样、圆头端帽、8× 超采样后降采样），
  产物 `assets/app.ico` 与 favicon 全部可从仓库内脚本重现，不依赖浏览器或设计目录。
- 图标放 `backend/assets/` 而不是 `backend/static/`：`static/` 是 vite 构建产物目录，会被
  `cp -r frontend/dist/*` 覆盖/清理，把图标放那里等于让「最后一次构建」决定品牌。
- 顺带修掉两个隐患：`backend/static/aitestlab.ico` 是旧图标残留（构建后不会被清理）；
  快捷方式若不显式给图标，Windows 会沿用改名前的缓存图标，重装后仍显示旧的。

### 2. 关闭 / 退出界面时自动结束后台进程

新增 `backend/app/core/session_guard.py` + 四个接口，前端 `hooks/useUiSession.ts` 负责握手。

| 信号 | 时机 | 服务端处理 |
|---|---|---|
| `POST /api/system/ui-attach` | 页面加载（每次加载新 sid） | 会话入集合，解除「待退出」 |
| `POST /api/system/ui-heartbeat` | 每 4s + `visibilitychange` | 刷新时间戳 + 上报 hidden |
| `POST /api/system/ui-detach` | `pagehide`（`sendBeacon`） | 会话出集合；集合空则计时 |
| `POST /api/system/shutdown` | 顶栏「退出软件」+ Popconfirm | 0.35s 后 `os._exit(0)`（先落 clean-exit 标记） |

退出判定（三条，互不干扰）：

- **窗口关闭**：集合空且持续 `DETACH_GRACE=8s` → 退出。**刷新不会**：旧页 detach 后，新页在 8s 内
  attach，计时清零 —— F5 是白屏的第一处置手段，绝不能把服务端带走。
- **浏览器崩溃**：可见会话心跳中断 `STALE_GRACE=90s` → 退出。
- **最小化不退出**：Chromium 会把隐藏页的定时器节流到约 1 次/分钟，所以 hidden 会话**豁免**超时判定；
  窗口在最小化状态下被关闭时仍会触发 `pagehide`，走第一条规则。

三个实现细节属于「踩过才知道」：

- **心跳不能复活已 detach 的会话**：`pagehide` 前发出的最后一次心跳可能后到，若允许未知 sid 重新入集合，
  关闭动作会被它抵消，进程要多活 90s 才退。因此未知 sid 的心跳一律忽略；从 bfcache 恢复的页面改用
  `pageshow(persisted)` 显式重新 attach。
- **系统休眠不算「UI 死了」**：看门狗自己发现本轮 tick 间隔 > 5×周期时，说明机器睡过，本轮测量作废并
  把所有会话时间戳重置，避免合盖一夜、开盖即退。
- **只在真正开了窗口时才武装**：`run.py` 仅在非 `AITESTLAB_NO_BROWSER` 时写 `AITESTLAB_UI_SESSION=1`，
  所以 TestClient 单测、无头 E2E、重启/更新助手都不受影响；`AITESTLAB_UI_SESSION=0` 可显式关闭。

配套：`AITESTLAB_NO_RELOAD=1` 让开发模式关掉 uvicorn 热重载。否则 reloader 会在守卫退出子进程后
立刻把子进程拉起来，"关窗口" 永远退不掉 —— 这也是 E2E 最初两轮 flaky 的真因。

前端顶栏新增「退出软件」（`PoweroffOutlined` + Popconfirm，危险色），退出后提示「后台服务已退出，
请关闭当前窗口」并尝试 `window.close()`。文案入 `messages.ts` 中英双份，未新增硬编码中文。

### 3. 启动后自动最小化后台窗口

`run.py::_minimize_console()`：仅 Windows + 冻结包生效，`GetConsoleWindow()` + `ShowWindow(hwnd, 6)`
（`SW_MINIMIZE`）把控制台收到任务栏，同时 `SetConsoleTitleW("AITestLab 后台服务 · 关闭界面窗口即自动退出")`
说明这块黑窗口是什么、什么时候会自己消失。开发模式与无头运行不改窗口状态。

### 验证

| 套件 | 结果 |
|---|---|
| `Test/test_session_guard.py`（新增，注册 `run_all.sh`） | 28 项 PASS：三条判定规则 + 刷新/多标签/休眠/迟到心跳 + 四个接口（含 `sendBeacon` 的 `text/plain` 体）+ 源码契约 |
| `Test/e2e_ui_lifecycle.py`（新增，真实 Chromium + 真实进程） | 12 项 PASS：刷新 12s 后仍健康；关窗口 8s 后进程退出且端口释放；隐藏 12s 不退、再关仍退；点「退出软件」确认后退出 |
| `npm run build` | `tsc` 通过；i18n 守门 223 = 基线 223；vite 30 chunk，0 个 2-环 |
| 全量回归 `Test/run_all.sh` | 32 套件、**0 FAIL**（29 PASS，3 套需工作区样例数据的报 data-skip，MG100 硬件套件 skip） |
| 安装版冒烟（`AITestLab-Setup-v2.3.18.exe` → `D:\AITestLab`） | exe 图标为品牌图标（`ExtractIconEx` 取图核对）；`/api/health` 返回 `2.3.18`；控制台标题为「AITestLab 后台服务…」且 `IsIconic=true`；关闭 UI 窗口后进程退出（7 项断言） |
| 真实启动路径（等同双击快捷方式） | 4 项 PASS：自行打开 UI 窗口 → 控制台已最小化 → 对窗口发 `WM_CLOSE`（等同点 ×）→ 进程退出 |

打包期发现并修掉一个只在冻结包里才暴露的缺陷：`SetConsoleTitleW` 是 **kernel32** 的导出，
错误地写在 `user32` 上时源码运行不报错（开发模式本就不执行该分支），冻结包里直接
`function 'SetConsoleTitleW' not found`，标题没设成功。已改正，并在 `test_session_guard.py`
加了 `kernel32.SetConsoleTitleW` 的源码契约断言，防止再次写错 DLL。

另一个坑：`/api/system/ui-*` 与 `/api/system/shutdown` 必须注册在 SPA catch-all **之后**
且用 `POST`。catch-all 只声明 `GET/HEAD`，Starlette 会记住「路径匹配但方法不匹配」的部分匹配，
只有存在全量匹配时才用 405 兜底，所以这些 POST 仍能正确命中 —— 但把它改成 GET 就会退回 index.html。

### 口径

- 版本四处统一 `2.3.18`（`config.py` / `aitestlab.nsi` / HISTORY 本章 / KANBAN 抬头），
  NSIS 仍保留 UTF-8 BOM + `Unicode true`。

---

## 2026-12-05: 非全屏窗口布局修复 + AI 助手 CAN DBC 支持（v2.3.17）

### 范围

本版合并两项交付：**Issue #36**（非全屏缩放后按钮/对话框越界）+ **Issue #35**（AI 助手一等 `.dbc`
附件与 DBC 解析 Skill）。前者按用户备注「遍历其他窗口」，用真实浏览器审计扫描全部页面，而不是只修
截图里的 AI 助手工具栏；后者把 DBC 从「独立数据库页」接入 AI 对话与用例生成全链路。分支
`TestCopilot_LabApp`，提交 `59ce348`（布局）→ `da0319d`（DBC AI）→ 本版版本 bump 与打包。

### Issue #36｜非全屏缩放后控件越界

| 问题 | 修复 |
|---|---|
| AI 助手工具栏「查询数据库」被窗口右缘截断、「生成测试用例/发送」不可见 | 工具栏与标题行拆为可换行 flex 组；模型/技能 Select 可收缩（去掉固定 `minWidth:260`）；`data-testid="chat-toolbar"` 便于回归 |
| 顶栏极窄窗口溢出 | `AppLayout` Header 改自适应高度 + `flexWrap`，两处 `<Space wrap>` |
| 调试终端整页横向滚动 | 去掉整页 `minWidth:860`，三列可收缩，终端工具栏/命令输入行可换行 |
| 模型配置操作按钮被挤出卡片 | 裸 `<Table>` 改 `DataTable` + 6 列显式宽度 + `scrollX=1200` |
| 表格内控件压到右邻列 | 全站 14 处 antd `<Table>` 补 `scroll.x`（遵守 `docs/FRONTEND_TABLE_SPEC.md`） |
| 弹窗页脚按钮被挤出视口 | `.ant-modal-body { max-height: calc(100vh - 260px); overflow-y:auto }`，弹窗打开时 resize 仍留在视口内 |
| 其他窗口遍历 | 会话侧栏改可收缩；设备/插件/用例/执行/日志/报表/项目/看板/执行计划/技能/插件编辑/DBC 等页面统一补 `flexWrap`；slash 菜单限高并可滚动 |

- 新增 `Test/e2e_responsive_layout.py`：真实 Chromium，16 路由 × 3 视口 + 工具栏 resize（1100/900/760）
  + slash 菜单 + 技能下拉 + 4 页弹窗（含「弹窗打开时 resize」），断言控件不越界、无页级横向滚动、
  弹窗不超视口；合法滚动容器白名单 + `text-overflow:ellipsis` 排除误报。**189 PASS / 0 FAIL**。
- 新增 `Test/test_responsive_layout.py`（注册 `run_all.sh`）：7 类源码契约守门（space-between 可换行、
  工具栏 testid、Select 可收缩、菜单限高、无整页大 minWidth、全部 Table 有 scroll.x、弹窗高度封顶、
  浏览器套件存在），防逻辑退化后被覆盖。

### Issue #35｜AI 助手 CAN DBC 支持

| 需求 | 实现 |
|---|---|
| FR1 `.dbc` 一等文件类型 | 附件选择器加 `.dbc`；附件自动导入持久化 DBC 库，成功/复用/编码/失败反馈可读，附件区标记「已导入」；响应无文件记录不再提示成功 |
| FR2 DBC 查看入口 | AI 助手新增 DBC 页签，与「DBC 数据库」页共用 `components/dbc/DbcViewer.tsx`；文件列表（名称/大小/时间/报文数/信号数/删除）、报文列表（CAN ID + 帧型/DLC/发送节点/信号数）、信号详情（起始位/位长/字节序/符号/系数/偏移/量程+单位/枚举表/备注）；按报文名、CAN ID、信号名搜索；说明 `物理值 = 原始值 × 系数 + 偏移` |
| FR3 DBC 解析 Skill | 新增内置 Skill `__builtin_dbc`（导入后自动启用）+ `services/dbc_ai.py`；`GET /api/dbc/resolve` 跨文件按报文名/CAN ID/信号名定位，命中带来源文件，同名歧义列候选；对话只注入真实定义，未导入 DBC 明确禁止编造 |
| FR4 自然语言生成用例 | 生成前确定性校验：未导入 / 报文不存在 / 歧义 / 超量程 / 枚举未定义一律拒绝且不调模型；歧义弹候选后带 `dbc_message_id` 重跑；结果标 `dbc_source` 来源文件与报文，冲突解析项标 `dbc_warnings` |

- 窄窗口适配：DBC 详情用可折叠报文卡片 + 自适应信号卡片替代宽表格，避免 AI 页签内横向截断（遵守 #36 约束）。
- 新增 `Test/test_dbc_ai_skill.py`（定位/歧义/拒绝/留痕/HTTP 契约，注册 `run_all.sh`）；
  新增 `Test/e2e_dbc_ai.py`（真实 Chromium：附件导入、页签浏览、搜索、拒绝、候选选择）**26 PASS**；
  `Test/test_dbc_ui_contract.py` 断言迁移到共享组件并新增 AI 助手 DBC 契约。

### 验证

| 项 | 结果 |
|---|---|
| `Test/e2e_responsive_layout.py`（#36） | **189 PASS / 0 FAIL**（#35 新增页签后复测仍全绿） |
| `Test/e2e_dbc_ai.py`（#35） | **26 PASS / 0 FAIL** |
| 后端回归（28 套件） | **28 PASS / 0 FAIL** |
| `npm run build`（tsc + i18n-guard + vite） | 通过；分包 0 个 2-环；i18n 硬编码中文 222 ≤ 基线 223 |
| DBC 解析正确性 | `test_dbc_import_and_parse`（cantools 交叉校验）全 PASS |
| 安装版 | `AITestLab-Setup-v2.3.17.exe` 重新打包，覆盖 #36 + #35 全部改动 |

### 说明

- **Issue #36 已关闭**（completed）；**Issue #35 在本版打包后关闭**（AC8 要求安装版与 Web 端一致）。
- 未涉及 CAN 硬件实机收发、BLF/ASC 解析、DBC 编辑写回（均为非目标）。
- 版本口径四处统一 `2.3.17`：`backend/aitestlab.nsi` 的 `APP_VERSION`、`backend/app/core/config.py`
  的 `APP_VERSION`、本记录与看板抬头、运行时 `/api/health`；NSIS 保持 UTF-8 BOM + `Unicode true`。

---

## 2026-11-30: AI 生成测试用例时直接内置结果解析与判断（v2.3.16）

### 范围

此前 AI 生成的用例只有自由文本 `expected_result`，结构化解析规则（`config.parsers`）必须人工在
「解析配置」里配。本轮让 AI 在生成阶段就把解析项与判断条件写进步骤，导入后运行时与代码生成器
**自动**按该规则解析应答并判定——无需人工再配一次。执行引擎（`response_parser` /
`execution_service` / `codegen_service`）本已原生支持 `config.parsers`，**本轮未改动任何运行时代码**，
全部改造集中在生成侧，并保留对 LIN / 以太网等总线平滑扩展的能力。

### 设计：可扩展、不动运行时

| 决策 | 说明 |
|---|---|
| 单一扩展点 | 新增 `backend/app/services/parser_spec_service.py`：`BusAdapter` 契约 + `ParserSpecRegistry` 注册表 + 通用归一化/校验 + 样例回放 |
| 总线可插拔 | 注册表内置 `generic` / `can`(DBC) / `lin` / `ethernet`；新总线只需 `register(新Adapter())`，不改归一化代码、不改运行时 |
| 向后兼容 | ParserSpec 顶层字段（`name/data_type/start/length/unit/hex_field/conditions` 与 DBC 的 `byte_order/is_signed/factor/offset`）保持在运行时读取的原位置；总线来源放 `source.bus` 元数据，运行时忽略未知字段 |
| 防幻觉 | 归一化丢弃畸形 spec；生成末尾用**同一解析引擎**回放，把会失败的项标 `_review.needs_review` 供人工确认 |

### 改动文件

| 文件 | 内容 |
|---|---|
| `backend/app/services/parser_spec_service.py`（新增） | 总线适配器注册表（CAN/LIN/Ethernet 均可注册即插）；`normalise_parser_spec(s)` 通用校验（data_type/unit/length/start/conditions 数值、factor/offset 有限性、DBC byte_order）；`build_bus_signal_context(db)` 通过适配器把真实 DBC 信号注入 AI 上下文；`flag_parser_reviews()` 样例回放标记 |
| `backend/app/services/ai_service.py` | `generate_test_cases` prompt 增加「结构化解析项」契约（含 bus-agnostic 措辞、禁止编造位偏移）；`_normalize_test_cases` 保留并归一化步骤的 `parsers`，同时保留 flow_type/condition/loop/delay 字段；调用真实总线信号上下文 + 防幻觉标记 |
| `backend/app/services/testgen_service.py` | `_description_to_flow` 把步骤 `parsers` 写入节点 `config.parsers`（普通 action 与 loop body 两种节点）——与人工配置走**同一存储槽**，运行时/代码生成器立即生效 |
| `Test/test_ai_parsers.py`（新增） | 7 组门禁：prompt 契约 / 归一化 / 流程落地 / schema 容忍 / 总线扩展注册 / 防幻觉回放 / AI JSON→流程→运行时全链路 |
| `Test/run_all.sh` | 注册 `test_ai_parsers` 套件 |
| `HISTORY.md` / `KANBAN.md` | 本记录与看板同步 |

### 验证

| 项 | 结果 |
|---|---|
| `Test/test_ai_parsers.py` | **34 PASS / 0 FAIL**：含 CAN/LIN/Ethernet 注册扩展、未知总线回退 generic、畸形 parsers 丢弃、越界 offset 被回放标记、运行时 `parse_all` 对范围内值判 PASS / 超范围判 FAIL |
| `bash Test/run_all.sh` | **26 套件 PASS**（新增 `test_ai_parsers`）+ 4 data-SKIP + 1 hardware-SKIP，exit 0 |
| `npm run build` | tsc + i18n-guard + vite build 通过 |
| lint / 语法 / 导入 | 0 错误；`ast.parse` 与模块导入全部通过 |

### 说明

- 前端无需改动：导入接口以裸 `dict` 接收并整体透传，AI 产出的 `parsers` 原样进入 `testgen_service`；
  schema 的 `parsed: Dict[str, Any]` 与 `TestStep.parameters: Dict[str, Any]` 本就是开放式结构。
- DBC 联动：AI 生成时由 CAN 适配器查询已导入的 DBC 信号作为 prompt 上下文，模型基于真实信号产出
  `byte_order/is_signed/factor/offset`，避免编造。将来接入 LIN/以太网只需实现其适配器并注册。
- 版本口径：`APP_VERSION` 升至 `2.3.16`（NSIS / HISTORY 首章 / KANBAN 抬头 / 运行时 `/api/health` 同步）。

---

## 2026-11-28: DBC 导入「成功但空白」全链路修复 + exe 独立窗口（v2.3.15）

### 范围

用户反馈：DBC 文件导入提示「导入成功」，但 DBC 列表、文件详情与「解析配置 → 从 DBC 信号生成」
全部空白。本轮按「上传 → 落库 → 列表/详情读取 → ParserSpec 生成 → 解析配置保存 → 重开持久化」
逐段取证，定位为**前端响应解包契约不一致**，不是 DBC 解析或数据库写入问题；同时按需求把 exe 启动
的 UI 改为独立窗口，不再与用户日常浏览器窗口合并或复用标签页。

### 根因（导入成功却是空界面）

| 层 | 事实 |
|---|---|
| 后端 | Issue #24 新增的 `/api/dbc/*` 返回**裸载荷**：list 是 JSON 数组，detail / parser-spec / upload 是裸对象；其余路由统一返回 `{code:0,message:"success",data:...}` 信封 |
| 前端 | `Dbc.tsx` / `DbcSignalPicker.tsx` 沿用 `extractItems()` 与 `res.data`。前者只认信封，裸数组一律回退 `[]`；后者在 axios 层已是响应体，再取 `.data` 得到 `undefined` |
| 实际结果 | 上传接口 200、SQLite 里确有记录（合成 fixture 3 报文 / 12 信号），但列表渲染 `[]`；解析配置弹窗同样拿不到文件，无法生成 ParserSpec |
| 放大因素 | HTTP 200 被当成成功凭据，接口没返回文件记录、列表刷新失败都不会报错；已挂载的弹窗不会重拉列表，必须重挂载才看得见新文件；空 ParserSpec 会被写入一条空白解析行 |

### 修复

| 文件 | 内容 |
|---|---|
| `frontend/src/services/apiHelper.ts` | 新增 `unwrapPayload()`：兼容裸数组 / 裸对象 / `{code,data}` / `data.items`，非零 `code` 抛错而不是静默吞成空结果；新增 `extractItemsCompat()` 列表版。原 `extractItems()` 保留，其他页面不受影响 |
| `frontend/src/pages/Dbc.tsx` | 列表 / 详情 / 复制 ParserSpec 全部改走兼容解包；`loadFiles()` 返回新行供导入后核对；上传必须拿到 `id` 才提示成功，重复导入、空结果、列表未同步分别给明确提示；广播 `aitestlab:dbc-changed` |
| `frontend/src/components/DbcSignalPicker.tsx` | 同样改兼容解包并校验 `messages` 数组 / ParserSpec 非空；监听 `aitestlab:dbc-changed` 即时刷新，拒绝插入空白解析行 |
| `frontend/src/i18n/messages.ts` | 新增 3 组中英提示（重复导入 / 空结果 / 列表未同步）；i18n 基线 222 → 223 |
| `backend/run.py` | 新增 `_browser_candidates()` / `_open_app_window()`：优先用 Chromium 系 `--app=<url>` + 独立 `--user-data-dir=<data>/BrowserProfile` 拉起专属进程与窗口；找不到浏览器时回退 `webbrowser.open(new=1)` → OS 关联 → `cmd /c start`。`AITESTLAB_APP_WINDOW=0` 退回旧行为，`AITESTLAB_BROWSER_EXE` 可指定浏览器 |
| `.gitignore` | 忽略 `BrowserProfile/`（运行时浏览器 profile，不入库） |
| `Test/run_all.sh` | 注册本版新增的 `test_dbc_ui_contract` 套件 |

**独立窗口为什么必须用独立 profile**：Windows 上用默认 profile 打开 URL 会把请求交给**已经在运行**的
Chrome/Edge 进程，结果只是在用户现有窗口里多开一个标签页；`--user-data-dir` 指向专属目录后才会创建
属于 AITestLab 的独立进程与窗口。实机命令行取证：
`msedge.exe --app=http://127.0.0.1:8123/ --user-data-dir=...\AITestLab\BrowserProfile`。
首启「轮询 `/api/health` 就绪后再开窗」「端口协商」「探活绕开系统代理」三条既有铁律未改动。

### 验证

| 项 | 结果 |
|---|---|
| `Test/test_dbc_ui_contract.py`（本版新增） | **全 PASS**：裸数组 / 裸对象 / 信封 / `data.items` 四类解包、非零 code 抛错、导入后核对新行、重复导入区分、事件广播与监听、空 ParserSpec 拒绝、i18n 双语键；独立窗口的 `--app=` / 独立 profile / opt-out / 健康轮询 / 降级路径全部断言 |
| `Test/e2e_dbc_ui.py`（本版新增，真浏览器） | **PASS**：Playwright 以 `locale=zh-CN` 渲染真实 React 页面，通过隐藏 file input 导入唯一 DBC → 列表出现新行 → 详情显示报文与信号 → 「从 DBC 信号生成」写入解析配置 → 保存 → 重开页面仍在；双语文案断言兼容。每次生成唯一 DBC 内容以绕过内容哈希去重；不挂进 `run_all.sh`（保持无浏览器 / 无硬件依赖） |
| `bash Test/run_all.sh` | **26 套件 PASS / 3 data-SKIP / 1 hardware-SKIP，exit 0**（本版新增 1 套件；真实厂商素材缺失时按设计 SKIP） |
| `npm run build` | tsc + i18n-guard（A 类基线 223 / B 类零容忍）+ vite build 通过；chunk 依赖图无 2-环 |
| 安装版真机冒烟 | `AITestLab-Setup-v2.3.15.exe`（62,858,537 B）静默安装 rc=0 → 启动安装版 → `/api/health` 返回 `2.3.15` / `degraded=false`；`GET /` 200 且含 hashed entry；`/api/plugins/discovered` 实到 4 个电源插件；DBC 上传 / 列表 / 打包版表格渲染全部通过且无未捕获 JS 异常；独立窗口进程取证含 `--app=` 与专属 `BrowserProfile`；结束后关闭进程 |
| 版本口径 | `APP_VERSION` / NSIS `!define APP_VERSION` / HISTORY 首章 / KANBAN 抬头 / 运行时 `/api/health` 统一 `2.3.15` |

### 发布口径与说明

- 本轮提交**只含代码、文档与测试**：8 个修改文件 + 2 个新增测试；手册 PDF、安装包 exe、
  真实厂商 DBC/ASC/BLF 素材、`.build_tmp/` 诊断截图与临时 DBC 均不入库，提交前逐文件核对暂存区。
- 版本 bump 到 `2.3.15`；**本版已重新打包** `backend/dist/AITestLab-Setup-v2.3.15.exe`
  （62,858,537 B，vite build → 拷 static → PyInstaller onedir → NSIS），真机冒烟全部 PASS。
  安装包与 `backend/dist/`、`build/`、`backend/static/`、`frontend/dist/` 均不入库，通过 Release 分发；
  厂商设备驱动（PCAN-Basic、USB 转串口）无法打包，需用户自装。
- 已关闭 GitHub **Issue #24**（`state=closed` / `state_reason=completed`）：评论附 D1–D7 验收对照、
  cantools 交叉数据、v2.3.15 全链路验证与仍存限制。
- 未做：未把 `/api/dbc/*` 后端统一改成信封响应（前端兼容两种形态，避免破坏已有调用方）；
  未改其他 GitHub Issue 状态；未给 DBC 页面补独立分页 / 虚拟滚动。

---

## 2026-11-28: 四品牌可编程直流电源插件 + 串口/LAN 接口链路回归（v2.3.14）

### 范围

按厂商官网手册新增 4 个常用可编程直流电源协议插件：ITECH（需求写「ITEC」，按品牌
**ITECH / 艾德克斯**实现）、TDK-Lambda、Chroma 致茂、Keysight 是德科技；默认支持
**RS-232 / RS-485 串口**与 **LAN TCP socket**。8 份官方手册 PDF 从厂商官网下载，
按发布决策**只在本地保留、不加入 public 版本库**；插件运行只依赖 Markdown 摘要，
不读取 PDF。同时补齐「真实 HTTP 链路」回归门禁，把接口切换类问题从「靠人肉点界面」
变成可自动复现的断言。

### 手册依据与出厂默认值

| 品牌 / 协议 | 覆盖机型 | 串口默认（手册） | LAN 默认（手册） | 命令差异 | 已下载官方手册 |
|---|---|---|---|---|---|
| ITECH `itech_dc_power` | IT6800 / IT6860A / IT6500 | 9600 · 8N1 · SCPI（IT6860A 6.1 节） | 选配机型，按 SCPI raw socket 取 5025 | `VOLT` / `CURR` / `OUTP` / `MEAS:VOLT?` / `SYST:ERR?` | IT6800 SCPI 中文、IT6860A 用户手册、IT6800 用户手册 |
| TDK-Lambda `tdk_lambda_dc_power` | GENESYS+ G+ / GH / GSP | 115200（可用 `SYST:BAUD` 改） | **TCP 8003**（LAN 接口手册原文），UDP 8005 | `OUTP:STAT` / `MEAS:VOLT?` | GENESYS+ 用户手册、Genesys LAN 接口手册 |
| Chroma `chroma_dc_power` | 62000P（62006P/62012P/62024P/62050P） | RS-232C 标准接口 | 以太网为选配卡 | `SOUR:VOLT` / `SOUR:CURR` / `CONF:OUTP` / `FETC:POW?` | 62000P 中文型录、中文数据手册 |
| Keysight `keysight_dc_power` | E36300 / N5700 | E36300 无原生 RS-232；带串口机型或 USB-串口适配器用此通道 | **SCPI socket 5025**（E36300 Users Guide 原文） | `INST:SEL {ch}` 多通道选择 | E36300 Users Guide |

命令与接口参数出处逐条写在各插件 docstring、`backend/plugins/manuals/<protocol>.md`，
手册清单与启用步骤见 `docs/DC_POWER_PLUGINS.md`。

### 实现

| 文件 | 内容 |
|---|---|
| `backend/app/services/scpi_power_transport.py` | 一份共享 SCPI 传输 mixin：串口经 `run_blocking` 走线程池、LAN 走 `asyncio` stream，共用 `_write_line` / `_flush_input` / `_read_line` 三原语；`asyncio.Lock` 防后台轮询抢走查询应答；`receive()` 立即返回 None。`send()` 支持 SCPI 字符串 / JSON 字符串 / `{"command","value","query"}` / `{"action","value"}`；语义错抛 `ValueError`（不断连）、断开与超时抛 `ConnectionError`（Issue #33 异常分类约束） |
| `backend/plugins/{itech,tdk_lambda,chroma,keysight}_dc_power_plugin.py` | 4 个独立插件，只保留 `COMMAND_MAP` + 品牌出厂默认值；`port` 只有 placeholder 无 default（避免硬编码串口号被持久化） |
| `backend/app/core/interfaces.py` | `PLUGIN_TRANSPORT_BINDINGS` / `PLUGIN_POLLUTION_TARGETS` 各登记 4 条；不登记则界面切 LAN 时 `config.transport` 永远停在 `serial`（Issue #11 复发点）。另保留 `brand_key` / `idn_expect` 私有签名键供协议污染自愈识别 |
| `backend/plugins/manuals/*.md`、`backend/plugins/skills/*.md` | 每品牌 1 份手册摘要 + 1 份 AI Skill，frontmatter 的 `protocol` 与插件 `protocol_name` 一致 |
| `docs/DC_POWER_PLUGINS.md` | 手册下载清单、命令差异表、架构要点、启用步骤、两套回归说明 |

### 实时 API 链路验证暴露的问题（均已复现取证 → 修复）

| 问题 | 根因 | 修复 |
|---|---|---|
| **P1** 界面设的串口参数被静默忽略 | 「配置接口」按 `INTERFACE_SPECS` 写入 `data_bits` / `stop_bits`，插件模板写的是驱动层键 `bytesize` / `stopbits`；`_connect_serial()` 优先读模板键，用户设 7E2 仍按 8N1 连接 | 改为优先读界面键、模板键仅作回退；补 4 品牌断言确认 7E2 真正下传到 pyserial |
| **P1** LAN 切回串口后波特率变错 | 切 LAN 时 `foreign_config_keys` 会清掉 `baudrate`；切回串口时界面显示通用规格默认 115200 并覆盖手册值（ITECH / Chroma / Keysight 应为 9600） | 串口绑定新增 `defaults.baudrate`，`apply_plugin_transport()` 用 `setdefault` 恢复（不覆盖用户显式值），四品牌按手册分别登记 9600 / 115200 |
| P2 `run_all.sh` 硬件 SKIP 计数报 0 | 无 MG100 时 `HARDWARE` 置空，汇总用 `${#HARDWARE[@]}` 当跳过数 | 独立记录 `HARDWARE_SKIPPED`，汇总如实输出 `1 hardware-skipped` |
| **P0** 安装包里 4 个插件全部从 `/api/plugins/discovered` 消失 | 插件由 `plugin_service._exec_module()` 从磁盘动态 exec，共享模块 `app.services.scpi_power_transport` 不在 PyInstaller 静态模块图内 → frozen 版 import 失败，扫描阶段只记 warning 后跳过，界面毫无提示 | `aitestlab.spec` 显式 `hiddenimports += ["app.services.scpi_power_transport"]`；`test_dc_power_plugins.py` 增加 spec 契约断言防复发；重打包后 xref 命中 13 处，安装版 discovered 实到 4 个插件 |

### 验证

| 项 | 结果 |
|---|---|
| `Test/test_dc_power_plugins.py` | **249 项断言 PASS / 0 FAIL**（纯 mock，无需硬件）：4 协议唯一性、schema 门禁、串口与 LAN 双通道收发、action→SCPI 品牌差异、界面串口参数下传、双向传输绑定与品牌波特率恢复、异常分类、手册/Skill 资产与 frontmatter |
| `Test/test_dc_power_api_chain.py`（本版新增） | **78 项断言 PASS / 0 FAIL**（真实 HTTP，需 `:8000`）：`discovered → install → enable → add-device → serial → LAN → 切回串口`，校验协议不被通用总线名覆盖、地址列镜像、旧接口键清理、手册波特率恢复；测试数据在 `finally` 全删，服务未启则 `[SKIP]` exit 0 |
| 运行时发现 | `/api/plugins/discovered` 实到 4 个新插件；安装 / 启用 / 建设备 / 接口切换全部 200，收尾 `plugins` 表剩 0 行 |
| `bash Test/run_all.sh` | **25 套件 PASS / 3 data-SKIP / 1 hardware-SKIP，exit 0** |
| `npm run build` | tsc + i18n-guard + vite build 通过；chunk 依赖图无 2-环 |
| 素材校验 | 8 份 PDF 全部为有效 PDF（约 25 MB，逐份校验 `%PDF` 头） |
| 安装包真机冒烟（本版新增） | `AITestLab-Setup-v2.3.14.exe` 静默安装 rc=0 → 启动安装版 → `/api/health` 返回 `2.3.14` / `degraded=false`；`GET /` 200 且含 hashed entry；`/api/plugins/discovered` 实到 4 个电源插件；结束后关闭进程 |
| 版本口径 | `APP_VERSION` / NSIS `!define APP_VERSION` / HISTORY 首章 / KANBAN 抬头 / 运行时 `/api/health` 统一 `2.3.14` |

### 发布口径与说明

- 本版**生成 Windows 安装包** `backend/dist/AITestLab-Setup-v2.3.14.exe`；exe 与
  `backend/dist/`、`build/`、`backend/static/`、`frontend/dist/` 均按既有约定不入库，
  通过 Release 分发。厂商设备驱动（PCAN-Basic、USB 转串口）无法打包，需用户自装。
- **手册 PDF 不入库**：`.gitignore` 排除 `docs/dc_power/manuals/*.pdf`；8 份 PDF 只在本地
  生成与保留。clone 后插件仍可用（运行只依赖 `backend/plugins/manuals/` 的 Markdown），
  `docs/DC_POWER_PLUGINS.md` 保留下载清单与出处。提交前逐文件核对暂存区，确认无 PDF /
  exe / 临时诊断脚本。
- 打包前已关闭本地 `:8000` 后端服务；验证阶段如需 live 检查会临时启动、结束后再次关闭。
- 未做：未改 GitHub Issue 状态；未为新插件生成独立 UI 配置页（复用「设备管理 → 配置接口」）。

---

## 2026-11-28: DBC 解析链路全面复核 + 真实 DBC/ASC/BLF 素材回归（v2.3.13）

### 范围

分支 `TestCopilot_LabApp`（远端 `d72a715`，v2.3.12）两轮复核：第一轮全仓复核并修复 DBC 链路，
第二轮把 `Test/dbc/` 下的真实素材接进测试入口。素材包括 GBK 编码的 X6S OTS CAN FD 矩阵
（28 报文 / 279 信号 / 144 个 VAL_ / DLC 8–64）、body_chassis 与 powertrain 的 DBC + Vector ASC +
二进制 BLF 三件套，以及合成的 mg100_demo.dbc/.log。原测试只认合成素材，真实 DBC 与日志完全未接入。

### 根因与修复（解析链路）

| 问题 | 根因 | 修复 |
|---|---|---|
| **P0** Motorola `@0` 信号全线解码错误 | DBC start 是 sawtooth 编号，标准实现先做 `linear = 8*(start//8) + (7 - start%8)` 再取位；旧代码把 start 当 MSB-first 线性索引。cantools 39.4.5 实测 StatusFlags 85/179、TorqueNm 26231/15300、CellTemp 123.9/55.6 | `dbc_parser.decode_signal` 按标准映射；修复后 8/8 信号与 cantools 一致 |
| **P0** 生成脚本与运行时解码分叉 | `codegen_service.PARSE_HELPER` 是复制实现：未知 byte_order 默认相反、factor 未归一化、字符串 factor 直接崩 | 同步全部解码规则与 `_to_bytes` / `convert` 边界 |
| **P0** 64-bit 信号数值错 27 处 | `raw * 1.0` 把 >2^53 的整数提升为 double 丢低位（实测 `16949912957570496541` → `...496512`）；cantools 在 scale/offset 为整数时用 int 精确算术 | `dbc_parser`、`codegen PARSE_HELPER` 在 factor/offset 均为整数值时走 `raw*int(f)+int(o)`；`ResponseParser.to_number` 保留 int 不再 `float()` 化。4 个真实 DBC 837 次比对修复前 27 差、修复后 0 差 |
| **P0** DB 生成的 ParserSpec 永久丢物理单位 | `_signal_to_dict` 写 `physical_unit`，`signal_to_parser_spec` 只读 `unit` | 字段契约统一，兼容两种信号字典形状 |
| **P0** VAL_ 枚举表被静默改坏 | choices 从 `List[Tuple]` 变 `List[dict]`，`for v,t in dict` 解包出 key → `{"value":"value","text":"text"}` | 按 shape 归一化；VAL_ 十六进制值一并支持 |
| **P0** NaN/Inf → 接口 500 | `factor=1e400` 进入响应体，Starlette `allow_nan=False` 渲染期抛错 | `_to_float` 有限化；上传接口映射 400 |
| **P0** cantools 交叉校验从未真正跑通 | fixture 复用器标记写反（`m0` / `M` 颠倒），cantools 拒绝加载 | 修正 fixture 并同步测试期望值 |
| P1 `[0\|0]` 占位被当成真实上下限 | vendor DBC 用 `[0\|0]` 表示未指定范围，却生成 `min=0/max=0` 判定 → 每帧都判 fail | `signal_to_parser_spec` 跳过 0/0 占位，不再生成 conditions |
| P1 HEAD 405 / float→string 崩溃 / import 无 rollback / 巨大 BO_ id 500 / GBK 变 U+FFFD / 无大小限制 | 静态路由仍用 `@app.get`；字符串转换只处理 bytes；SQLite INTEGER 溢出与编码探测缺失 | `main.py` 三处改 `@app.api_route(GET,HEAD)`；`response_parser` 补 float/兜底；`dbc_service` 加 rollback 与浮点清洗；`api/dbc.py` 加编码探测（返回 `encoding`/`warning`）、5 MiB 上限、异常映射 |
| P2 扩展帧 / 重复 BO_ ID / 前端契约 | 扩展帧显示为 `0x80000100`；重复 ID 的 CM_/VAL_ 注释错挂；前端缺 DBC 字段与空 spec 防御 | `can_id`/`is_extended` 拆分、注释按报文实例归属；`Dbc.tsx` / `DbcSignalPicker.tsx` / `ResultParserConfig.tsx` / `types/index.ts` 补齐 |

`frontend/scripts/i18n-baseline.json` 从 221 → 222 **不是本轮改动引入**：对比基线提交 `2eb43d0`
定位到新增的是 Issue #24 导航项的中文搜索别名 `'信号'`（与其他导航项同类），属合理例外，
用官方 `--update-baseline` 收口使构建门禁恢复通过。

### 日志处理与测试配置

| 问题 | 处理 |
|---|---|
| BLF 标准库静默读出 0 帧 | 两个 BLF 的 CAN_MESSAGE 位于顶层（缺 LOG_CONTAINER）、`header_version=0`、且 `dlc/flags` 字节写反；python-can 4.3.1 只解析容器内对象且只认 ver 1/2。未改用户原始二进制，新增容错 reader（兼容两种 header version / 字段顺序 / zlib 容器），并用 `can.BLFWriter` 生成合规副本证明标准库可读 |
| ASC 场景语义未校验 | Vector `base hex` 文本解析后按注释场景核对物理值：怠速 1000/900 rpm、2500 rpm@35 km/h、8→65 km/h 车速曲线、车门/灯光/转向角/制动 |
| 素材自身不一致（非代码缺陷） | body_chassis ASC 把转向灯写在 byte1，DBC 的 `TurnSignal` 定义在 byte0 bit2-3 → 该字段在转向场景恒 0；测试以 `note` 标注，不判 FAIL。要修应改 ASC 生成脚本 |
| `run_all.sh` 硬编码 `python3` | 本机 `python3` 是无 fastapi 的托管基础解释器，照它跑全线 `ModuleNotFoundError`。改为 `pick_python()`（`AITESTLAB_PYTHON` > `VIRTUAL_ENV` > 托管 venv > `.venv` > `python3`）+ 启动前依赖探测 |
| 场景断言过宽 | `"driver door opens"` 同时命中解锁与熄火两段注释（返回 3 帧）→ 收窄为 `"Car unlocked"` + `1 in values` |
| `*.log` 全局 ignore 挡住测试素材 | `Test/dbc/mg100_demo.log` 被忽略，clone 后 `test_dbc_log_e2e` 会直接 FAIL → `.gitignore` 加 `!Test/dbc/mg100_demo.log` 例外 |
| 真实素材缺失时误判 FAIL | `test_dbc_real_assets` 在素材不全时改为打印 `[SKIP]` 并 exit 0，与项目「无硬件/无数据 SKIP 而非 FAIL」约定一致 |

### 验证

| 项 | 结果 |
|---|---|
| cantools 权威交叉 | Motorola 8/8 一致；4 个真实 DBC 全信号 837 次比对修复前 27 处差、修复后 **0 差**（含 64 字节 CAN FD 帧、9 个 64-bit 信号） |
| `test_dbc_import_and_parse.py` | **102 PASS / 0 FAIL**（含 cantools 全量交叉、生成脚本真实 exec 数值比对） |
| `test_dbc_log_e2e.py`（合成 dbc + log） | **34 PASS / 0 FAIL**：7 帧、22 个信号三层一致、4 个截断帧优雅拒绝、19 次 cantools 比对 |
| `test_dbc_real_assets.py`（本轮新增） | **67 项断言 + 5130 次逐帧/逐信号比对，0 FAIL**：4 个 DBC 元数据/枚举/单位、临时 SQLite 导入 279 信号 / 80 单位 / 144 枚举、98 帧四层一致、ASC↔BLF 帧序列 0 差异、合规 BLF 重写可读、场景物理值 |
| `bash Test/run_all.sh` | **23 套件 PASS / 3 SKIP（workspace fixture 数据缺失）/ 1 SKIP（无 MG100 硬件），exit 0** |
| `npm run build` | tsc + i18n-guard + vite build 全过；28 chunks / 96 边，依赖图**无 2-环** |
| 版本口径 | `APP_VERSION` / NSIS `!define APP_VERSION` / HISTORY 首章 / KANBAN 抬头 / 运行时 `/api/health` 统一 `2.3.13` |

### 说明

- 本轮未生成新安装包（NSIS 产物不随本次提交分发），版本号仅同步四处口径供 `test_version_consistency` 校验。
- 真实 DBC/ASC/BLF 只作为 `Test/dbc/` 回归输入，不参与打包；缺素材时相关套件自动 SKIP。
- **发布口径**：目标仓库为 public，真实厂商矩阵与实车日志按发布决策留在本地（`.gitignore` 排除），
  只把合成的 `mg100_demo.dbc/.log`、测试代码与文档入库；clone 后真实素材套件自动 SKIP，其余套件照常 PASS。
- 3 个 workspace fixture SKIP 与 1 个 MG100 硬件 SKIP 都不是代码失败。

---

## 2026-11-24: 右侧抽屉标题改「运行 / 报告」（v2.3.12）

### 改动

把右侧输出抽屉（OutputDock）的标题从「输出 / 交付」改为「运行 / 报告」，与抽屉内两个页签「测试执行 / 输出报告」的语义对齐（运行=测试执行、报告=输出报告）。

| 文件 | 改动 |
|---|---|
| `frontend/src/components/layout/OutputDock.tsx` | 折叠态竖排标题「输出 / 交付」→「运行 / 报告」（含注释） |
| `frontend/src/i18n/messages.ts` | `dock.title` 中文「输出 / 交付」→「运行 / 报告」；英文 `Output` → `Runs & Reports` |
| `frontend/src/i18n/extraKeys13.ts` | 引导步骤 `tour.step.dockTitle` 中文源文案与英文同步改为「运行 / 报告 / Runs & Reports」 |

### 验证

- 门禁：tsc / i18n-guard / vite build 全过。

---

## 2026-11-23: 设备管理下拉失效根治 —— getPopupContainer + 接口类型开放（v2.3.11）

### 现场与根因

用户反馈：设备管理"编辑/添加设备"时下拉菜单仍无效；对照 Linux 版正常，怀疑编译问题；在 VS Code Simple Browser（内嵌 iframe）中打开。

排查结论（两条根因叠加）：

1. **下拉"打不开" = antd 弹层 portal 定位失真**。antd 的 Select/DatePicker 等弹层默认通过 `createPortal` 挂载到 `document.body`。当祖先节点带 `transform`（antd Modal 有缩放动画；VS Code Simple Browser 用 `transform: scale()` 适配 iframe），弹层的 containing block 被改写，定位基准漂移，dropdown 落到视口外——表现就是"点开没反应"。Playwright 标准 Chromium / iframe+sandbox 均无法复现（无 transform），但 Simple Browser 实机复现。
2. **接口类型仍写死**。上一轮只开放了"添加设备"弹窗（Devices.tsx），漏了"配置设备接口"弹窗（InterfaceConfigModal）的接口类型下拉——仍是后端 7 种预设、无 showSearch、无自由输入；且后端 `PUT /interface` 对未知 `connection_type` 直接 400（"不支持的接口类型"）。

### 改动

| 文件 | 改动 |
|---|---|
| `frontend/src/pages/Devices.tsx` | 添加设备弹窗 3 个 Select 加 `getPopupContainer`（挂回 `.ant-modal-content`） |
| `frontend/src/components/devices/InterfaceConfigModal.tsx` | 接口类型/串口号/字段下拉加 `getPopupContainer`；接口类型下拉加 `showSearch` + 自由输入；自定义类型渲染通用地址字段（serial_port/ip_address/port/visa_address/can_channel） |
| `backend/app/core/interfaces.py` | `get_interface_spec` 对未知类型返回通用字段的 synthetic spec（不再抛 KeyError），使 `PUT /interface`、`split_params`、`clear_other_columns` 全链路支持自定义接口类型 |

### 验证（源码 + API + Chromium）

- 后端 `PUT /interface` 提交自定义 `connection_type="xcp"` → `code=0`，`GET` 确认 ip/port 正确持久化。
- 前端：接口类型下拉打开 7 个预设；输入 "xcp" 出现 "xcp · Custom" 选项；选择后通用地址字段（Serial port / IP / Port / VISA / CAN）正确显示；零 pageerror。
- 门禁：tsc 0 错误、i18n-guard A221/B0、vite build 成功、27 chunks 无 2-环。

### 产物

`backend/dist/AITestLab-Setup-v2.3.11.exe`（34MB），sha256 `d7413ccb8f1ba37dc57898e43889b106bec5356e6433dac622881e3da0eeb6e5`。

---

## 2026-11-23: 添加设备配置开放化 —— 设备类型/接口/串口全部可自由配置（v2.3.10）

### 现场与根因

用户反馈：添加设备时下拉菜单全部无效、串口刷新无显示，换设备/接口就无法配置。

Playwright 真机复现（中英文界面均试过）：三个下拉本身有选项、无报错，**不是"坏了"，而是配置被写死**：

- **设备类型 / 接口类型**：来自前端硬编码常量（8 种设备类型、10 种接口类型），只能从预设里选，无法自定义。
- **串口号**：上一轮被改成"只能从系统枚举的 COM 口里选"，枚举不到（虚拟串口/透传口）列表就空，且不让手动输入。
- 后端本来就支持任意 `type`/`protocol`（自由字符串、无校验），是前端把口子焊死了。

### 改动（3 个文件）

| 文件 | 改动 |
|---|---|
| `frontend/src/pages/Devices.tsx` | 设备类型/接口类型下拉改为可搜索 + 可自由输入（任意文本生成"xxx · 自定义"选项）；串口号允许手动输入；加接口类型联动（串口/USB→串口号，以太网→IP+端口，CAN→CAN 通道，SCPI/GPIB/PXI→VISA 地址，未选/自定义→全部显示） |
| `frontend/src/components/devices/InterfaceConfigModal.tsx` | 配置接口弹窗的串口号同样支持手动输入 |
| `frontend/src/i18n/extraKeys7.ts` | 提示文案改为"可从列表选择，也可手动输入" |

### 验证

- 自定义设备类型（`keysight_dmm`、`自定义电流源`）、自定义接口（`lan_raw_socket`）可选、提交、出现在列表。
- 手动串口号 `COM7`/`COM9`（系统未枚举）可选。
- 接口联动：切以太网→只剩 IP/端口，CAN/VISA 自动隐藏。
- 后端 API 直接提交自定义 type/protocol → 持久化成功。
- 门禁：tsc 0 错误、i18n-guard 通过、vite build 成功、零 pageerror。

### 产物

`backend/dist/AITestLab-Setup-v2.3.10.exe`（34MB），sha256 `bd07b7dcd6482b5433213858e49ddaad1b1ff19c388c43951e25dc7fbcac652b`。

---

## 2026-11-22: 串口端口下拉 + PCAN-Basic 随包驱动（v2.3.8 修复）

### 现场与根因

用户反馈两条：① 通过插件添加的硬件串口没有配置端口，连接失败时不提示「需要配置端口号」，且端口是输入框而不是下拉；② PeakCAN 连接失败（机器已装驱动），安装包应附上相关驱动。

- **串口链路**：新增设备表单 `frontend/src/pages/Devices.tsx` 与接口配置弹窗
  `InterfaceConfigModal.tsx` 的 `serial_port` 都是 `<Input>`；创建/更新/连接 API 均不校验空值，
  `device_service._get_address()` 返回 `""`，`SerialInterface.connect()` 的 `if self.port:`
  跳过 Windows `^COM\d{1,3}$` 校验，最终 pyserial 抛 `could not open port ''`，被包装成笼统
  「连接失败」。插件设备模板刻意不给 `port` 默认值（避免把 `/dev/ttyACM0` 写死到每台机器），
  所以「插件添加的设备」必然带着空端口，只能等连接时才发现。
- **PeakCAN 链路**：本机 PnP 有 `PCAN-USB FD`（VID_0C72/PID_0012，状态 OK），
  `C:\Windows\System32\drivers\pcan_usb.sys` 存在，但 `PCANBasic.dll` 在 System32 / SysWOW64 /
  Program Files 全盘都不存在。PEAK 的**设备驱动（内核）**与 **PCAN-Basic API（用户态 DLL）**
  是两个独立安装包；python-can 4.3.1 的 `can/interfaces/pcan/basic.py` 通过
  `ctypes.util.find_library("PCANBasic")` 解析 DLL，Windows 上该调用只扫 PATH，于是抛
  `PCANBasic library not found`。旧截图里的 `WinError 10047` 是更早版本误走 SocketCAN，
  当前 `auto` 候选在 Windows 只剩 `pcan/PCAN_USBBUS1`，已不经过那条路径。
  原 `aitestlab.spec` / `aitestlab.nsi` 不带任何第三方驱动资源。

### 修复

1. 新增 `GET /api/devices/serial-ports`：pyserial `comports()` 枚举真实端口（设备名/描述/VID/PID），
   作为下拉唯一数据源。
2. 新增设备表单与「配置接口」弹窗的串口字段都改为可搜索、可刷新的 `<Select>`；弹窗保留
   「当前配置」项，设备临时拔掉也不会丢已保存端口。
3. 连接前拦截：`handleConnect` 发现串口设备无端口 → 直接提示并打开「配置接口」弹窗；
   后端 `device_service._serial_port_missing()` 与 `SerialInterface.connect()` 兜底，
   `/api/devices/connect` 的 400 detail 明确写「请到配置接口从下拉框选择实际端口」。
4. PCAN-Basic API DLL 随包：`backend/drivers/` 放官方 x64 `PCANBasic.dll` 与来源/许可说明，
   `aitestlab.spec` 收进 `_internal/drivers/`；`main.py` 启动时把该目录加入 PATH +
   `os.add_dll_directory()`，`peakcan_plugin._ensure_pcan_api()` 在 connect 前二次确认。
   全程 per-user 安装、无需管理员权限、不写 System32。
5. 错误文案区分「内核驱动已装 / API 缺失」；新增 `GET /api/system/drivers` 与插件
   `diagnose()` 输出驱动状态（设备驱动、API 解析结果、随包 DLL 路径）。
6. 顺手修掉 `KANBAN.md` 版本戳仍为 v2.3.7 导致的 `test_version_consistency` FAIL。

### 验证（Windows 11 / Py3.13.14 / Node 22.22.2-6，接真实 PCAN-USB FD 硬件）

- **修复前**：`PeakCANPlugin.connect()` 抛 `ConnectionError` /
  `PCANBasic library not found`；`/api/system/drivers` =
  `device_driver_present=true, api_library=null, ready=false`。
- **修复后**：源码树与打包版 onedir 启动即解析到 `PCANBasic.dll`；
  `can.interface.Bus(interface='pcan', channel='PCAN_USBBUS1')` 打开成功，
  `PeakCANPlugin.connect()` 返回 `True`（iface=`pcan` / channel=`PCAN_USBBUS1`）；
  `/api/system/drivers` = `ready=true`、`hint=PCAN-Basic API 已就绪`。
  用安装包 `_internal/drivers/` 里**那一份** DLL 单独跑 python-can，同样 `BUS_OPEN_OK`。
- **串口**：`/api/devices/serial-ports` 返回 `COM3 — USB 串行设备 (COM3)`；新增设备弹窗与
  「配置接口」弹窗都是 `<Select>`（无 `<Input>`），下拉项含 COM3、刷新按钮与提示可见；
  未配置端口连接返回 400，detail 含「串口号未配置 … 下拉框 … 配置接口」；
  保存后 `serial_port=COM3`、`_serial_port_missing()` 为 False，PeakCAN 设备不被误判。
- **回归**：tsc 0 / i18n-guard（A=221、B=0）/ vite build 27 chunks /
  chunk 依赖图 0 个 2-环 / `Test/` 23 套件全 PASS；打包版 HTTP 探针 15/15；
  Chromium 真机渲染两轮 PASS（0 pageerror、0 失败请求、JS MIME 全 `application/javascript`）。
- **安装包**：`AITestLab-Setup-v2.3.8.exe` 34 MB；NSIS `/V4` 详细日志确认
  `_internal/drivers/` 与 `$INSTDIR\drivers/` 均收录 `PCANBasic.dll`（731 240 B）、
  `PEAK_EULA.txt`、`PEAK_ReadMe.txt`、`README.md`；UTF-8 BOM + `Unicode true` 保留。
- **未做静默安装**：本机已有 `D:\AITestLab` 正式安装（HKCU 卸载项 + 桌面/开始菜单快捷方式），
  静默安装会覆盖其注册表记录；改用只读编译日志 + 直接运行 onedir 验证，无系统副作用。

---

## 2026-11-22: 复核未提交改动并随包驱动进安装包（v2.3.9）

- **复核结论**：对工作区 32 个未提交改动逐项与远端 `9fa1482` 及 GitHub Issue 全表比对，
  均为远端缺失的新实现（Tour 落位自检、LOCALAPPDATA 日志、[static] 取证日志、127.0.0.1 开浏览器、
  NSIS 清 static、串口下拉/预检、PCAN-Basic 随包），无一重复。设计产物
  （`docs/brand/` 6.9MB、`_gen_*.py` 一次性脚本、5 个预览 HTML）与两个审计文档按仓库卫生原则
  （Issue #32 曾清理过 1MB 演示工程）暂不入库。
- **版本** 2.3.8 → **2.3.9**（config.py + aitestlab.nsi，BOM 保留）。
- **打包**：`backend/drivers/`（官方 x64 `PCANBasic.dll` 5.1.0.1194，sha256 `2f273d02…`，
  PE `0x8664`）经 spec `datas` 进入 `_internal/drivers/`，NSIS 另在 `$INSTDIR\drivers/`
  暴露一份供现场工程师查阅；启动时 `_register_bundled_drivers()` 注册 PATH + `add_dll_directory`。
- **验证**：静默安装后 `/api/system/drivers` 返回 `bundled_dll=true`、
  `/api/devices/serial-ports` 正常枚举、`HEAD /` 200、Chromium 真机渲染首屏 + Tour 卡片在视口内。
- **提交**：17 个修改文件 + `backend/drivers/` + `frontend/check_cycles.mjs` 已提交并推送
  `feature/flow-enhancements`（SSH 通道）。

---

## 2026-11-15: 对齐远端 v2.3.7 并补齐 Windows 兼容防护（v2.3.8）

### 背景

本地工作区此前停留在 `67a63fc`（v2.3.1），上面叠着两轮未提交的白屏/首启修复
（v2.3.2 / v2.3.3 的 879 行）。远端主线已推进到 `9fa1482`（v2.3.7，#28–#34 集中收口），
并把大部分防护**重新实现**（`api_route(GET,HEAD)`、`_MEDIA_TYPES` 显式 MIME、
`/api/system/diag`、boot guard、ErrorBoundary、通用异常处理器、Tour 存储键 v2、
健康探活后才开浏览器、端口协商复用已有实例）。直接 merge 必冲突且版本倒退。

处理方式：本地修复先 `git stash` 存档 → `reset --hard origin/feature/flow-enhancements`
→ 对照 stash 逐项核对 → 把远端**确实没有**的 4 项 Windows 防护重新落上。

### 复核结论（远端已有 / 仍缺）

| 防护 | 远端 v2.3.7 | 本次动作 |
|---|---|---|
| 静态路由 `GET+HEAD`、显式 `media_type` | ✅ 已有 | — |
| boot guard（`data-boot-guard` 实现） | ✅ 已有 | — |
| ErrorBoundary + 通用异常处理器 | ✅ 已有 | — |
| Tour 存储键 `onboarding.v2` | ✅ 已有 | — |
| 轮询 `/api/health` 后开浏览器、端口协商 | ✅ 已有 | — |
| **Tour 卡片落位自检（25H2「对话框不出现」）** | ❌ 缺 | 补回 `AppLayout.tsx` |
| **升级时清旧 `_internal\static`** | ❌ 缺 | 补回 `aitestlab.nsi` |
| **日志写 `%LOCALAPPDATA%\AITestLab\logs`** | ❌ 缺 | 补回 `program_logger.py` |
| **`[static]` 请求日志中间件（白屏取证）** | ❌ 缺 | 补回 `main.py` |
| `localhost` → `127.0.0.1` + 三级开浏览器兜底 | ❌ 缺 | 补回 `run.py` |

### 修复明细

1. **`frontend/src/components/layout/AppLayout.tsx`** — Tour 落位自检：打开 1.8s 后测
   `.ant-tour-inner` 矩形，宽<60/高<40/越出视口 → 关闭并在 500ms 后重开一次
   （`tourRetried` 保证只重试一次）。这是 Win11 25H2 上「遮罩在、对话框不在」的直接解药。
2. **`backend/aitestlab.nsi`** — 安装前 `RMDir /r "$INSTDIR\_internal\static"`：
   bundle 是内容哈希命名，升级时旧的 `assets/` 残留会让新 `index.html` 引用不存在的文件 → 白屏。
3. **`backend/app/services/program_logger.py`** — frozen 时 `LOGS_DIR` 指向
   `%LOCALAPPDATA%\AITestLab\logs`（安装目录可能不可写、且会被重装清掉）。
4. **`backend/app/main.py`** — 补 `[static]` 请求日志中间件：`/assets/*` 4xx 记 WARNING、
   `/` 记 INFO（含 UA）。白屏取证第一问「浏览器到底有没有访问到服务」就靠这一行。
5. **`backend/run.py`** — `_open_browser_now` 改为优先 `127.0.0.1`（`localhost` 可能解析到
   ::1 或被交给系统代理），失败时依次回落 `os.startfile` → `cmd /c start`，并打印实际打开的 URL。
6. 版本 2.3.7 → **2.3.8**。

另：工作区 `docs/NUL`（0 字节，Windows 保留名，PyInstaller/`git add -A` 均被卡）已加入
`.git/info/exclude` 本地排除；打包仍走 `git archive` 干净副本。

### 产物

`backend/dist/AITestLab-Setup-v2.3.8.exe`
（sha256 `1dc47343990f661595f39a91202e0873e8ffcabc9a5aca800d30b616a94e8f7d`，33.9 MB）。

验证：真机 Chromium 全量通过 —— 首屏 `#root` 41720 字符零 pageerror；Tour 卡片 482×114
落在视口内；13 条真实路由全渲染；流程编辑器 ReactFlow pane/viewport/controls 齐全 +
沉浸模式；`HEAD /` 200（405 回归已修）；`[static] 200 /` 日志行出现；日志落在
`%LOCALAPPDATA%\AITestLab\logs`；重复启动正确复用 8000 上已有实例并 exit 0。
静默安装→卸载后程序目录/开始菜单/桌面快捷方式清理干净。

---

## 2026-11-14: Issue #28–#34 集中收口（v2.3.7）

### 背景

在 `70e9046`（v2.3.6 之后的 #33 修复）上复核 #28–#34：#33 主体已修复但启动协议自愈误伤通用 CAN 设备（新登记 #34）；#29 / #30 / #32 各有明确的遗留项；#31 的四处版本口径一致但新提交未 bump；#28 的发布验证计划交付物缺失、Windows 实跑有 5 个套件因平台假设失败。本版本一次性收口并统一 bump 到 `2.3.7`。

### 修复内容

- **#34（P1 反向误伤）**：`plugin_private_keys()` 减去的只是接口 spec 字段，`interface` / `channel` / `loopback` 仍是通用 `CANInterface` 的合法配置键，单键命中即改写 `protocol`。新增 `GENERIC_DRIVER_CONFIG_KEYS` 与 `PLUGIN_POLLUTION_TARGETS` 单一真相源；`match_device_to_plugin()` 现在要求「至少一个插件专属键 + 至少两个签名键 + 不含 `can_channel` / `can_id` 通用标记 + 当前协议属于该插件的污染目标」；`restore_plugin_protocols()` 与 `update_device_interface()` 均传入 `current_protocol` 并写审计日志。新增 `Test/test_issue34_generic_can.py`，用真实模块与真实修复函数验证 5 组通用 CAN 配置不被改写、污染设备仍被还原。
- **#33 收尾**：`_extract_commands()` 增加 `_visible_is_command()`，裸 SCPI 指令（如 `*IDN?`）不再被丢弃；`normalize_node_commands()` 同步认可裸指令并清理隐藏旧副本。
- **#29 遗留 5 项**：`root()` / `spa_fallback()` 改 `@app.api_route(..., methods=["GET","HEAD"])`，`HEAD /` 不再 405；`/assets` 由 `StaticFiles` mount 改为自建路由逐响应显式 `media_type`（不再依赖全局 `mimetypes`）；启动日志拆成 `index_media_type` / `entry_media_type` 并打印真实入口 JS；`frontend/index.html` 的 boot guard 在 `document.body` 为 null 时延迟到 `DOMContentLoaded` 挂载面板；新增 `Test/test_static_runtime.py`，用 TestClient 对 HEAD、JS MIME、JSON 404、`/api/health`、`/api/system/diag` 做运行时断言。另在 SPA catch-all 上方固化「非 `/api` 端点须先注册」的约束。
- **#30 遗留项**：`mini_gateway100_plugin.connect()` 在 Windows 上把存量 `transport=usb` 自动降级为 `serial` 并恢复 COM 端口；`device_service._get_connect_config()` 在 `config.port` 缺失时回填 `serial_port` 列；`aitestlab.spec` 的 `usb.backend.libusb1` hidden import 改为 POSIX 条件化。门禁补 `NoBackendError` 的行为断言（不再是源码字符串扫描）与存量降级用例。
- **#32 遗留项**：`list_projects()` 对缺 `counts` 头的工程按 `data` 各段现算计数，并在每次列举时淘汰已删除文件的缓存条目；`Test/test_regression_guards.py` 的缓存门禁改在临时目录造真实工程文件，断言「解析 1 次 → 命中不重解析 → 改动后重解析 → 删除后淘汰」，不再有 `parses 0 -> 0` 空验证。
- **#31 版本口径**：`APP_VERSION` / NSIS `!define APP_VERSION` / HISTORY 首章 / KANBAN 抬头统一为 `2.3.7`；`test_version_consistency.py` 的 live check 改为读取 `AITESTLAB_PORT` 并用 `ProxyHandler({})` 绕开系统代理，避免端口顺延或有代理时静默 SKIP。
- **#28 发布验证**：补齐交付物 `docs/TEST_VALIDATION_PLAN.md`（17 模块矩阵、E2E 场景、Release Gate、缺陷模板、自动化映射）；5 个 Windows 失败套件改为平台无关 / 条件断言：`test_peakcan_prepare` 按平台校验提示、`test_i18n_zh_pages` 用 `node` 调 esbuild API 而非直接执行二进制、`test_mgw100_connect` 的 USB 原生用例固定 POSIX 语义、`test_result_parsing` / `test_parser_unique_and_trend` 用绝对 DB 路径、`test_update_service` 按平台选择 Release asset。新增运行时门禁 `test_static_runtime` 与 `test_issue34_generic_can` 一并登记进 `Test/run_all.sh`。

### 验证

`bash Test/run_all.sh`（全量，含 4 个新增/改造门禁）、`cd frontend && npm run build`、`tsc --noEmit` 口径、TestClient 静态路由运行时断言；版本四处一致性 + 运行时 `/api/health` 实测。Windows 安装版真机 E2E 与真实 PCAN-Basic 硬件回归仍需 Windows 环境执行，已在验证计划中列为条件项。

---

## 2026-11-08: Issue #29–#32 集中修复（v2.3.6）

### 背景

GitHub 上一次性收到 4 个复核 issue（#29 / #30 / #31 / #32），集中在「主线与本地修复分叉」「Windows 平台兼容性」「版本口径」「工程化一致性」四类问题。本版本以 `e0c76d1` 为基线全部收口。

### 修复内容

- **#31 版本口径**：`APP_VERSION` 与 NSIS `!define APP_VERSION` 同步 bump 到 `2.3.6`，补齐本章节与看板日期，并新增 `Test/test_version_consistency.py` 做四处一致性门禁（配置 / 安装包 / HISTORY 首章 / 运行时 `/version`）。
- **#32 一致性**：`_STANDARD_PROTOCOLS` 收敛为 `app/core/interfaces.py` 的单一真相源（API 层此前漏了 `pcie` / `pxi`，会让接口切换保留旧协议）；`i18n-guard.mjs` 的 `@babel/parser` 从隐式传递依赖改为显式 `devDependency`；`list_projects()` 元数据加 mtime+size 缓存，避免每次打开页面解析 1 MB 文件；1 MB 演示工程移到 `Test/fixtures/`，`backend/projects/Project_*.json` 改为忽略；`aitestlab.spec` 仅在 POSIX 构建时分发 Linux udev 脚本。
- **#30 Windows MG100**：raw libusb bulk 明确限定 POSIX，Windows 直接给出「请用 COM3 串口」的可操作提示；`NoBackendError` 单独捕获；`detach_kernel_driver` 不再在 Windows 调用；USB 接口绑定在 Windows 保留 `serial_port → config.port`（不再丢弃 COM3）；错误提示与 `diagnose` 按平台生成，不再指向 `sudo bash ...sh`。
- **#29 首启/白屏防护**：远端缺失的 11-01 防护在主线重新落地 —— 静态资源显式 MIME、`[boot] frontend bundle` 日志与 `/api/system/diag`、首页 `no-store` + 内联 boot guard、React `ErrorBoundary`、`run.py` 轮询 `/api/health`（绕开系统代理）后才开浏览器、端口占用协商与已有实例复用、Tour 视口自检与带版本后缀的存储键；新增 `Test/test_boot_guards.py` 防止再次分叉丢失。
- **执行管理器 / 设备 / 界面**（`e0c76d1`）：失效用例运行前拦截并可就地重选、设备删除超时与幽灵状态修复、PCAN udev 自动准备、中文界面治理。

### 验证

`bash Test/run_all.sh`（全部新增套件纳入）、`cd frontend && npm run build`、无头浏览器页面验证、API 端到端验证。

---

## 2026-10-25: 修复安装版界面白屏 —— antd 分包循环依赖（v2.3.1）

### 现象

v2.3.0 的 Windows 安装包装完启动后，浏览器打开是**整页纯白**：`#root` 里一个节点都没有，
但 HTTP 层一切正常 —— 首页 200、`index-*.js` 200、`/api/health` 200。
也就是说 `curl` 全通、界面全空。

### 根因

不是打包漏文件，是**生产构建的 `manualChunks` 拆错了**。

`vite.config.ts` 把 `@ant-design/icons` 单独切成 `vendor-icons`，其余 `@ant-design/*`
（含 `@ant-design/colors`）切进 `vendor-antd`。但这两者本身就互相引用：

- `@ant-design/icons` 在**模块顶层**执行 `setTwoToneColor(blue.primary)`，
  其中 `blue` 来自 `@ant-design/colors`
- antd 自身又 import `@ant-design/icons`

于是两个 chunk 互相 `import`，谁先被求值，另一侧的导出还是未初始化的 `undefined`。
浏览器里报：

```
TypeError: Cannot read properties of undefined (reading 'primary')
    at /assets/vendor-icons-*.js
```

React 在挂载前就抛异常 → 白屏。dev 模式（Vite 预打包，不跑 `manualChunks`）不复现，
所以本地开发一直看着是好的；**任何生产构建都是坏的**，与 exe / 安装包无关。

### 修复

1. **`frontend/vite.config.ts`** —— 删除 `vendor-icons` 分支，把 `antd` / `@ant-design/*` /
   `@rc-component/` / `rc-*` / `dayjs` 全部合并进 `vendor-antd`。
   antd 全家（含 icons 与 `@ant-design/colors`）在同一个闭包里求值，循环不复存在。
   代价是 icons 不再单独缓存，但它们几乎每页都用，实际收益本就不大。
2. **`backend/app/main.py`** —— 顺手堵掉升级场景的同类白屏：
   - `index.html` 响应加 `Cache-Control: no-store, must-revalidate`。SPA 外壳里写的是
     **带 hash 的资源名**，一旦被浏览器缓存，升级后就会去请求新版本已删除的旧 bundle。
   - 缺失的 `/assets/*` 返回 404 JSON，不再回落到 `index.html`。
     否则浏览器按 `text/html` 的 MIME 拒绝以模块加载，同样是一片白且毫无提示。
3. **`backend/run.py`** —— 新增 `AITESTLAB_PORT` 端口覆盖（默认仍 8000）、
   `AITESTLAB_NO_BROWSER=1` 抑制自动开浏览器。端口被占时（例如旧进程卡住退不出）
   至少能换个端口把应用跑起来，也让自动化冒烟不会抢占桌面。
4. **`backend/aitestlab.nsi`** —— 安装前 best-effort `taskkill /F /IM AITestLab.exe`：
   升级时旧进程会锁住 `_internal` 里的 DLL，导致文件复制失败、装出半个残缺环境。
   > 提权运行的实例杀不掉（`taskkill` / `Stop-Process` 均 Access denied），此时仍需用户手动关闭。
5. **`AppLayout.tsx`** —— 语言切换 `Select` 的 `onChange` 补显式类型（TS7006）。
   这是 v2.3.0 分支自带的编译错误，`tsc` 过不去，不改就出不了包。

版本号 2.3.0 → **2.3.1**（`app/core/config.py` 与 `aitestlab.nsi` 同步）。

### 验证

- **chunk 依赖图程序化检查**：遍历 27 个 chunk 的头部 `import`，两两互为依赖的情况为 **0**
  （修复前 `vendor-antd ⇄ vendor-icons` 是一对 2-环）
- **真实浏览器渲染**（Playwright，不再只看状态码）：`/`、`/devices`、`/testcases`、`/executions`、
  `/plugins`、`/logs`、`/dashboards` 七条路由 `#root.innerHTML` 均在 36k 字符以上，`pageerror` 为 0
- **安装版真机 E2E**：静默安装到临时目录 → 以 `AITESTLAB_PORT=8010` 启动
  （8000 被提权旧实例占用且杀不掉）→ `/api/health` 返回 `2.3.1`、
  5 个核心 API 全 200、首页 `cache-control: no-store`、请求已删的旧 asset 返回 404、
  七条路由全部正常渲染；卸载后目录与开始菜单项清理干净
- 产物 `backend/dist/AITestLab-Setup-v2.3.1.exe`（32.3 MB），内置 Python 3.13 运行时与全部依赖

### 教训

`curl` 200 + 首页 HTML 正常，**不能**证明界面可用。前端产物必须用真实浏览器渲染一次
（至少断言 `#root` 有内容、`pageerror` 为空）才算验证完成。这条已写入项目长期记忆。

---

---

---

## 2026-11-05: MGW100 USB 真正连上 —— 内核未绑定 cdc_acm 的根治（v2.3.5）

### 上一版为什么「依然失败」

v2.3.4 只修了配置与报错，**没有让 USB 真正连通**。复核硬件后才看清：

- `lsusb` 明确看到 `0483:5740 STMicroelectronics Virtual COM Port`（USB 确实插着）
- 但 `lsusb -t` 里两个接口 `Driver=` **为空**，`cdc_acm` 模块加载了却引用数 0
- 因此内核**没有生成任何 `/dev/ttyACM*` 节点**，`pyserial.list_ports.comports()` 返回空
- `find /dev -newermt 插拔时刻` 证实那一刻只创建了 `/dev/bus/usb/001/010`，没有任何 tty
- `/dev/bus/usb/001/010` 是 `0664 root:root`，普通用户不可写；
  `sysfs` 的 `bind` / `new_id` / `drivers_probe` 全部 root-only

所以「USB 插着却连不上」的根因是**内核 CDC-ACM 驱动未绑定**，与以太网、IP 可达性毫无关系。
上一版把范围误判为网络/硬件，是错的。

### 修复：不依赖内核 tty 驱动的 USB 原生传输

`mini_gateway100_plugin.py` 新增第三种传输 `usb`：

- 通过 `pyusb` 找到 `0483:5740`，占用 **CDC Data 接口**（class 0x0A）的
  bulk IN/OUT 端点（0x81 / 0x01），直接收发 `@11_...;` 帧
- `_write_frame` / `_read_frame` / `_flush_input` / `disconnect` / `get_status` 全部扩展支持；
  阻塞式 libusb 调用统一走 `run_blocking`，不占事件循环
- **自动回退**：`transport=serial` 时若串口节点不存在但 USB 设备在（POSIX），
  自动切到 `usb` —— 现有两台设备里写死的 `/dev/ttyACM0` 无需改动就能用
- `usb_vid` / `usb_pid` 可配置（按十六进制解析，`"0483"` → `0x0483`）
- 权限不足时给出明确指引，指向随软件附带的安装脚本
- `app/core/interfaces.py` 的 `usb` 接口映射改为 `transport=usb`，并清掉旧的串口/以太网残留键

### 一次性系统配置（udev）

新增 `backend/install/99-mg100-usb.rules` + `install_usb_rules.sh`：

1. 给 `0483:5740` 设 `MODE=0664 GROUP=plugdev TAG+=uaccess`（解决 raw USB 权限）
2. udev RUN 里 `modprobe cdc_acm` + 写 `cdc_acm/new_id`，
   **触发 driver_attach 重新探测已插入设备**，从而生成 `/dev/ttyACM0`（恢复正常串口路径）

脚本已加入 `aitestlab.spec` 的 `datas`，随安装版一起分发。

> 本环境 `sudo` 需要密码、`pkexec` 无认证代理，所以这一步由使用者执行一次：
> `sudo bash backend/install/install_usb_rules.sh`，然后重新插拔一次 USB。

### 验证

| 项 | 结果 |
|---|---|
| `Test/test_mgw100_connect.py` | **19/19 PASS**（用模拟 libusb 设备，不依赖 root/硬件；按反馈**移除以太网测试**） |
| `bash Test/run_all.sh` | 11/11 PASS（实机 1 项无驱动时 SKIP） |
| 真机 `POST /devices/connect` | 已识别到 `0483:5740` 并自动切到 USB，只因 udev 权限未装而报出安装指引 |
| USB 帧往返（模拟端点） | `@11_HELLO;` → `2,11,12` |

测试覆盖：静态扫描禁止硬编码 `/dev/` 默认值、串口缺失/空白可操作报错、
Windows `COM3` 不被 POSIX 文件检查误判、USB 原生 connect + 收发、
串口节点缺失自动回退、VID/PID 十六进制解析、权限不足指引、udev 规则内容、
接口↔transport 双向映射。

---

## 2026-11-05: MGW100 连接报错修复 —— #11 同类问题复发（v2.3.4）

### 现象

`POST /api/devices/connect` 连 Mini Gateway 100 返回 400：

```
[Errno 2] could not open port /dev/ttyACM0: [Errno 2] No such file or directory: '/dev/ttyACM0'
```

两个 MG100 设备（`DEV-002`、`DEV-006`）的 `config` 都是
`{"transport": "serial", "port": "/dev/ttyACM0", ..., "host": "192.168.0.120", "tcp_port": 6025}` ——
填了以太网参数，却仍走串口，且报错只是一句原始 OSError，没有任何自救提示。

### 根因（代码层）

1. **硬编码路径被持久化**：`mini_gateway100_plugin.py` 的配置 schema 把
   `port.default = _default_port()`（POSIX 恒为 `/dev/ttyACM0`）写进表单默认值。
   新建设备（`DEV-006` 于 2026-11-03 创建）自动继承这个路径；本机**没有任何可用串口**
   （`list_ports.comports()` 返回空），连接必然失败。
2. **以太网根本选不到**：v0.11.0 给插件加了 `transport=ethernet`，但
   `PUT /devices/{id}/interface` 只写地址列和通用 config 键，**从不写 `config.transport`** ——
   全后端 grep `transport` 只有插件在读，没有任何写入路径。于是即便用户在「配置接口」里
   选了以太网、填了 IP，插件依旧去开串口。
3. **切接口会毁掉插件协议**：该端点原本会把 `device.protocol` 覆盖成接口 spec 的
   通用协议（`ethernet`），MG100 就会绕过插件、丢掉 `@11_...;` 帧格式。
4. **报错无引导**：`pyserial` 的 `SerialException` 原样冒泡到前端。

> 本机物理状态：0 个可用串口；`192.168.0.120:6025` 连接超时；逐个探测
> `/dev/ttyTHS* /ttyS* /ttyTCU0 /ttyGS0` 均无 MG100 应答。因此**没有硬件时连接仍会失败**，
> 本次修的是「配置根本选不对 + 报错看不懂」这个代码缺陷，失败信息现在可操作。

### 为什么「早已修复」却又复发

对应已关闭的 **Issue #11**（插件把 POSIX 设备路径硬编码为默认值 → 必然连接失败且提示无引导）。
复核发现那次修复**没有真正收口**：

| #11 的处置 | 实际状态 |
|---|---|
| RIGOL `connect()` 改为必须显式填 `device` | ✅ 已改 |
| RIGOL schema 的 `"default": "/dev/usbtmc0"` | ❌ **仍在**（本次静态扫描第一枪就抓到） |
| 建议 #4：给 `backend/plugins/` 加静态检查防后续插件重蹈覆辙 | ❌ **从未实现** |
| 跨插件回归测试 | ❌ 从来没有；v0.11.0 加 MG100 以太网时也没验证 transport 能否从界面选到 |

即：**修的是单个插件的一个函数，不是这一类 bug**；既没有共享防线，也没有测试，
所以 MG100 原样保留了同一模式，每新增一台设备就把坏默认值重新种一遍。

### 修复

1. **MG100 插件** —— `_connect_serial()` 前置校验 + `_serial_error()`：
   报出失败的端口、枚举当前可用串口、给出「填正确串口 / 改以太网 / Windows 用 COM3」的引导；
   `pyserial.SerialException` 统一转成可操作错误。空串口号也明确拒绝。
   `os.path.exists()` 检查只在 POSIX 做（`COM3` 不是文件，Windows 交给 pyserial 判定）。
2. **schema 不再持久化假路径** —— MG100 `port` 与 RIGOL `device` 的 `default` 改为
   `placeholder`（示例）并要求显式填写；从源头掐掉坏默认值的传播。
3. **接口注册表加映射**（`app/core/interfaces.py`）——
   `PLUGIN_TRANSPORT_BINDINGS` + `apply_plugin_transport()`：`connection_type` 切换时同步写
   `config.transport`，把 `ip_address/port` 映射为插件的 `host/tcp_port`（或 `serial_port` → `port`），
   并清掉另一种传输残留的 config 键。`PUT /devices/{id}/interface` 调用它，
   且**自定义插件协议不再被通用接口协议覆盖**。
4. **补上 #11 欠下的防线** —— 新增 `Test/test_mgw100_connect.py`：
   - AST 静态扫描**全部**插件，禁止任何 `/dev/`、`/tmp/` 字面量作为 schema `default`
   - MG100 缺失/空白串口给出可操作报错（含 Windows COM 路径不被误判）
   - 以太网用 mock TCP 服务器实测 `connect` + `@11_HELLO;` 往返
   - 接口↔transport 双向映射（含清理旧键）
5. **让防线真的会跑** —— 新增仓库级 `Test/run_all.sh`（此前只有 /tmp 里的临时脚本），
   覆盖 11 个套件；硬件依赖的实机测试在无设备时 **SKIP 而不是误报 FAIL**。
   顺带把 `test_update_service.py` 的假源端口改为动态分配，避免与遗留进程抢 8899。

### 验证

| 项 | 结果 |
|---|---|
| `Test/test_mgw100_connect.py` | **12/12 PASS** |
| `bash Test/run_all.sh` | **11/11 PASS**（实机 1 项无硬件 SKIP） |
| 端点 | 14/14 |
| API 连接报错 | 含「串口 / 以太网 / ttyACM0」引导 |
| 接口切换（临时设备，含显式传 `protocol="ethernet"`） | `protocol` 保持 `mini_gateway100`、`transport=ethernet`、host/tcp_port 正确、旧串口键清除 |
| mock TCP 以太网 | `@11_HELLO;` → `2,11,12` |

---

## 2026-10-26: 帮助「关于」移除开源网址（v2.3.3）

基础软件**免费使用，但不开源**，因此界面上不再宣传源码仓库地址。

- 删除「关于 TestCopilot」弹窗里的「开源地址 / Source」一行（原先显示 `github.com/JoeDlinG/TestCopilot`）
- 同步移除已无人使用的 `help.repo` 词条
- 现在「关于」只保留三行：版本（取自后端 `/api/health`）、前端构建、运行平台

范围说明：后端 `GITHUB_REPO` 是**问题反馈转发到 GitHub Issues 的运维配置**
（`feedback_service` 用它调用 Issues API），属于内部投递目标、不在界面上展示，因此保留。
它也不再有任何前端引用 —— 全站 grep `github.com` / `开源` 在 `src/` 下已为 0。

验证：`tsc` 通过；守门脚本 B=0、A=221（基线未变）；浏览器实测「关于」弹窗不含任何 GitHub 字样。

## 2026-10-25: Issue #27（英文界面残留中文 + `t()` 泄漏）+ AI 助手未配置提示（v2.3.2）

### Issue #27 —— 两类 i18n 盲区

v2.2.0 的「英文界面补全」是**按页面扫 JSX 字面量**做的，因此漏掉了两类字符串，
且当时的构建链（`tsc` + `vite build`）对这两类都**完全无感**。

#### P0-1 常量里的显示文案（配置段名称）

`services/api.ts` 的 `PROJECT_SECTIONS` 把 7 个配置段名写成中文常量，
`ProjectManager.tsx` 有 8 处把 `s.label` 直接当 UI 文本渲染 —— `t()` 从头到尾没参与，
所以英文界面下「Sections to include:」右侧永远是中文。

- 常量改为 `labelKey`，渲染处统一 `t(s.labelKey)`，并抽出 `sectionLabel(key)` helper
  （原来那 4 处重复的 `PROJECT_SECTIONS.find(...)?.labelKey ? t(...) : key` 实在没法读）
- 新增 `section.*` 词条（中英双份）
- **中文标点也按语言切换**：新增 `punct.colon`（：/ : ）、`punct.enum`（、/ , ）、
  `punct.countParen`（（{n}）/  ({n})），不再硬编码全角符号

同类同构的 `types/index.ts` 也一并改了：`DEVICE_TYPES` / `INTERFACE_TYPES` 改为 i18n key，
`Devices.tsx` / `Logs.tsx` 渲染处过 `t()`；新增 `deviceType.*` / `iface.*` 词条。

`components/dashboard/registry.tsx` 的 `WIDGET_META`（label / desc / defaultTitle / STATUS_LABEL）
改为 **`t` 工厂** `makeWidgetMeta(t)` / `makeWidgetList(t)` / `makeStatusLabel(t)`，
`newWidget(type, t)`；新增 `widget.*` 词条。

#### P0-2 `t()` 被当纯文本渲染（59 处）

`t('label.sourceColon')` 写在 JSX 文本位置而不是 `{}` 里，React 原样输出 ——
**中文用户同样会看到 `t('label.sourceColon')`**，比英文残留更糟。

写了基于 `@babel/parser` 的一次性修复脚本（按 AST 节点跨度精确包裹，保留周围文字与标点），
自动包裹 **58 处**（JSX 文本 → `{}`、模板字符串 → `${}`），剩余 3 处手工处理：

- `DelayNode` 缺 `useI18n`（补 hook）
- `extra={t('flow.breakFull')}`（属性串误写）
- 插件编辑器里 Python 代码模板内的 `t('label.noDevice')` → 改为真实代码文本 `not connected`

> 踩到一个坑：Pillow/Pupeteer 之外，Python 的 `str.replace` 对**含全角引号**的文本匹配会静默失败，
> 有一处替换试了三次才命中（末尾多了一个 `'`）。

#### P1 i18n 守门脚本（新增 `frontend/scripts/i18n-guard.mjs`）

用 `@babel/parser`（已是传递依赖，无需新增包）解析 `src/**/*.{ts,tsx}`：

| 类别 | 规则 |
|---|---|
| **B 类（零容忍）** | `JSXText` / `TemplateElement` / JSX 属性串中出现 `t('` → 失败并列出 `file:line` |
| **A 类（棘轮）** | 非 `src/i18n/` 目录下含 CJK 的字符串数量，**只允许下降**；基线存 `scripts/i18n-baseline.json` |

- 接入构建：`"build": "tsc && node scripts/i18n-guard.mjs && vite build"`
- 单独跑：`npm run i18n-guard`（`--update-baseline` 更新基线）
- 当前：**B = 0**，**A = 221**（基线 221，相比修复前 268 已下降 47）

#### 验收结果

- 英文 `/projects` 配置段复选框：`Model Config / Devices / Plugins / Skills / Test Cases / Execution Manager / Dashboards` ✅
- 中文界面仍为中文（无反向问题）✅
- 页面无 `t('...')` 裸文本 ✅
- 英文页面残留的中文经逐节点核查**全是用户数据**（Skill Markdown 内容、测试用例名/描述），非 UI 文案 ✅

### AI 助手未配置模型时的提示（持续优化）

之前只有下拉框里有个「去配置模型」按钮，**不打开下拉就完全看不到**；
且没有任何说明告诉用户为什么发不出去（发送按钮是禁用的，但没有解释）。

`AIChat.tsx` 顶部新增醒目 `Alert`（仅当模型列表加载完成且为空时出现，避免加载中闪烁）：

- 标题「尚未配置 AI 模型」+ 说明「需要到「模型配置」添加一个模型（填入厂商、API Key 等）」
- **「去配置模型」按钮** → 直接跳转到 `/model-config`
- 「重新检测」按钮 → 重新拉一次模型列表

### 验证

- `tsc --noEmit` 通过；`npm run build` 通过（含守门脚本）
- 浏览器实测：英文/中文配置段、AI 提示横幅 + 跳转（用请求拦截模拟空模型列表）、
  点击后 URL 变为 `/model-config`
- `Test/` 7 个脚本全 PASS；端点 **19/19**；用例 89 条
- 仪表盘复核：注册表改工厂后未回归（改绑到有执行记录的用例后正常渲染判定汇总 52 条与执行统计）

> 备注：`/projects` 绑定用例 `tc_831f2219` 当前**没有执行记录**，所以仪表盘显示「暂无解析数据」。
> 这是数据现状而非代码问题 —— 改绑到 `tc_1af8a2b8` 即正常出数（已验证并还原）。

---

## 2026-10-22: 品牌标识、帮助中心、首次引导 + Issue #25 / #26（v2.3.0）

### 1. 替换 Logo

源文件 `logo/TestCopilot logo设计.jpeg`（2048×2048，白底）。直接拿来用有两个坑：

1. **白底不能整体透明化** —— 剪贴板内部本身就是白色，全局「白→透明」会把它镂空。
   改为**从画布边缘做洪水填充**，只去掉与外界连通的白。
2. **图标不是一个干净的矩形** —— 勾的笔画伸进了文字的 x 范围，纸飞机三角形又压着字母 T，
   所以按 x 裁切不是切掉勾就是留下半个 T。改用**连通域分析**：剔掉 JPEG 噪点（<8px）
   与字母字形，剩下的（剪贴板 + 勾 + 纸飞机）才是图标。

产物落在 `frontend/public/`：`logo-full.png`（760×223 字标）、`logo-mark.png`（图标，折叠态用）、
`logo-32/64/180.png`、`apple-touch-icon.png`。接入位置：侧栏品牌位（展开用字标、折叠用图标）、
浏览器标签图标与标题、关于弹窗。顺带把界面上的品牌文案统一为 TestCopilot。

> 备注：JS 里 `split()` 在 PixelAccess 写入后返回的是旧 alpha 通道，导致裁切框一直是全幅。
> 最终改用 `ImageChops.multiply` 构造显式掩膜解决。

### 2. 帮助菜单（含帮助文件）

顶栏新增**帮助**菜单，六个入口：重新观看导航 / 使用文档 / 快捷键 / 检查更新 / 问题反馈 / 关于。

- **帮助文档走后端**（`GET /api/help/docs`），前端不内嵌副本 —— `docs/` 始终是唯一数据源，
  不会因为改了手册忘了同步而漂移。只暴露白名单三篇（使用手册 + 两个插件手册），
  内部的 PRD / 架构 / DB 设计文档不外露。
- markdown 表格：`react-markdown` 不认 GFM 管道表，`remark-gfm` 在本机 node_modules 下装不上，
  改为**零依赖方案** —— 把文档切成文本段与表格块，表格交给 AntD `Table` 渲染（手册里 29 张表全部正常）。

### 3. 首次运行引导

用 AntD `Tour`（5.29 自带，省掉自绘遮罩）。8 步走完三区：左侧配置 → 顶栏观察 → 搜索/帮助 → 右侧输出。

- 只跑一次：`testcopilot.onboarding.v1` 写在 localStorage，**跳过和走完都会记标记**
- 帮助 ▸ 重新观看导航 可随时重放（不影响标记）
- 各区域用 `data-tour` 锚点（logo / nav / topmenus / search / help / dock）

### 4. Issue #25 —— 远程更新服务

| 子任务 | 落地 |
|---|---|
| U1 版本来源 | `version.json` 清单 或 `gh:owner/repo`（GitHub Releases），`UPDATE_FEED_URL` / `SystemConfig` 配置 |
| U2 比对与时机 | 语义化比较（release > 同号 pre-release）；启动检查 + 手动检查；网络异常静默降级 |
| U3 提示 UI | 启动用**非阻塞 notification**，手动用对话框；带「立即更新 / 稍后 / 不再提示此版本」 |
| U4 下载校验 | 后台线程流式下载到 `tempfile.gettempdir()`（不用 `/tmp`），**必须 SHA256 校验**，不过就删文件 |
| U5 应用更新 | 新增 `update_helper.py`（detached）：等父进程退出 → 备份 → 替换（NSIS `/S` 或 zip 目录交换）→ 重启 → 健康检查 → 失败回滚 |
| U6 回滚 | 更新后 60s 内轮询 `/api/health`，不通则回滚备份并重启 |
| U7 设置项 | 自动检查（默认开）、自动下载（默认关）、更新源、已忽略版本 |

**安全设计**：客户端不传 URL、不传文件路径。下载由服务端选定资源，安装只接受服务端
为该次已校验下载签发的 token —— 伪造 token 一律 400。且**必须两次确认**：下载一次、安装一次。

### 5. Issue #26 —— 问题提交功能

| 子任务 | 落地 |
|---|---|
| F1 存储 | 新增 `feedback_reports` 表（kind / signature / occurrences / github_issue_number / status…） |
| F2 接收 | `POST /api/feedback`，含限流（60s / 20 次） |
| F3 转发去重 | GitHub Token 走环境变量（**绝不下发前端**）；崩溃按 `hash(类型+归一化栈顶N帧+版本)` 去重，新签名开 Issue，已知签名只累加次数 |
| F4 管理视图 | `GET /api/feedback` 列表 |
| F5 后端捕获 | 补**通用 FastAPI 异常处理器**（顺带关闭 #13 的缺口）+ `sys.excepthook` + `threading.excepthook` → 落 spool，下次启动补发 |
| F6 前端捕获 | `ErrorBoundary`（只包路由页，外壳仍在）+ `window.onerror` + `unhandledrejection`，带去重与自上报循环防护 |
| F7 异常退出检测 | `testcopilot_lastrun.json` 运行标记，干净退出置 true，下次启动发现 false → 记录「上次异常退出」并附日志尾部 |
| F8–F10 UI | 帮助 ▸ 问题反馈；表单含类型/标题/描述/邮箱(可选)/附日志/崩溃自动上报开关 |
| F11 脱敏 | API Key、Token、密码、Bearer、JWT、用户主目录路径全部剔除 |
| F12 离线队列 | 无 Token 或转发失败 → `status=pending`，下次启动 `retry_pending` 补发 |

### 验证

- 新增 `Test/test_update_service.py` **10 项全 PASS**：版本比较 7 例、无源降级、检测、平台选包、
  下载 + SHA256 一致、伪造 token 被拒 400、**校验失败即删文件**、忽略版本、helper dry-run 不改文件
- 新增 `Test/test_feedback.py` **10 项全 PASS**：想法提交、**密钥被剔除**、重复崩溃合并为一条且 occ=2、
  关闭自动上报后崩溃被抑制而手动反馈仍可用、空标题 400
- 浏览器实测：帮助菜单 6 项；手册 29 张表渲染正常；引导首次弹出、二次加载不再出现；
  更新提示「发现新版本 — 99.9.0」+ 对话框；手动反馈与崩溃自动上报均 POST 到 `/api/feedback` 并入库
- `Test/` 7 个脚本全 PASS；端点 16/16；`tsc` + `build` 通过

---

## 2026-10-21: 修复自定义仪表盘不显示数据 —— `since` 参数 400（v2.2.1）

### 现象

打开「自定义仪表盘」，4 个组件全部空白，统一显示「请先在顶部「数据源」选择一个测试用例」，
但顶部**明明已经绑定了用例**。控制台静默报 400，界面上没有任何错误提示。

### 根因

后端 `app/api/dashboards.py` 解析起始时间用的是裸 `datetime.fromisoformat()`：

```python
since_dt = datetime.fromisoformat(since)
```

而前端「清零 / 起始时间」是用 `Date.toISOString()` 写入的，产出**带 `Z` 后缀**的
`2026-10-17T16:00:00.000Z`。本项目运行在 **Python 3.8**，`fromisoformat()` 直到 3.11
才支持 `Z` 后缀 —— 于是**只要仪表盘设置过起始时间，snapshot 请求就恒定 400**。

前端 `loadSnapshot` 的 `catch` 又把异常静默吞掉（注释写着「保留上一次快照」），
快照始终为 `null`，组件便一律落到「请先选择测试用例」这个分支。

即：**数据一直都在，是请求被拒了且没人说**。

### 修复

1. **后端** —— 改用项目已有的 `app.core.timeutils.parse_iso_utc()`（它会把 `Z` 归一为
   `+00:00`，并处理 naive / 带偏移两种输入），与 `logs.py` 等接口保持一致。
   非法输入仍然返回 400，不会被静默忽略。
   `since_dt` 为 aware UTC，经 `UTCDateTime.process_bind_param` 绑定时自动转 naive UTC，
   与库中 `created_at` 的存储格式（`2026-10-18 07:28:09.030844`）一致，比较不会错位。
2. **前端** —— `loadSnapshot` 失败时改用 `handleApiError` 弹出提示，
   不再静默吞掉（这类失败以后看得见）。

### 验证

- 新增回归测试 `Test/test_dash_since.py`，**10/10 通过**：
  `Z` 后缀 / naive / `+00:00` / 非 UTC 偏移 / 仅日期 均接受；非法值仍 400；
  未来时间确实过滤为 0 条；两个既有仪表盘按自身 `data_source` 均 200
- 无头浏览器实测 `/dashboards`：4 个组件全部出数 ——
  解析数值 `byte1 / PASS / 2 / 采样 20`、趋势曲线坐标轴、判定汇总 `byte0~byte2` 全 PASS、
  执行统计 `总数 36 · 通过 26 · 失败 10 · 通过率 72.2%`；控制台 400 消失（Empty 提示 0 个）
- `Test/` 7 个脚本全 PASS；端点 **16/16**；用例 89 条；DEV-002 / DEV-004 仍 connected

---

## 2026-10-19: 英文界面补全 —— 逐个标签页治理并完成复查（v2.2.0）

上一轮（v2.0.1）仅覆盖了「标题 / 表格 title / 状态」三类，点进页面后仍有大量中文。
本轮按「**逐个页面检查并翻译**」推进，并在完成后**做了第二遍复查**。

### 起点与结果

| 口径 | 起点 | 本轮结果 |
|---|---|:--:|
| 页面内唯一中文串（排除注释） | **858** | **0** |
| 接入 `useI18n` 的页面 | 2 / 16 | **16 / 16** |
| 词条总量 | 115（仅手写） | **115 手写 + 1036 批量** |
| `en-US` 缺失 | 0 | **0** |

### 词条库分层

`messages.ts` 只保留**手写**的导航 / 通用 / 设备 / 接口 / 工程词条，批量词条按批拆到独立模块，
由 `messages.ts` 在模块加载时合并进 zh 与 en 两个语言包（合并幂等，同键同值）：

| 模块 | 条目 | 内容 |
|---|---:|---|
| `extraKeys.ts` | 107 + 32 + 42 | 表格列名 · 状态词 · 标签页 · 流程节点 · 数据类型 · 刷新间隔 · 出错策略 · 向导步骤 · 卡片/弹窗标题 · 操作反馈 · 表单标签 · 空状态 · 按钮 |
| `extraKeys4.ts` | ~180 | 通用词汇（与既有 key 对齐，便于批量替换按中文原文定位） |
| `extraKeys5–12.ts` | 剩余 | 逐页文案、完整属性值（混合中英串）、最后长尾 |

### 逐页推进

`Logs` → `Dashboard` → `DebugTerminal` → `Reports` → `CustomDashboard` → `SkillEditor` →
`Plugins` → `ModelConfig` → `Devices` → `ExecutionPlanner` → `TestCases` → `AIChat` →
`Executions` → `ProjectManager` → `TestFlowEditor` → `PluginEditor`，每页翻译后单独编译验证。

**最终各页界面中文均为 0**（Logs / Reports / AIChat / DebugTerminal / Devices / ExecutionPlanner 率先归零）。

### 工程性难点与处理

1. **模块级常量拿不到 hook** —— 改为工厂函数 `(tr) => [...]`：
   `Plugins.columns`、`TestFlowEditor.PALETTE` / `VALUE_TYPE_OPTIONS`、
   `ProjectManager.WIDGET_TYPE_LABEL` / `ON_ERROR_LABEL`、
   `PluginEditor.TEMPLATE_TYPE_LABEL`、`SkillEditor.SKILL_SCAFFOLD`、
   `AIChat.BUILTIN_SKILLS`
2. **非组件函数** —— 追加 `t` 形参：`DebugTerminal.createWebSocket`、`AIChat.readFileAsBase64`
3. **子组件缺 hook** —— 逐个补：`PluginManagement`、`TerminalWindow`、`SectionTable`、
   `PlanPreview`、`ComMonitorCard`、`StepList`、`Cell`、`NodeIoBadges`、`DashboardPreview`
4. **变量遮蔽** —— `PluginEditor` 里模板回调的 `t` 与翻译函数同名，回调改名 `tpl`
5. **JSON 键名误替换** —— `placeholder='{"测试人员": ""}'` 中的 `"测试人员"` 会被当成普通串替换，
   已加负向预查 `(?!\s*:)` 守卫；该处示例 JSON 最终改为英文 `{"tester": ...}`
6. **混合串（`'AI 未提炼出内容'`）** —— 一律转模板字符串 `` `AI ${t('...')}` ``
7. **JSX 属性缺花括号** —— 每次批量替换后统一跑一遍 `attr=t('k')` → `attr={t('k')}` 归一

### 验证

| 项 | 结果 |
|---|---|
| 界面中文（排除注释） | **0** |
| `tsc --noEmit` / `npm run build` | 通过 |
| dev 编译新模块 | 5/5 `http=200` |
| 反引号配对检查 | 全部偶数（修复了 6 处未闭合模板字符串） |
| `Test/` 7 个脚本 | 全 PASS |
| `Test/test_blocking.py` | 6/6 PASS |
| 端点回归 | **16/16 通过** |
| 数据完整性 | 用例 89 条；PeakCAN 与 MG100 均 `connected` |

> 说明：用户可编辑 / 可输入的内容（测试用例正文、命令、Skill Markdown、报告模板等）
> 按你的要求**不在本次范围内**，其示例占位符中的值保持原样。
> 代码注释仍为中文的部分不影响界面，未强行改写。

---

## 2026-10-18: v2.1.0 —— 执行管理器完善 + 自定义仪表盘优化

### 一、执行管理器（`/execution-plans`）

**a) 新建测试计划** —— 顶部工具条新增「新建计划」按钮，一键清空草稿
（`planId`/名称/循环/并行/失败策略/计划项/校验/运行态）回到初始状态，
不影响已保存的计划。

**b) 撤销（Ctrl+Z / ⌘Z）**

- 维护一条快照栈（`items` + 计划名 + 循环 + 并行 + 失败策略），最多保留 50 步
- **所有会改动计划的操作前都会压栈**：加入用例、上下移动、删除、合并组、
  拆分组、修改项属性、批量复制、批量删除、新建计划
- 快捷键在输入框 / 文本域 / `contentEditable` 内**不拦截**，保留原生撤销
- 按钮上实时显示可撤销步数；栈空时禁用

> 计划名输入框的逐字输入不入栈——否则一次改名会塞满整条历史。

**c) 计划项多选 + 批量复制 / 删除**

- 中间「执行序列」表格加勾选列，支持**全选 / 取消选择**
- 「复制选中（N）」：把勾选项克隆并追加到末尾（新 id，避免与源项冲突）
- 「删除选中（N）」：批量移除

**d) 已有计划支持选中 / 复制 / 删除**

原先「已有计划」列表只有一行链接，点开之外无法做任何事。现在每行：

- **点击整行**即选中并载入编辑（当前计划以 `--app-accent-subtle` 底色高亮）
- 行内 **复制** 按钮 → `POST /execution-plans/{id}/duplicate`，复制后自动打开副本
- 行内 **删除** 按钮 → `Popconfirm` 二次确认；若删除的正是当前编辑的计划，自动回到新建态

后端能力原本就齐备（create / update / delete / duplicate），本次是把它们接到界面上。

### 二、自定义仪表盘

**a) 限值改琥珀色，红色专属于 FAIL**

红色在系统里表示 FAIL / ERROR，用它画阈值会让用户把「超限值」误读成「这条失败了」。

| 位置 | 改动 |
|---|---|
| 趋势曲线限值线 | 本就是 `--app-warn`（琥珀），文案由「参考上/下限」改为**「限值上/下限」** |
| **数据组件判定说明** | `detail` 仅在 `status === 'fail'` 时用红色，**其余（越界/需注意）用琥珀** |
| **数据组件新增限值徽标** | 配置了 `min_value` / `max_value` 时，卡片上以**琥珀描边徽标**显式标出 `≥x · ≤y` |
| 组件配置抽屉 | 数据组件此前**没有**限值配置项，现补上「限值下限 / 限值上限」；趋势曲线的「参考」同步改名 |

**b) 执行统计组件：清零 + 可选起始时间**

- 组件顶部新增 **起始时间** `DatePicker`（`showTime`，可清空），
  清空 = 统计全部历史
- 新增 **清零** 按钮：把起始时间设为**当前时刻**，计数从 0 重新开始
- 有窗口时在下方以琥珀提示「统计自 … 起（N 条）」

**后端配套**：`GET /api/dashboards/snapshot` 新增 `since` 参数（ISO-8601），
按 `TestExecution.created_at >= since` 过滤后再统计；非法值返回 **400 / `40017`**。
落在仪表盘的 `data_source.since`，刷新后仍保留。

实测：

| 请求 | total |
|---|---|
| 不带 since | 115 |
| `since = 明天` | **0**（即"清零"效果） |
| `since = 2020-01-01` | 115 |
| `since = not-a-date` | 400（`40017` 起始时间格式无效） |

### 验证

| 项 | 结果 |
|---|---|
| 计划 新建 / 复制 / 校验 / 删除（API） | 201 / 副本自动打开 / valid=True / 200，无残留 |
| 快照 `since` 过滤 | 115 → 0 → 115，非法值 400 |
| `Test/` 7 个脚本 + `test_blocking` 6 项 | 全 PASS |
| `tsc --noEmit` / `npm run build` | 通过 |

---

## 2026-10-18: v2.0.1 —— PeakCAN 连接回归修复 + 英文版补全

### 一、修复：PeakCAN 无法连接（我自己在 v2.0.0 引入的回归）

**现象**：`POST /devices/connect` 返回 400，报错为「没有可用的 CAN 接口 —— 通常只是内核模块没加载」，
并附带 `sudo modprobe peak_usb` 提示。按提示排查内核模块**是死路**。

**根因**：v2.0.0 把 python-can 调用移出事件循环时，写成了

```python
self._bus = await run_blocking(can.interface.Bus, **bus_kwargs)
```

而 `run_blocking` 当时的签名是 `run_blocking(func, *args)` —— **不接受关键字参数**。
每个候选接口都抛 `TypeError: run_blocking() got an unexpected keyword argument 'interface'`，
被 `except Exception` 兜住后，再经 `_explain()` 翻译成「内核模块没加载」，
把排查方向彻底带偏。

**两层修复**：

1. **修根因（不是改调用点）**：给 `run_blocking` 补上 `**kwargs` 转发，
   与它所模拟的 `asyncio.to_thread` 语义一致。这样任何 `func(**kwargs)` 调用都不会再踩坑。
2. **堵住误导**：`connect()` 的异常分支拆成两类 ——
   `can.CanError / OSError / ValueError` 走「接口不可用」的人话解释；
   **其余异常（TypeError、AttributeError…）一律 `logger.exception` 后原样抛出**，
   绝不再包装成硬件/环境问题。

**验证**：`POST /devices/connect` → **200**，`status: connected`。

### 二、防复发：新增 `Test/test_blocking.py`

把这次踩的坑钉成契约，6 项检查全 PASS：

| 检查 | 目的 |
|---|---|
| kwargs 被正确转发 | **本次故障的直接回归点** |
| 位置参数仍然生效 | 防止改坏既有调用 |
| 位置参数与 kwargs 混用 | 覆盖组合场景 |
| 阻塞调用在其它线程执行 | 确认真的离开了事件循环 |
| 阻塞期间事件循环未被卡住 | 确认修复的目的仍然成立 |
| 异常向上传播 | 防止被静默吞掉 |

> **教训**：给通用工具函数（尤其"转发调用"类）补参数能力时，
> 必须同步补**覆盖新签名**的测试；否则调用方换个写法就会静默炸掉，
> 而且错误会被上层的宽泛 `except Exception` 翻译成完全不相干的原因。

### 三、英文版补全

原 i18n 只覆盖导航 / 通用 / 设备 / 接口 / 工程，**16 个页面里只有 2 个接入了 `useI18n`**，
其余全部硬编码中文（全库约 1800 处中文字符串）。

本次按「**标题 → 表格 title → 状态**」三类系统治理：

- 新增 `src/i18n/extraKeys.ts`，分三批共 **181 条** `中文 → [key, 英文]` 映射：
  - `EXTRA`（107）：表格列名、状态词、标签页、流程节点类型、数据类型、刷新间隔、出错策略、循环类型、向导步骤
  - `EXTRA2`（32）：卡片 / 弹窗 / 区块标题
  - `EXTRA3`（42）：操作反馈（删除失败、保存失败…）、表单标签、空状态、操作按钮
- `messages.ts` 在模块加载时把三批合并进 zh 与 en 两个语言包
- **16 个页面全部接入 `useI18n()`**（含子组件：`PluginManagement`、`TerminalWindow`、
  `SectionTable`、`PlanPreview`、`ComMonitorCard`）
- 模块级常量（`Plugins.columns`、`TestFlowEditor.PALETTE` / `VALUE_TYPE_OPTIONS`）
  改为 `(t) => [...]` 工厂函数，因为它们拿不到 hook

**词条总量 296（115 手写 + 181 批量），en-US 缺失 0。**

### 四、验证

| 项 | 结果 |
|---|---|
| `Test/test_blocking.py` | 6/6 PASS |
| `Test/` 原有 7 个脚本 | 全 PASS |
| PeakCAN 连接 | **200 / connected** |
| MG100 连接 | connected |
| 命令期间 `/health` 最大延迟 | 111 ms（v2.0.0 修复前 2024 ms） |
| `tsc --noEmit` / `npm run build` | 通过 |
| i18n 覆盖 | 16/16 页接入；296 键，en 缺失 0 |

> 说明：页面内仍有约 1587 处中文（多为长句提示、tooltip、告警正文）。
> 本次按你的要求覆盖了「标题 / 表格 title / 状态」三类；若要 100% 英文，
> 需再逐条补剩余长尾文案，建议按页面拆成后续小批次推进。

---

## 2026-10-17: v2.0.0 —— 执行卡死修复 + 响应性能优化 + Issue #23 硬编码色 token 化

### 一、修复：正在执行的测试突然卡住（P0）

**根因不是业务逻辑，是插件在 async 函数里做了阻塞 I/O。**

`MiniGateway100Plugin` 的 `send()` 是 `async def`，但内部直接调用 pyserial：
`self._serial.write(...)` 与 `self._serial.read(1)`（循环读到 `;`）。pyserial 是**同步** API，
`read()` 会阻塞调用线程直到超时——而它跑在 asyncio 的**事件循环线程**上。

后果是整个进程被拖死，不只是这一条命令：

- 执行计划的进度无法通过 WebSocket 推出去 → 界面上「执行卡住不动」
- 期间**所有** API 请求排队等待 → 任何按钮点击都像卡死

**实证测量**（发一条 MG100 命令，同时轮询 `/api/health`）：

| 阶段 | 平均 | 最大 | 6 秒内完成请求数 |
|---|---|---|---|
| 修复前（空闲） | 15.2 ms | 114 ms | 198 |
| 修复前（命令中） | 24.7 ms | **2024 ms** | 243 |
| **修复后（命令中）** | 6.6 ms | **16 ms** | **915** |

2024 ms 恰好等于插件的 `timeout = 2.0`——铁证。

**修复**：新增 `backend/app/core/blocking.py`，提供共享线程池与 `run_blocking()`，
把同步设备调用移出事件循环。落地位置：

| 文件 | 改动 |
|---|---|
| `app/core/blocking.py` | 新增：16 线程的 `BLOCKING_POOL` + `run_blocking()` |
| `app/communication/__init__.py` | `_run_in_thread()` 改为委托给它，不再另建线程池 |
| `plugins/mini_gateway100_plugin.py` | `write` / `read` / `reset_input_buffer` / `Serial()` 构造 / `close()` 全部线程化；整帧读取抽成 `_serial_read_frame_sync()` |
| `plugins/peakcan_plugin.py` | `Bus()` 构造 / `bus.send()` / `bus.shutdown()` 线程化 |

吞吐提升约 **3.8×**，命令期间 P99 延迟从 2 s 降到 16 ms。

### 二、优化：按键卡顿与加载等待

新增 `frontend/src/hooks/usePolling.ts`，替换散落在各页的裸 `setInterval`。解决两个问题：

1. **隐藏页签仍在轮询** —— 切走后各页仍以 2–5 s 频率打后端，白白占用正在跑测试的机器资源
2. **慢响应会叠加** —— 请求耗时超过间隔时下一个 tick 照常触发，越慢越堵

行为：`document.hidden` 时跳过；上一次请求未结束不发起新的；回到页签立即补一次。

接入 6 处：`Executions`(2s) / `ExecutionPlanner`(2s) / `Logs`(5s) / `DebugTerminal`(5s) /
`Dashboard` / `CustomDashboard`。

### 三、Issue #23：172 处硬编码色 token 化

静态扫描 `frontend/src`：硬编码十六进制 **207** 处，扣除调色板定义本身
（`tokens.ts` 29 + `cssVars.ts` 注释），实际需治理 **170** 处，集中在
`DebugTerminal`(40)、`dashboard/widgets.tsx`(33)、`Dashboard`(16)、`Executions`(13)、
`CustomDashboard`(11)、`AIChat`(12)、`registry`(8)、`ParsedTrendChart`(8)、`StatusTag`(7)。

**新增应用级语义变量**（`cssVars.ts`，模式相关）：

- 表面：`--app-bg / --app-surface / --app-surface-muted / --app-surface-sunken / --app-hover`
- 描边：`--app-border / --app-border-strong`
- 文字：`--app-fg / --app-fg-muted / --app-fg-subtle`
- 交互：`--app-accent / --app-accent-hover / --app-accent-subtle`
- 状态：`--app-pass`（仪器蓝）/ `--app-fail`（信号红）/ `--app-warn` / `--app-running`
- 场景：`--app-code-bg/fg`、`--app-danger-bg`、`--app-bigscreen-bg`、`--app-on-dark`
- 图表色序：`--app-series-1…8`（由调色板派生，替换 AntD 彩虹盘）
- 终端：`--term-*`（调试终端**恒为深色**，不随主题翻转，符合串口终端习惯）

语义收敛：

- 绿色 `#52c41a`（PASS / 已连接）→ `--app-pass`（仪器蓝，与 #20 约定一致），**绿色彻底退出**
- `#ff4d4f` → `--app-fail`；`#faad14`/`#fa8c16` → `--app-warn`；`#1677ff` → `--app-accent`
- 终端 sent=`--term-sent`(蓝) / received=`--term-recv`(中性) / data=`--term-data`(琥珀)
- `main.tsx` 的 `colorPrimary` 改为引用 `blue[500]`；`theme/index.tsx` 的 Layout 背景改用 `graphite`

**结果**：`frontend/src` 中除 `theme/tokens.ts`（调色板定义，29 处，应保留）外，
**硬编码色归零**。

### 四、验证

| 项 | 结果 |
|---|---|
| `Test/` 7 个脚本 | 全 PASS |
| 端点回归（16 个） | 全通过 |
| 设备命令期间 `/health` 最大延迟 | **16 ms**（修复前 2024 ms） |
| `tsc --noEmit` / `npm run build` | 通过 |
| dev server 新模块 | `DebugTerminal` / `widgets` / `Dashboard` / `cssVars` / `usePolling` 均 200 |
| 数据完整性 | 用例 89 条、设备 DEV-001~004 完整 |

---

## 2026-10-17: 工程配置可视化 —— 仪表盘画 layout 图、执行计划展开用例（v0.17.1）

v0.17.0 把工程配置展示出来了，但两段内容与用户心智不匹配，继续优化。

### 1. 仪表盘：直接显示 layout 缩略图

原来仪表盘段是参数表格（一串 `x/y/w/h` + `widgets` JSON），用户看不懂。

改为**把 `layout` 画成缩略图**：

- 12 列栅格，每个挂件按其 `x / y / w / h` 绝对定位
- 行高固定 **26px**（`LAYOUT_UNIT`），整块高度 = 总行数 × 26 + 8
  —— 实测「长稳视图」4 挂件 12 行 → 320px，「调试视图」3 挂件 14 行 → 372px
- 方框内显示**挂件标题 + 中文类型名**（解析值 / 趋势图 / 判定汇总 / 执行统计 /
  设备状态 / 通信日志）
- 配色走 `--flow-badge-*` / `--flow-canvas-bg` 变量，深/浅主题都正常
- 原始参数没有丢：折叠面板「查看原始参数」里仍可展开完整 `layout` + `widgets` JSON

脚本校验：两个仪表盘**越界挂件 0、缺标题 0**（`x + w ≤ 12` 全部成立）。

### 2. 执行管理器：展开计划项并显示测试用例

计划行本身只有「循环 1 次、最大并行 4、出错中止」，
真正要看的是**跑哪些用例、在第几组**。改为展开计划项：

| 列 | 内容 |
|---|---|
| 组 / 序 | `group_no` / `seq` |
| **测试用例** | 由 bundle 内的 `test_cases` 把 `testcase_id` 解析成**用例名称**（不再显示 ID） |
| 循环 | `loop_count` |
| 前置 / 后置延时 | `delay_before_ms` / `delay_after_ms`，0 显示 `-` |
| 设备 | `resolved_device_ids` 解析成**设备名称**，为空显示「自动推断」 |
| 节点数 | `node_count` |

顶部再补一行计划属性：整体循环次数、最大并行、出错策略、计划项数量。

脚本校验：2 个计划 4 个计划项，**用例名未解析 0**（全部命中 bundle 内用例）。

### 验证

`tsc --noEmit` + `npm run build` 通过；dev 可编译 `ProjectManager`；
`GET /api/projects/CANTestPeakCANandMGW` 数据完整，解析全部命中。

---

## 2026-10-17: 项目工程树状展开 + 主页面展示工程配置（v0.17.0）

### 需求

「项目工程」页面原先只有一个平铺表格，工程名与配置内容混在一行里，
看不到某个工程**具体包含了哪些配置**。改为：

- 左侧**树状列出已保存的工程名称**，可展开看到各配置段及条数
- **点击工程名 → 右侧主页面展示该工程的全部配置**

### 1. 左侧工程树

- 顶层节点 = 工程名（带版本 Tag、配置总项数、损坏标记）
- 子节点 = 7 个配置段，各带条数；条数为 0 的段降低透明度
- 支持展开/收起，选中态高亮

### 2. 右侧配置详情

点击工程名后调用 `GET /api/projects/{name}` 拉取该工程文件并渲染：

| 区域 | 内容 |
|---|---|
| 标题栏 | 工程名、版本、文件名、大小、导出时间；损坏文件给出错误提示 |
| 操作按钮 | 导入 / 下载 / 覆盖同步 / 重命名 / 删除（原表格行内操作上移） |
| 配置段概览 | 7 个 Tag，点击即只看该段 |
| 配置明细 | 每个配置段一张表 |

- **点单个配置段**只看该段，点工程名看全部
- **打开页面自动选中最近保存的工程**，不必先点一下才有内容
- 删除当前工程时同步清空详情面板，不残留失效数据

### 3. 通用配置表 `SectionTable`

工程各段 schema 差异极大（设备行与测试用例行几乎没有共同字段），
所以列不做预设，而是**从数据自动推导**：

- 取前 30 行字段并集、最多 8 列，主键列宽 200、其余 170
- 对象/数组用 `JSON.stringify` 后**截断到 60 字符，完整值放 `title` 悬停**
- 布尔渲染为「是 / 否」，空值渲染为 `-`
- `api_key_encrypted` / `password` / `secret` / `token` 一律不展示（bundle 本身已剔除，此处再兜一层）
- 超过 20 行分页（simple 模式），最多渲染 200 行，避免 89 条用例一次铺开

### 4. 清理

删除改造后失效的旧表格 `columns` 定义（87 行）与 `Table` 导入；
按钮文案改用已有 i18n 键（`common.import` / `common.download` / `common.rename` / `common.delete`）。

### 验证

`tsc --noEmit` + `npm run build` 通过；dev server 可编译 `ProjectManager`；
`GET /api/projects/CANTestPeakCANandMGW` 返回 200（545 KB），
7 段数据完整（模型 1 / 设备 4 / 插件 3 / Skill 5 / 用例 89 / 计划 2 / 仪表盘 2）。

---

## 2026-10-17: 流程图节点配色细化 —— 莫兰迪色调（v0.16.1）

Issue #22 合入后的配色细化反馈。此前「方案 A」为强调用形状/填充模式区分，
把多数节点做成了近黑深底 + 空心描边，实测观感偏重、且空心节点在面板里几乎看不见。

### 1. 节点面板菱形块补底色

面板里的「判断」此前是 `clip-path` 菱形 + **透明底**，看起来像什么都没有。
现在改为：菱形块**直接使用该类型的填充色**（与拖到画布上一致），
菱形通过一个小方块 `rotate(45deg)` 标识体现 —— 这样边框不会被 `clip-path` 裁掉，
文字也不会被切角。

### 2. 节点底色重排（整体向莫兰迪色调靠近）

低饱和、中明度的填充成为统一基调，**文字统一改白色**；循环是唯一例外（浅琥珀底 + 深琥珀字）。

| 类型 | 底色 | 文字 | 对比度 |
|---|---|---|:--:|
| 开始 | `#1D5B75` 深莫兰迪蓝 | 白 | 7.49 |
| 初始化 | `#427A94` 蓝灰 | 白 | 4.73 |
| 操作 | `#3D4752` 石墨灰（**不再是近黑的 `#1C2228`**） | 白 | 9.45 |
| 判断 | `#246F90` 仪器蓝（偏浅） | 白 | 5.60 |
| 循环 | `#F9E9CE` 浅琥珀 | `#875D21` 深琥珀 | 4.86 |
| 延时 | `#5A6672` 中灰 + 虚线 | 白 | 5.87 |
| 结束 | `#232A31` 深灰 | 白 | 14.51 |

七种底色的**白字对比度全部达到 WCAG AA（≥ 4.5:1）**。
循环原本直接用 `amber[700]`（`#B87A22`）只有 **3.01:1**，不达标，
故再向石墨压暗为 `mix(amber[700], graphite[900], 0.70)` = `#875D21`，提升到 4.86。

灰阶明度阶梯（保证黑白截图仍可区分）：结束 2.2 < 操作 6.1 < 开始 9.0 < 延时 12.9 < 判断 15.9 < 初始化 17.2 < 循环 82.9。

### 3. 连接点统一仪器蓝

- 所有连接点改为 **仪器蓝 `#2296C4` + 浅色轮廓线**，不再随节点类型变色
- **选中时高亮**：连接点变 `blue[300]` 并加外圈蓝环（`.react-flow__node.selected .react-flow__handle`）
- **判断的是/非出口保留深浅对比**，但同属蓝色系：是 = `#156B8C`（深）、非 = `#8FCBEA`（浅）
- 优先级处理：选择器加 `.react-flow` 前缀提升权重，避免被 reactflow 自带样式覆盖

---

## 2026-10-17: 流程图编辑器 UI 统一：方案 A（单色系）+ 循环节点改用琥珀（Issue #22）（v0.16.0）

### 背景

`TestFlowEditor.tsx` 内有 **48 处硬编码十六进制色**，横跨 7 个色相（绿 / 红 / 蓝 / 琥珀 / 紫 / 青 / 橙），
全部取自 AntD 默认调色盘。最严重的是**语义污染**：开始节点绿、结束节点红，
而系统里红色专属于 FAIL/ERROR —— 工程师会把红色「结束」误读成「这条流程失败了」。

按 Issue 决策采用**方案 A**：以 Graphite 明度 + Instrument Blue 为底，节点类型靠
**图标 · 形状 · 填充模式**区分；**唯一例外：循环节点使用琥珀**。不新增色相。

### 1. 新增 `src/theme/cssVars.ts`

画布里有 SVG `fill`、ReactFlow `Handle`、`<pre>` 等拿不到 antd JS 主题对象的角落。
新增模块把 `tokens.ts` 的色阶**派生为 CSS 自定义属性**（`--g-*` / `--b-*` / `--a-*` / `--r-*`
+ 一组 `--flow-*` 语义变量），由 `ThemeProvider` 注入 `<style>`：

- 全部取值由 `tokens.ts` 计算而来（含 `mix()` 线性混色），**不二次硬编码任何 hex**
- 浅/深两套表面值挂在 `:root` 与 `:root[data-theme='dark']`，自动跟随主题切换
- 实测取值：画布底 浅 `#FFFFFF` / 深 `#0E1114`；循环色条两态均为 `#E8A33D`；
  选中环 `rgba(34,150,196,.45)`；琥珀文字 浅 `#B87A22` / 深 `#E8A33D`

### 2. 节点类型编码表（已落地）

| 类型 | 编码 | 颜色来源 |
|---|---|---|
| 开始 | 描边空心 + 蓝文字 | `--flow-node-outline-*` |
| 初始化 | 低饱和蓝底 + 蓝文字 | `--flow-node-tint-*`（12% 蓝，由 `mix()` 派生） |
| 操作 | 石墨实心 | `--flow-node-solid-*` |
| 判断 | **菱形**（形状编码，颜色不参与） | `--flow-node-weak-bg` + 石墨描边 |
| **循环** | 深底 + **1px 琥珀描边 + 左侧 3px 琥珀色条** + 琥珀图标文字 | `--flow-loop-*` |
| 延时 | **虚线**边框 + 弱化文字 | `--flow-node-dashed-*` |
| 结束 | 弱化深底（**不再是红色**） | `--flow-node-dim-*` |

脚本校验确认 `nodeSurface()` 的 7 个分支中，**只有 `loop` 分支引用琥珀**。

### 3. 琥珀用法边界

琥珀在系统里的既定语义是「运行中 / 需注意」。为避免「循环节点」被误读成「正在运行」，二者走**不同形态通道**：

1. **循环（类型）** = 静态琥珀描边 + 左 3px 色条 + 琥珀图标 —— 节点固有属性，**静止不动**
2. **运行中（状态）** = `NodeRuntimeRing` 外圈**脉冲光晕**（`flow-pulse` 呼吸动画）
   + 右上角 `SyncOutlined` 旋转角标 —— 临时状态，**动态可见**
3. 多个循环共存时色条**恒为 3px**，不随数量变化

### 4. 与配色无关的共用修复

| 修复项 | 做法 |
|---|---|
| 48 处硬编码色 → token | 全部改为 CSS 变量（含 `rgba()` 徽标底色） |
| 结束节点不再用红色 / 绿色彻底移除 | 红专属于 FAIL/ERROR |
| 圆角统一 ≤ 6px | 取消开始 / 结束的 20px 胶囊 |
| 撤销 / 重做换原生图标 | `UndoOutlined` / `RedoOutlined`，**删除镜像翻转 hack**（此前「返回」与「撤销」都叫 ArrowLeft，重做则是同一个箭头水平翻转） |
| 工具栏按语义分 5 组 | ① 历史 · ② 编辑 · ③ 危险（删除）· ④ 视图 · ⑤ 提交（保存/生成代码），`Divider` 分隔 |
| 「生成代码」按钮去紫色 | 紫色 `#722ed1` 不在色板内，改为与保存一致的单一主色 |
| 画布网格 / 全屏背景 / 代码区改 token | 全屏不再出现「白色孤岛」，`<pre>` 不再是写死的 VSCode 深色 |
| 节点面板 | 宽度 120 → **148**，深色卡片 + hover 抬升 + 拖拽手型反馈 |
| AntD 预设语义色清除 | `cyan` / `geekblue` / `purple` / `blue` / `green` Tag 全部改为中性或主题变量 |

### 验证

- 脚本逐条核对验收清单：**无硬编码 `#xxxxxx`、无 `rgba()`、画布无红绿、仅 `loop` 分支用琥珀、
  撤销/重做为原生图标且无 `scaleX` 残留、工具栏 5 组、圆角 ≤ 6px、面板 148px**
- `tsc --noEmit` + `npm run build` 通过；dev server 可编译 `TestFlowEditor` / `cssVars` / `theme`
- `Test/` 7 个脚本全 PASS
- 功能回归：新建**含 2 个循环的 7 节点**流程 → 保存 200、生成代码 200（6343 字符，含循环与延时），用例已清理

> 待人工目视确认：「黑白截图下五种类型可区分」「1280×720 无溢出」—— 需浏览器实看。

---

## 2026-10-17: 抽屉展开面积 + P3 页面级优化（Issue #21，从 #20 拆分）（v0.15.0）

Issue #20 的 P3（约 2 人日）拆分为独立 Issue **#21**，本版本实现并关闭。

### 1. 抽屉展开面积与交互（先修）

| 项 | 修复前 | 修复后 |
|---|---|---|
| 展开宽度 | 420px，执行结果/报告看不清 | `min(720px, 58vw)` —— 按视口收敛，小屏也留得出正文区 |
| 收起态交互 | 单击展开 | **单击展开；双击直接全屏** |
| 全屏按钮 | 已有 | **保留**（`Esc` 退出） |

### 2. 插件中心：三路由合并为一个

`/plugins`、`/plugin-editor`、`/skill-editor` 三个平级入口合并为**一个 `/plugins` 路由**，
内部三个 Tab（插件管理 / 插件编辑器 / Skill 编辑器）：

- 编辑器面板改为 `lazy()` 懒加载，不进首屏包
- **旧路由保留**：`/plugin-editor`、`/skill-editor` 仍可访问并自动落到对应 Tab，
  既有链接与书签不失效
- 页面内原本跳编辑器的按钮/链接改为切 Tab

### 3. ⌘K / Ctrl+K 全局命令面板

- 快捷键 `⌘K`（macOS）/ `Ctrl+K`（Win/Linux）唤起，`Esc` 关闭，顶栏也有搜索入口
- 搜索范围：左侧 8 项导航 + 顶栏 2 项 + 输出区 2 Tab + **设备（按设备ID号/名称）** + **测试用例（直达流程图）**
- `↑↓` 选择、`Enter` 打开；结果为「导航 / 设备 / 用例」分组
- 导航定义抽到 `src/config/navigation.tsx`，侧栏、顶栏下拉、命令面板**共用同一份**，不会再漂移

### 4. 三栏布局

| 页面 | 结果 |
|---|---|
| 执行计划 `/execution-plans` | 复核发现**原本已是三栏**（`Row` + `Col` 6/13/5：计划列表 / 计划项编排 / 属性校验），本次补齐了缺 width 的「用例」列 |
| 调试终端 `/debug-terminal` | 原为 `设备列表 \| 收发窗口` 两栏，新增**第三栏「指令 / 历史」**（按设备记录，点击即填入输入框），构成 `设备选择 \| 收发窗口 \| 指令/历史` |

### 5. 流程图沉浸模式

进入 `/testcases/:id/flow` 时侧栏自动折叠、输出区让位；顶栏出现**「退出沉浸」**按钮，
离开路由自动恢复。用户不会被"没有菜单"困住。

### 6. 项目向导（`/projects`）

三步引导：**选配置段 → 命名 → 确认生成**，复用现有"另存为"能力。
新增工程**不影响当前系统配置**（导引里明确说明；要清空工作区请用「新建项目工程」）。

### 7. P2 收尾：剩余表格页应用规范

`Logs` / `Reports` / `Plugins` / `ExecutionPlanner` / `Executions` / `TestCases`
全部改用 `DataTable`，并补齐缺失的列宽，消除 dev 下 `[DataTable] columns without an explicit width` 告警。

### 8. 无障碍

- 新增 `:focus-visible` 焦点环（仪器蓝 `#2296C4`），鼠标点击不显示、键盘聚焦才显示
- 新增 `prefers-reduced-motion` 媒体查询，系统开启"减弱动效"时关闭动画与过渡

### 验证

`tsc --noEmit` 与 `npm run build` 通过；dev server 可编译全部新模块；
`Test/` 7 个脚本全 PASS；15 个端点失败数 0；用例 89 条、设备 DEV-001~004 完整。

---

## 2026-10-17: GUI 三区布局重构（Issue #20，P0–P2）（v0.14.0）

> Issue #20 的方案文档 `docs/UI_REDESIGN_PLAN.md` 与预览页 `docs/ui-preview-*.html`
> **未提交到仓库**（仅存在于本地），因此按 Issue 正文的规格实现。

### P0 主题与 Token

新建 `src/theme/tokens.ts`，三层结构（primitives → semantic → component）：

| 色系 | 主值 | 分工 |
|---|---|---|
| Graphite 石墨灰 | `#0E1114` ~ `#EDF1F5` | 中性 ~90% |
| Instrument Blue 仪器蓝 | `#2296C4` | 唯一交互色：主按钮 / 选中 / 链接 / **PASS** |
| Amber 琥珀 | `#E8A33D` | 运行中 / 需注意 |
| Signal Red 信号红 | `#FF7B72` | **FAIL / ERROR**（状态功能色） |

`src/theme/index.tsx` 的 `ThemeProvider` 接入 `theme.darkAlgorithm`，
主题模式写入 `localStorage` 并同步 `document.documentElement.dataset.theme`，顶栏可一键切换。

### P1 布局与导航（左侧 3 组 8 项）

`AppLayout.tsx` 重写：

- **左侧**：208 / 56 折叠，3 组 8 项
  - 配置与接入(1)：设备管理
  - 设计与编写(4)：测试用例、AI 助手、执行管理器、调试终端
  - 系统(3)：插件中心、模型配置、项目工程
- **顶栏**(56)：看板▾（仪表盘 / 自定义仪表盘）、工具▾（通信日志）+ 语言 / 主题 / 重启
- **状态条**(32)：后端在线、已连接设备数、运行中任务数（任意页面常驻）

补齐 i18n 词条（分组名、顶栏、状态条、输出区），中英 100% 覆盖。

### P1·B 输出 / 交付区（右侧抽屉）

新建 `OutputDock.tsx` 与全局 store `stores/outputDockStore.ts`（Zustand —— 展开/pin/Tab 属跨页状态，
放组件里会在切页时丢失）：

| 状态 | 宽度 | 进入 / 退出 |
|---|---|---|
| ① 收起（默认） | 34px 竖条 | 配置页默认态 / 点竖条展开 |
| ② 展开 | 420px | 点箭头 或 **点「启动」自动展开** / 未 pin 时切页自动收起 |
| ③ 全屏 | 铺满工作区 | 展开态点全屏 / `Esc` 退出 |

- 双 Tab：测试执行（`PlayCircleOutlined`）、输出报告（`FileDoneOutlined`）
- pin 持久化到 `localStorage`；未 pin 时切左侧菜单自动收起
- 收起态竖条显示运行中任务数（>0 时琥珀色徽标）
- 任意页面点「启动」→ `openDock('executions')` 自动展开并切到测试执行 Tab
- 当路由本身是 `/executions` 或 `/reports` 时抽屉让位，避免与路由页重复渲染导致重复 WebSocket

### P2 组件规范（闭环 #17 / #19）

新建 `src/components/ui/`：`DataTable`（强制列宽 + `scroll.x`，dev 下对缺 width 的列告警）、
`StatusTag`（图标 + 文字 + 颜色三重编码）、`PageContainer`、`EmptyState`、`MonoText`。
已在设备管理页落地示范（含 `device_key` 列宽、状态用 `StatusTag`）。

### 其它验收项

- **`.big-dash` 的 4 处 `!important` 已全部删除** —— 改为提高选择器特异性
  （`.big-dash .ant-statistic .ant-statistic-title` 等），不再阻断主题切换
- **全站无残留 `ExperimentOutlined` 烧杯** —— 已统一改为 `DiffOutlined`（预期 vs 实际）

### 验证

`tsc --noEmit` 与 `npm run build` 通过；dev server 可正常编译全部新模块；
`Test/` 7 个脚本全 PASS；15 个端点失败数 0。

> **未完成（Issue #20 的 P3 页面级优化）**：总览重构、执行计划三栏、调试终端三栏、
> 流程图沉浸模式、插件三页路由合并、⌘K 搜索、项目向导，以及 P2 剩余表格页改造。
> 该阶段约 2 人日，Issue 保持开启。

---

## 2026-10-17: 设备ID号（稳定标识）+ 切换设备重生成代码 + 加载性能优化（v0.13.0）

### 1. 设备ID号：用稳定标识替代易变主键

v0.12.1 修掉了"失效绑定导致用例不执行"，但那只是**事后补救**。真正的结构性问题是：
设备**删除后重新添加会拿到新的主键**，而用例把这个主键写死在流程里，必然会再次失效。

因此引入**设备ID号（``device_key``）**——一个由用户掌握、稳定不变的业务标识：

| 层 | 内容 |
|---|---|
| 数据模型 | `Device.device_key`（`VARCHAR(64)`，**唯一索引**）；启动迁移时按创建顺序自动回填 `DEV-001`、`DEV-002`… |
| 用例绑定 | 流程节点的 `config.device_key`；上线时把存量 `device_id` 绑定**回填为 device_key（93 个节点）** |
| 解析顺序 | `device_key` → 旧 `device_id`（兼容）→ 命令推断出的协议；旧 id 悬空时仍回退，行为不劣化 |
| 唯一性 | 创建时重复 → **409**；更新时与其它设备冲突 → **409** |
| 换硬件的正确姿势 | 把**同一个设备ID号赋给新设备**，原有用例无需任何改动 |

### 2. 切换设备接口（切换后自动重新生成代码）

`POST /api/testcases/{id}/switch-device`，按**设备ID号**重新绑定，并**立即返回重新生成的代码**：

- `to_device_key`（必填）：目标设备ID号
- `from_device_key`（可选）：只切换当前绑定该设备的步骤；留空则切换本用例**全部**已绑定步骤
- 返回：`changed_nodes`（逐个节点的前后绑定）、`device`、**`code`** 与 `summary`

这样"换设备后代码还是旧的"这类漂移被消灭在接口里——切换与重新生成是**一个原子操作**。

前端：用例列表每行新增 **切换设备** 按钮（选择目标/来源设备ID号），完成后显示"已切换 N 个步骤 → DEV-00x，已重新生成代码"。
设备列表新增 **设备ID号** 列（可点击修改）。

配套接口：
- `POST /api/testcases/backfill-device-keys` —— 把旧 `device_id` 绑定翻译成 `device_key`（幂等）
- `GET /api/testcases/stale-devices` —— 报告失效绑定（已支持按 device_key 判定）

### 3. 加载性能优化

先量化：后端所有列表接口 **25~50 ms**、数据量也很小（用例 89 / 执行 46 / 日志 3721 行）。
所以慢不在后端，而在前端：

**① dev 依赖未预打包（主因）**
`node_modules/.vite/deps` **是空的** —— 意味着 dev 模式下每打开一个页面都要逐文件拉取
antd、图标、reactflow 等（antd 单包数千个模块）。在 `vite.config.ts` 增加
`optimizeDeps.include`（react / antd / 图标 / reactflow / recharts / markdown / grid / axios / dayjs / zustand），
重建后 **deps 从 0 → 32 个预打包文件**，页面切换从"数千个请求"降为"几十个"。

**② 执行页 WS 消息逐条触发整页重渲染**
`Executions.tsx` 有 1382 行，而 200ms 周期用例每秒会产生多条帧，
每条都 `setLines(...)` → 整页重渲染 → 页面"反应慢"。改为**批量合并**：消息先入缓冲，100 ms 统一 flush 一次
（暂停期间的缓冲逻辑不变，卸载时兜底 flush）。

### 4. 验证

| 项 | 结果 |
|---|---|
| 设备ID号分配 | `DEV-001`~`DEV-004` 自动分配；新建自动取 `DEV-005`；重复 → 409 |
| 存量绑定回填 | **93 个节点** `device_id → device_key`；失效绑定 **0** |
| 切换设备 + 重生成代码 | **15/15**：切换 4 个节点、返回重新生成代码（8417 字符）、与 `generate-code` 结果一致、可切回还原 |
| 真实执行（按 device_key 解析） | `tc_9158200f` **passed**，通信日志 **+42** |
| `Test/` 全部 7 个脚本 | 全 PASS（带统一重连，避免连续跑时设备互相干扰） |
| 功能套件 | 设备ID号 15/15、MG100 29/29、接口 32/32、附件 7/7、工程文件闭环 PASS |
| 端点回归 | 15 个失败数 0；用例 89 条完整 |
| 前端 | `tsc --noEmit` + `npm run build` 通过 |

---

## 2026-10-16: 修复「用例无法执行 + 通信窗口无消息」——失效的设备绑定（v0.12.1）

### 现象

用例能启动，但**执行中的通信窗口完全没有任何消息**；步骤直接判失败。

### 根因：流程里硬编码的 `device_id` 已失效

设备**删除后重新添加会拿到新的 id**（名称与协议不变）。而流程节点把设备写死在
`config.device_id` 上，于是所有指向旧 id 的流程全部悬空：

```
步骤结果: [未执行] Device dev_30a07f0a is not connected
```

执行引擎 `_resolve_device()` 只要看到 `device_id` 就**无条件返回**，不做任何存在性校验；
随后 `send_command()` 抛错 → 步骤失败 → **一条指令都没下发 → 通信窗口自然是空的**。

实测范围：89 个流程中 **9 个绑定了设备，且 9 个全部失效**
（`dev_7d2cc656` 被 6 个用例引用、`dev_30a07f0a` 被 5 个引用）；
其余 80 个未绑定设备、靠协议推断，因此不受影响——这也解释了"部分用例是好的"。

### 修复

1. **执行引擎：绑定的设备必须先有效**
   `_resolve_device()` 改为先查库校验：
   - 存在且已连接 → 正常返回
   - **不存在（悬空 id）→ 记 WARNING 并回退到协议推断**（与运行时同一套推断逻辑，不会串台）
   - 存在但未连接 → 返回 `None`，**绝不静默改投别的设备**（否则会把 CAN 报文发给网关，
     测试看起来"跑了"实际没发），并在 `_missing_device_hint()` 里点名该设备："请先连接该设备"

2. **清理存量数据：`GET/POST /api/testcases/stale-devices` / `rebind-devices`**
   扫描所有流程，把失效 id 按**节点自身命令推断出的协议**改指向当前设备。
   本次修复 **93 个节点**（`dev_7d2cc656 → dev_9fe2d1cf`、`dev_30a07f0a → dev_0b343a10`），修复后失效绑定为 **0**。

3. **协议推断补漏**
   节点命令 `打开 PCAN 通道：can.Bus(interface='pcan', …)` 未被识别为 peakcan，原因有二：
   `_PYCAN_FN_RE` 的备选项里**没有 `can.Bus`**，且用的是**行首锚定 `match`**，被中文前缀挡住。
   已补上 `can\.Bus|Bus`，并改为 `search`。

4. **前端预防**：测试用例页在检测到失效绑定时弹出告警条 + **「重新绑定设备」** 按钮，
   说明"为什么通信窗口没消息"，避免下次再静默踩坑。

### 顺带修掉测试不稳定（非产品问题）

`Test/test_ws_monitor.py` 偶发失败于"未收到 `execution_completed`"：
- 状态轮询会**抢在 WS 终帧之前**退出循环 → 改为退出后再收尾排空在途消息
- 该用例是 200ms 周期发送的长时间用例，**60s 等待窗口不够** → 改为等到执行真正进入终态（上限 300s）

### 验证（真实硬件）

| 用例 | 修复前 | 修复后 |
|---|---|---|
| `tc_9158200f`（PeakCAN，绑定 `dev_30a07f0a`） | failed / `is not connected` | **passed**，通信日志 +42 |
| `tc_7653d5b2`（PeakCAN） | — | **passed**，+4 |
| `tc_fc0bb5d1`（MG100，绑定 `dev_7d2cc656`） | — | **passed**，+34（真实响应 `2000,1.0,120000,…,MGW100_V1.4.8`）|
| `tc_799c722d`（MG100） | — | **passed**，+36 |
| WebSocket `/ws/executions/{id}` | — | 收到 `connected` + `step_started`×N + `step_completed`×N + `execution_completed` |
| 失效绑定 | 9 个用例 | **0** |
| `Test/` 全部 7 个脚本 | — | **连续两轮全 PASS** |
| 功能套件 + 15 个端点 | — | 29/29、32/32、7/7、PASS；端点失败数 0 |

---

## 2026-10-14: 新建项目工程 + AI 助手改版（附件/布局）+ 性能优化与国际化（v0.12.0）

### 1. 项目工程：新建项目工程

新增 `POST /api/projects/new`，清空工作区以开始新项目，**默认保留 AI 模型配置**
（接口地址与 API Key 属于环境配置而非项目数据，每次新建都重填是纯粹的摩擦）。

- 清空范围：设备 / 插件 / **Skill（磁盘上的 Markdown）** / 测试用例（含流程图）/ 执行计划 / 仪表盘
- **执行历史与通信日志不删除**（不是"配置"）
- 必须显式 `confirm: true`，否则 400；可传 `keep_models: false` 连带清模型
- 返回每个配置段的清除条数与 `kept` 列表，前端如实展示"清空了什么、保留了什么"

前端在「项目工程」页新增同名按钮 + 破坏性确认弹窗（列出将被清空的段、可勾选是否保留模型）。

实测 21/21：清空 104 项、模型保留、导入备份 bundle 后 7 段计数全部还原。

### 2. AI 助手改版

**布局**：输出区（对话 / 生成的用例 / 项目记忆 / 查询结果）移到**上方**，
输入区（含模型选择、Skill、附件）固定在**下方**——符合"上面看结果、下面继续聊"的直觉。

**附件（文件 + 图片）**：

| 类型 | 处理 |
|---|---|
| 文本文件（`.txt/.md/.csv/.log/.json/.py/…`） | base64 解码后作为带标记的正文块内联进消息 |
| 图片 | 按 provider 组装多模态内容：OpenAI 系用 `image_url` data URI，Anthropic 用 `source.base64` |
| 超长文本 | 截断到 12 万字符并标注 |
| 模型不支持视觉 | 捕获报错后**自动降级为纯文本重试**，并在回复前加醒目提示，而不是抛错 |

实测 7/7：AI 正确读出文本附件里的 `MG100-SECRET-8823`；
**当前 deepseek 模型支持视觉**——2×2 纯红 PNG 被识别为"红橙色 / 砖红 #C84637"。

### 3. 性能优化（看板待办：启动速度 + 大数据量日志渲染）

**数据库写入（日志热路径）**：

- `CommunicationLog` 的列上 `index=True` 与 `__table_args__` 里的 `idx_logs_*`
  **重复建了索引**——同一列上两套一模一样的索引，每写一条日志都要维护两遍。
  移除 `index=True`，并在轻量迁移里 `DROP INDEX IF EXISTS` 掉历史遗留的 `ix_*`。
  **索引数 9 → 6**，写入放大减半，查询计划不变（同名 `idx_*` 仍在）。
- 新增 SQLite PRAGMA 调优（连接级）：`journal_mode=WAL`（读写不互相阻塞）、
  `synchronous=NORMAL`（配合 WAL 安全且省掉每次提交的 fsync）、
  `cache_size=-16000`（约 16MB 页缓存）、`temp_store=MEMORY`。
  **`foreign_keys` 保持 OFF**：代码里存在先删父表的批量操作，贸然开启会变成运行时报错。

**启动速度**：`lifespan` 加分段计时并写入日志，慢启动可归因到具体步骤
（实测：`database initialized: 68 ms`、`stale state reset: 197 ms`）。
前端延续 v0.11.0 的路由级分包。

**大数据量日志渲染**：通信日志表格开启**虚拟滚动**（`virtual` + `scroll.y`），
每页可调到 200 条也只渲染可视行；页大小选项补齐 20/50/100/200，并给关键列加宽度。

### 4. 国际化（看板待办：中英文界面切换）

- 新增 `frontend/src/i18n/`：`messages.ts`（词条）+ `index.tsx`（`LanguageProvider` / `useI18n`）
- `t(key, vars)` 支持 `{name}` 占位符；**未翻译的键回退到中文**，因此可增量翻译而不会显示裸 key
- 语言选择写入 `localStorage`，首次进入按浏览器语言自动判定
- 顶栏新增语言切换下拉；同步切换 antd 的 locale 包与 dayjs 语言（日期选择器一并生效）
- 已翻译范围：导航 15 项、通用动作/名词、设备管理、项目工程、接口配置弹窗（含 30 个接口参数名）
- **键覆盖率 100%（103/103）**；尚未接入的页面按上述回退策略保持中文

### 5. 验证

| 项 | 结果 |
|---|---|
| 新建项目工程 | 21/21（含完整还原） |
| 附件（文本 + 图片） | 7/7，模型支持视觉 |
| 设备接口 / MG100 以太网 / 工程文件闭环 | 32/32、29/29、PASS |
| `Test/` 全部 7 个脚本 | 全 PASS |
| 端点回归 | 14 个失败数 0 |
| 索引与 WAL | 索引 9→6，`journal_mode=wal` |
| 启动计时 | db 68ms、stale reset 197ms |
| i18n 键覆盖 | 103/103 = 100% |
| `tsc --noEmit` / `npm run build` | 通过 |

---

## 2026-10-14: MG100 以太网 + 设备接口可配置 + 修复 GitHub Open Issue（v0.11.0）

### 1. Mini Gateway 100 插件支持以太网

用户确认：**MG100 支持以太网，端口 6025，默认 IP 192.168.0.120**；PeakCAN 不支持，不改。

插件原来把传输写死在 `connect()` 里（`import serial` + `serial.Serial`），完全绕过了平台通用通信层。
改造为**双传输**（照 `rigol_oscilloscope_plugin.py` 的 `TRANSPORTS` 模式）：

| `transport` | 参数 | 说明 |
|---|---|---|
| `serial`（默认） | `port` / `baudrate` | 与改造前行为完全一致，向后兼容 |
| `ethernet` | `host`（默认 `192.168.0.120`）/ `tcp_port`（默认 `6025`）/ `connect_timeout` | asyncio TCP |

要点：

- 抽出 `_write_frame()` / `_read_frame(timeout)` / `_flush_input()` 三个传输原语，串口与以太网共用同一套收发逻辑
- 以太网收帧带回退缓冲（一次 `read(4096)` 而非逐字节），超时返回已收部分，不会挂死
- **键名冲突**：串口的串口号占用 `port`，故 TCP 端口另用 `tcp_port`，避免同一字段两种语义
- 连接失败给出可操作报错（超时 / 不可达分别提示），而非静默成功

### 2. 设备管理：可手动配置连接方式（含 PCIe / PXI）

原来只能在「添加设备」时填地址，事后改不了。新增：

- `app/core/interfaces.py` —— **接口注册表**，7 种接口的参数单一数据源，前端按此动态渲染
  （串口 / USB / 以太网 / **PCIe** / **PXI** / CAN / GPIB）
- 新增 `GET /api/devices/interfaces`、`GET|PUT /api/devices/{id}/interface`
- 切换接口时**清空其它接口的地址列**（否则切到以太网后 `serial_port` 仍显示并参与执行管理器的资源键计算），
  并**移除其它接口的 config 键**（否则把 `baudrate` 交给 TCP socket）
- 前端新增「配置接口」弹窗（`InterfaceConfigModal`），按接口类型动态出字段

参数存放：能落到 `devices` 列的用列（`serial_port`/`ip_address`/`port`/`visa_address`/`can_channel`），
其余进 `config` JSON。PCIe 用 `bdf`（如 `0000:01:00.0`），PXI 用 `chassis`+`slot`（VISA 资源 `PXI0::2::INSTR`）。

### 3. 通信层：新增 PCIe / PXI，修复以太网「假装连上」

- 新增 `PCIeInterface` / `PXIInterface`（`BusInstrumentInterface`），**明确模拟模式**：连接成功但收发均带
  `[Simulated PCIe:...]` 标记，且 `simulated` 属性可给 UI 打徽标（当前无内核驱动集成）
- **修复隐患**：`EthernetInterface.connect()` 失败时原本 `self._is_connected = True`（注释 "Allow mock fallback"），
  导致不可达设备也显示「已连接」并返回 `[Mock Ethernet]` 假数据。改为**默认严格报错**，
  模拟需显式 `simulate: true`（界面上就是以太网参数里的「模拟模式」开关）

### 4. GitHub Open Issue（16 个）

逐一核对后：**11 个为历史版本已修但未关闭**，本轮实际修复 5 个。

| # | 结论 |
|---|---|
| #8 | **修复**：9 个集合路由无尾斜杠返回 307（打包模式下会落到 SPA 兜底返回 index.html）。用 `main.py` 统一中间件内部改写路径，不逐个改路由。`/api/health`、`/api/ai/models` 等单资源路径不受影响 |
| #9 | **修复**：`test_codegen.py` 的 `os.chdir()` 改为 `sys.path` 导入（可从任意目录运行）；新增 `Test/_testutil.py`，`find_device()` 不再抛 `StopIteration`、`ensure_connected()` 连不上就 SKIP；修正 3 处过期断言（`parsed_results` 已改为 `{count,samples,last}` 逐回复序列；生成代码现为 `send_command(_r('...', ctx))`） |
| #10 | **修复**：文档与 `GET /` 自述的 `ws://.../ws` 不存在（403）。改为列出真实端点 `/ws/executions/{id}`、`/ws/devices/{id}`；同步修正 `API_SPEC.md`（`/ws/devices/{id}/monitor` → `/ws/devices/{id}`）与 `ARCHITECTURE.md` |
| #11 | **修复**：RIGOL `usbtmc` 默认 `/dev/usbtmc0` 在 Windows 必然失败。改为必须显式填 `device`，并按 OS 给出提示 |
| #12 | **修复**：前端单一 2.33 MB chunk → 路由级 `React.lazy` + `manualChunks` 分包（antd / 图标 / charts / flow / react / markdown / grid / http）。路由块降到 1.5–30 kB |
| #1 #2 #3 #4 #5 #6 #7 #13 #14 #15 #16 | 核对为**历史已修**：复制粘贴与节点类型切换、循环节点命令/预期、while 进入/跳出条件、节点输入输出、初始化节点、PeakCAN 10047 提示、时区、NaN 防御、`is_rx` 自回环过滤、`_errorMessage` 422 数组 codegen 保存失败（均已在 v0.7.0~v0.10.0 落地） |

### 5. 验证

| 项 | 结果 |
|---|---|
| MG100 以太网（mock TCP 服务器） | 29/29，HELLO/SYSID/GETVOLT 解析正确，帧格式 `@11_…;` |
| 设备接口配置 | 32/32，切接口清空旧列、必填校验、PCIe/PXI 模拟连接、以太网不可达正确报错 |
| 工程文件闭环（回归） | 7 段，二次导入 `created=0`（幂等），不含 `api_key_encrypted` |
| `Test/` 全部 7 个脚本 | **全 PASS**（test_codegen / result_parsing / ws_monitor / parser_unique_and_trend / mg100_skill_syntax / serial_multiline / can_comlog） |
| 集合路由无尾斜杠 | 10 个路径全部 200；`/api/health`、`/api/ai/models` 仍 200 |
| 前端构建 | `tsc --noEmit` + `npm run build` 通过，路由块 1.5–30 kB |

---

## 2026-10-13: AI 助手增强 + 项目工程文件 + 流程图代码生成修复（v0.10.0）

### 0. 版本号统一（遗留项）

`backend/app/core/config.py` 的 `APP_VERSION` 一直是 `1.0.0`，与看板口径（v0.9.0）脱节。
连同 `backend/aitestlab.nsi` 的安装包版本号一起同步为 **v0.9.0 → 本次发布 v0.10.0**。

### 1. 修复：流程图编辑后重新生成代码失败（P1）

**现象**：改动流程图后再点「生成代码」不生效；**未改动**的流程图反而能正常生成。

**根因（实证复现）**：`TestFlowEditor.handleSaveFlow()` 用**裸 `catch`** 把 `PUT /flow` 的
**任何**失败都当成「流程还不存在」，回退 `POST /flow`；而 `POST` 同样返回 400（解析项名称为空 / 重名，
`_validate_parser_names` 拦截）→ 外层弹出「保存失败」。但 `handleGenerateCode()` **并未中止**，
仍继续调用 `POST /generate-code`——后端读的是**库里上一次保存成功的旧版本**，于是生成成功却是旧代码。

复现证据（`tc_f80378e9` 真实流程，临时用例）：

| 场景 | 保存 | 生成 |
|---|---|---|
| 未编辑 | 200 | OK（14982 字符） |
| 改节点标签 | 200 | OK（14990） |
| **新增空名解析项** | **400**（`40011`）→ 回退 POST 仍 400 | **OK（14990＝上一版旧代码）** |
| **解析项重名** | **400**（`40012`）→ 回退 POST 仍 400 | **OK（14990＝上一版旧代码）** |

**修复**：

1. `handleSaveFlow()` 改为返回 `Promise<boolean>`，**仅 404 才回退 `POST` 创建**；
   400/409/5xx 一律上报真实错误并返回 `false`。
2. `handleGenerateCode()` **保存失败即中止**，抽屉里直接说明原因（解析项名称为空/重复），
   不再拿旧版本"假装成功"。
3. 后端加固：`codegen_service.generate_python()` 的 `nodes[0]` 在**空流程**时抛 `IndexError` → 500，
   改为防御式归一化；`generate-code` 对空流程返回 **400 + `40013` 明确提示**而非 500。

### 2. AI 助手增强

| 能力 | 实现 |
|---|---|
| **预览生成的用例** | 新增 `TestCasePreviewModal`：名称/描述/整体预期/设备/标签 + 步骤表（命令、参数、预期、flow_type），预览弹窗内即可直接「添加到测试用例列表」 |
| **一键添加** | 原「一键导入全部」保留并改名为「一键添加全部」，单项「导入」改名「添加」 |
| **对话式修改用例** | 新后端 `ai_service.refine_test_cases()` + `POST /api/ai/refine-testcases`：把**当前完整用例集**连同自然语言指令交给模型，返回**完整修订集**（非 diff），前端整体替换。模型忘返回/返回不可解析 JSON 时**保留原用例**并告警，绝不静默清空用户成果 |

实测：指令「把第 2 步的等待时间从 1000ms 改成 500ms，并在最后增加一个步骤：读取版本号」
→ 步骤 2 `duration_ms` 由 1000 变 500，并新增步骤 3 `AT+VERSION?`。

### 3. 项目记忆文件（`Project_<项目名> Memory.md`）

- 新服务 `app/services/memory_service.py` + `app/api/memory.py`，文件落在 `backend/memory/`。
- `POST /api/ai/memory/extract`：AI 把对话提炼成 **决策 / 约定 / 事实 / 约束与风险** 四类 Markdown 要点
  （带已有记忆去重），前端可**先审阅修改再写入**。
- `POST /api/memory` 追加（`append`）或覆写（`replace`），每个条目带 `## 时间 · 标题` 小节。
- 前端「项目记忆」页签：项目名输入、提炼、编辑草稿、写入、查看/删除已有文件。

### 4. 项目工程文件（插件/Skill/用例/执行管理器/设备/仪表盘/模型 一体化）

- 新服务 `app/services/project_service.py` + `app/api/projects.py`，文件落在 `backend/projects/Project_<名>.json`。
- **导出**：7 个配置段可勾选，JSON 列的存储串解码为可读对象；**`ai_models.api_key_encrypted` 永不写入**。
- **导入**：先按 `id` 再按自然键（名称 / 名称+provider+model_name）匹配，已存在则更新——
  **重复导入零新增，幂等**。支持 `merge`（默认）与 `replace`（先清空该段，子表先删）。
- 导入时跳过机器相关字段（插件 `file_path`/`module_name`、设备 `status`/`last_seen`），避免声称"已连接"。
- 前端新增「项目工程」页面：导出下载 / 上传导入 / 另存为 / 覆盖同步 / 重命名 / 删除，并展示各段条数与导入结果。

**踩坑**：`Column.key` 不可信——`extra_meta = Column("metadata", Text)` 的 `key` 仍是 `"metadata"`，
`getattr(row, "metadata")` 取到的是 **SQLAlchemy `MetaData` 对象**，导致 `jsonable_encoder` 无限递归
（`RecursionError` → 裸 500）。改用 mapper 的 `get_property_by_column(col).key` 取真实属性名。

### 5. 验证

| 项 | 结果 |
|---|---|
| 工程文件全量导出 | 7 段：模型 1 / 设备 6 / 插件 3 / Skill 5 / 用例 88 / 计划 2 / 仪表盘 2 |
| 另存为 → 读取 → 导入 → 重命名 → 删除 | 全 200 |
| **导入幂等**（连导两次） | 二次导入 7 段 `created=0`（全为 updated） |
| **密钥泄漏检查** | 工程文件全文不含 `api_key_encrypted` |
| 记忆文件 | 写入/追加/列出/读取/删除全通过，文件名 `Project_AITestLab Memory.md` |
| 对话修改用例 | 真实模型调用，步骤 2 延时 1000→500 且新增步骤 3 |
| 空流程生成代码 | **400 + `40013`**（修复前 500） |
| 节点编辑后生成 | OK，代码含新标签与 `duration=500` |
| 回归：12 个既有 + 新增端点 | 失败数 **0**；计划校验 2/2 valid；代码生成 7426 字符 |
| `tsc --noEmit` / `npm run build` / `compileall` | 全通过（4259 模块） |

---

## 2026-10-09: 测试用例执行管理器（v0.9.0）

依据 `docs/PRD_执行管理器_ExecutionManager - Copy.md` 实施。用户拍板的三个决策：
① 只做**最小可用闭环**（运行时设备租约 FR8 与 WS 监控留后续）；② **先修时区 Issue #7 再动工**；
③ 冲突按设备粒度，且**两个不同设备共用同一端口也算冲突**。

### 1. P0 — 先修时区（Issue #7）

**根因**：后端 58 处全部 `datetime.utcnow()`（naive UTC）→ API 序列化输出**无时区后缀**
（`"2026-10-09T12:00:00"`）→ 前端 `new Date(t).toLocaleString()` 把无偏移的 ISO 串**按本地时间解析**
→ UTC+8 下所有时间戳**显示慢 8 小时**。另外 `datetime.fromtimestamp()`（本地）与
`utcfromtimestamp()`（UTC）与 `utcnow` 三者语义不一致。

**修复**：新增 `app/core/timeutils.py`

| 组件 | 作用 |
|---|---|
| `utc_now()` | 返回 aware UTC（替换全部 `datetime.utcnow`） |
| `from_timestamp()` | 统一 `fromtimestamp` / `utcfromtimestamp` 为 aware UTC |
| `parse_iso_utc()` | API 入参解析，无偏移串按 UTC 处理 |
| `UTCDateTime` 列类型 | **写**：剥离偏移存 naive UTC 串（与老数据字节一致、排序不变）；**读**：补回 UTC 变 aware |

全程无 naive/aware 混用，序列化自动带 `+00:00`，前端零改动即正确。

### 2. 数据模型

- 新增 `execution_plans`（模板，可重复运行）/ `execution_plan_items`（项）/ `execution_plan_runs`（批次，含 `plan_snapshot` 快照）
- `test_executions` 扩展 `plan_run_id` / `plan_item_id` / `iteration` / `group_no`——**单用例执行全为 NULL，既有统计口径不变**

### 3. 设备解析与冲突判定（核心）

`resolve_item_devices()` 三级解析：显式 `device_id` > 流程节点内 `device_id` > 协议推断，返回**集合**（非单值）。
新增**设备资源键**（`device:` / `serial:` / `can:` / `visa:` / `net:`），同一并行组内**资源键相交即冲突**——
因此「两台不同设备占用同一串口/CAN 通道」同样会被拦截。

| 级别 | 错误码 | 场景 |
|---|---|---|
| 🔴 Error（阻断） | `DEVICE_CONFLICT` / `PORT_CONFLICT` / `UNRESOLVED_DEVICE_IN_PARALLEL` / `PARALLEL_LIMIT_EXCEEDED` / `DUPLICATE_CASE_IN_GROUP` | 同组抢同一设备或端口、并行组内未确定设备、组大小超 `max_parallel`、同组重复用例 |
| 🟡 Warning | `DEVICE_OFFLINE` / `CANDIDATE_DEVICE_IN_PARALLEL` / `EMPTY_FLOW` / `UNRESOLVED_DEVICE_SERIAL` | 设备离线、多候选、空流程、串行项未确定设备 |

### 4. 调度语义

`group_no` 升序**组间串行**，同组**并行**（受 `max_parallel` 限制），单项的 N 次迭代**串行**，
`delay_before_ms` → 迭代1 → `loop_interval_ms` → 迭代2 … → `delay_after_ms`（前后置延时为**项级**，非每次迭代）。

### 5. 验证

| 项 | 结果 |
|---|---|
| 同设备并行 | `DEVICE_CONFLICT` 阻断 |
| **异设备同端口** | `PORT_CONFLICT` 阻断（临时把两台设备设为同一 `can0` 验证） |
| 并行组内未确定设备 | `UNRESOLVED_DEVICE_IN_PARALLEL` 阻断 |
| 组大小 > max_parallel / 同组重复用例 | `PARALLEL_LIMIT_EXCEEDED` / `DUPLICATE_CASE_IN_GROUP` 阻断 |
| 绕过前端直接 `POST /run` | **409 + 校验报告，不启动**（后端独立校验） |
| 真实硬件批次 | 3/3 passed，90s：组1 两项**同刻 16:42:50 开始**（并行）、PeakCAN 迭代 2 次、组2 **16:43:42 串行在后** |
| 时区 | API 输出 `2026-10-09T16:06:18+00:00`，老数据读出为 aware UTC |
| `tsc --noEmit` / `npm run build` / `compileall` | 全通过 |

---

## 2026-10-09: 启动按钮加载反馈 + 代码生成原文下发提示 + 修复过期回归断言（v0.8.6）

### 1. 启动测试用例「像卡住」——补加载反馈（UX，非后端慢）

- **实测**：`POST /executions/run` 只要 **43~179 ms**，执行列表/用例/设备接口各 24~31 ms，**后端并不慢**。
- **真因**：`TestCases.tsx` 的 `handleRun` 直接 `await executionAPI.run(tc.id)` **没有任何 loading 状态**，
  点击后按钮无变化、直到接口返回才弹提示+跳转 → 观感「卡住」。
- **修复**：新增 `runningId` 状态，点击即给该行的运行按钮挂 spinner（`loading={runningId === record.id}`），
  并 `finally` 复位、且同一时间只允许启动一个。

### 2. 流程图新增分支后「生成代码没有执行指令」——不是 bug，是填写方式

- 用户新增的 mini-Gateway100 节点，其「执行命令」填的是**中文描述**（如
  `配置mini-Gateway100 CAN1, 500K波特率。(CONFIG指令）`），而非真实指令。
  `_extract_commands` 对它们返回 `[]`，代码生成器随即**回退为直接下发节点原文**，
  于是生成 `send_command('重置mini-Gateway100, 发送TSTOP', ctx)` 这类无效调用。
- 该回退对 SCPI/串口是**必需**的（其指令本就没有 `@11_..;` 形态），所以不能简单删掉。
- **改进**：回退时额外输出醒目注释——
  `# ⚠️ 未能解析出结构化设备指令，此处直接下发节点原文；若原文是中文描述…请填写真实指令（如 @11_TSTOP;）`
  让问题一眼可见，不再静默产出垃圾代码。
- **正确操作**：在节点「执行命令」里填真实指令（`@11_TSTOP;` / `@11_CONFIG=CAN1,BAUDRATE,500K;` /
  `@11_TSTRT;`），或写进节点参数的 `command`。实测这些都能被 `_extract_commands` 正确提取。
  另：那个「保持周期发送窗口 4000 ms」节点应建成**延时节点**（duration 4000），而不是动作节点。

### 3. 修复 `Test/test_codegen.py` 三处过期断言（既有失败，非本次改动引入）

| 断言 | 实际生成 | 说明 |
|---|---|---|
| `if voltage > 10:` | `if _cond('voltage > 10', ctx):` | 条件改为以流程上下文求值（`526-527` 行），支持 `{占位符}`/节点输出 |
| `send_command('@11_HELLO;')` | `send_command(_r('@11_HELLO;', ctx))` | 指令包 `_r()` 以便运行时渲染占位符 |

生成器这两处行为都是**有意且更优**的（字面 `if voltage > 10:` 会引用未定义的 Python 变量而报
`NameError`），故更新断言而非改产品代码。修复后 **5 组测试全绿**。

### 验证

| 项目 | 结果 |
|------|------|
| `POST /executions/run` 耗时 | 43~179 ms（后端不慢） |
| `npx tsc --noEmit` | 通过 |
| `Test/test_codegen.py` | 5 组全部 OK |
| `tc_7653d5b2` 执行 | `passed 4/4`，日志 `program_001.log` + `communication_001.log` |
| 生成代码语法 | 合法（`py_compile` 通过），且带 ⚠️ 提示 |

---

## 2026-10-08: 修复「AI 生成测试用例必失败」+ PeakCAN 自回环 + 新增执行日志（v0.8.5）

> 对照 GitHub Issue #13 / #14 / #15。核心结论：**生成失败是前端 bug，不是后端**。

### 1. Issue #13「生成测试用例必失败」——真正根因在前端（不是 NaN/Infinity）

- **根因**：`AIChat.tsx` 的 `loadDevices()` 用 `extractData(res, [])` 取 `/api/devices/` 的返回，但该接口是**分页**结构
  `{data: {items, total}}` → `devices` 被赋成**对象**；随后 `devicePayload()` 调 `devices.map()` 抛
  `TypeError: devices.map is not a function`，异常发生在**调用生成 API 之前**，被 catch 成默认文案
  「生成测试用例失败」。这正是「对话可以、生成必失败」的原因。
- **修复**：`loadDevices` 改用 `extractItems(res)`（返回 `data.items` 数组）；`devicePayload` 加 `Array.isArray` 兜底。
- **验证**：后端 `/api/ai/generate-testcases` 用用户截图里的原始需求实测 **HTTP 200 / 2 个用例**（后端本身没问题）。

### 2. Issue #13 防御：后端 NaN/Infinity 序列化

- `ai_service._sanitize_json()`：递归把 `NaN/Infinity` 换成 `null`，避免 Starlette JSON 编码（`allow_nan=False`）在
  try/except 之外抛 500。

### 3. Issue #15：前端错误提示退化

- `apiHelper._errorMessage()` 现在能解析：422 的**数组 detail**（拼 `loc.msg`）、**非 JSON 错误体**（脱 HTML 后截断），
  以及本地 JS 异常——不再一律退化成默认文案。

### 4. Issue #14：PeakCAN 自回环（v0.8.4 已修，此处归档）

- `peakcan_plugin.receive()`：非 loopback 模式跳过 `is_rx=false` 的自回环帧，发送方不再「收到」自己发的报文，
  也不再被当作应答参与 PASS/FAIL。验证：跑周期发送用例，自回环帧 **+0**。

### 5. 新增执行日志（便于事后分析）

- 目录结构（`backend/logs/`）：
  - `program/program_global.log` — 全局程序执行日志（root logger，**10MB 轮转**）
  - `communication/<device_id>/comm_*.log` — 全局通信日志（已有，10MB 轮转）
  - `executions/<execution_id>/` — **每次执行一个文件夹**：`program_*.log`（程序）+ `communication_*.log`（通信），均 10MB 轮转
- 新增 `app/services/program_logger.py`；`main.lifespan` 安装全局 handler；`execution_service` 记录每步；
  `device_service.send_command` 把收发镜像到该次执行的通信日志。
- 新增浏览 API：`GET /api/logs/program/files`、`GET /api/logs/executions/{id}/files`、
  `GET /api/logs/executions/{id}/file/{name}`。
- 验证：跑一次执行 → `logs/executions/exec_xxx/` 生成 `program_001.log` + `communication_001.log`；
  `logs/program/program_global.log` 同步增长。

### 验证汇总

| 项目 | 结果 |
|------|------|
| 后端生成（用户原始需求） | HTTP 200，2 个用例 |
| 前端 `loadDevices`/`devicePayload` | `npx tsc --noEmit` 通过；逻辑改用 `extractItems` |
| PeakCAN 自回环 | 执行后自回环帧 +0 |
| 执行 | `tc_7653d5b2 passed 4/4` |
| 日志 | per-execution 文件夹 + 全局程序日志均生成，10MB 轮转 |
| `python -m compileall app` | 通过 |

---

## 2026-10-08: PeakCAN skill 补「禁止生成 open/close」+ 真实硬件端到端跑通（v0.8.3）

### skill 更新（`peakcan_skill.md`）

- 通道的打开/关闭由平台「设备管理」负责，插件只支持 `send / send_periodic / stop_periodic / receive / scan / diagnose`
  六个 action；**禁止生成 `open` / `close` 步骤**（会报「未知 action」）。已在「连接配置」「测试场景模板」
  「命令必须写进结构化字段」三处写明。

### 真实硬件端到端验证（补 v0.8.2）

| 用例 | 结果 |
|------|------|
| PeakCAN 周期发送（`send_periodic` 200ms → 3s 窗口 → `stop_periodic`） | ✅ 4/4 通过 |
| MG100 接收（`CONFIG RX 0X20` → `TSTRT` → loop 10× `MSGRX`） | ✅ 11/12 通过，**读到 `0X010203`**（= PeakCAN 发的 ID 0x20 / data 01 02 03） |

> 导入前剔除了 PeakCAN 用例里 AI 生成的 `open`/`close` 两步（插件不支持），其余步骤一次跑通。

---

## 2026-10-07: MG100 RX 过滤/监控逻辑 + 收发时序对齐写入生成 skill（v0.8.2）

> 联调已跑通（PeakCAN 发 ↔ MG100 收），本轮把两条实测结论固化进 skill/prompt，让 AI 生成即对齐。

### 1. MG100 内在逻辑写入 `mini_gateway100_skill.md`（新增 2.4.1）

- 定义 RX 消息 ID（`@11_CONFIG=CAN1,RX,RPLY1,STD,0X20;`）后，MG100 **只过滤并锁存该 ID**，且**只在执行
  `MSGRX` 时才读取返回**——之前到站的帧不会主动上报，必须「发一次 MSGRX 取一次」。
- 未定义任何 RX ID 时，MG100 会**监控总线上所有报文**（不做 ID 过滤）。

### 2. 收发时序对齐写入生成 skill（`ai_service.py` 系统提示词 + `mini_gateway100_skill.md` 生成要求）

- 新增 `SEND/RECEIVE TIMING ALIGNMENT` 规则：接收/轮询命令（如 `MSGRX`）只读「执行那一刻」总线上的报文，
  **禁止「先发一次、再读一次」的串行时序**；发送方必须周期/重复发送（PeakCAN `send_periodic`、MG100
  `PROCESS` MSGTX），接收方在同一窗口内反复轮询，让收发时间重叠。
- MG100 skill 的生成要求补一条跨设备收发联调要点（同上）。

### 验证（真实生成）

| 项目 | 结果 |
|------|------|
| `compileall app` | 通过 |
| skill 内容加载 | `RX 过滤与读取时序` / `只在执行 MSGRX 时才读取返回` / `监控总线上所有报文` 均已注入生成上下文 |
| 真实生成（DeepSeek，需求「PeakCAN 每 200ms 发 0x20，MG100 接收显示」） | PeakCAN 侧 `send_periodic(period_ms=200)` + 3s 发送窗口；MG100 侧 `CONFIG RX 0X20` + **loop 反复 MSGRX**，两者同属并行组「并行:PeakCAN-MG100-CAN周期收发」——时序对齐 |

---

## 2026-10-07: BugFix — 调试终端 python-can 语法被当 CAN 字符串报错（v0.8.1）

> 现象：调试终端输入 `bus.send_periodic(can.Message(arbitration_id=0x20, ...), 0.2)` 报
> `Invalid CAN string format: 'bus.send_periodic(...)'`，PeakCAN 一条都没发（命令根本没进发送逻辑）。

### 根因

PeakCAN 插件 `send()` 只认三种输入：JSON 字典（可带 `action`）、`"ID#DATA"` 字符串、以及 `{` 开头的 JSON 字符串。
用户（或某个没按 skill 写的步骤）在调试终端直接输入 **python-can 库调用**（`bus.send_periodic(...)` / `bus.send(...)` /
`bus.recv(...)` / `can.Message(...)`），这类字符串不是 `{` 开头、也不含 `#`，于是被 `_parse_can_string` 当 CAN 字符串
解析 → 抛 `Invalid CAN string format`，命令在进发送逻辑前就死了。

### 修复（彻底：翻译层 + 执行链识别）

- **PeakCAN 插件 `send()` 顶部新增 `_translate_python_can()`**：识别 python-can 风格调用并改写成插件自己的 JSON 命令——
  - `bus.send_periodic(can.Message(arbitration_id=0x20, data=[...]), 0.2)` → `{"action":"send_periodic", ..., "period_ms": 200.0}`
    （周期按秒参数 × 1000，**不是写死 200ms**，`0.5`→500ms、`0.1`→100ms）
  - `bus.send(can.Message(...))` / `can.Message(...)` → 单发
  - `bus.recv(timeout=2.0)` / `bus.recv()` → `{"action":"receive", ...}`
  - 支持 `bus.` / `self._bus.` 前缀、`0x` 十六进制 ID、`data=[...]` 列表、`is_extended_id/is_fd/dlc` 等关键字；
    用括号平衡扫描处理 `can.Message(...)` 嵌套，不误伤普通文本。
- **执行引擎同步识别**：`_extract_commands` 新增 `_python_can_commands()`（括号平衡提取、去重嵌套 `can.Message`），
  `_infer_protocol` 识别 python-can 调用 → `peakcan`（保证执行引擎按协议选到 PeakCAN，不再落空）。

### 验证

| 项目 | 结果 |
|------|------|
| 单元（翻译） | `bus.send_periodic`→`period_ms=200`；`bus.send`→单发；`bus.recv`→receive；`self._bus.send_periodic(...0.5)`→`500ms` |
| 提取去重 | 文本里 `bus.send_periodic(can.Message(...), 0.2)` 只提取 1 条命令（不再把内层 `can.Message` 当第二条） |
| 调试终端 WebSocket（真实 can0） | 原报错命令现在返回 `periodic_started`；`bus.send`→`sent`；`stop_periodic`→`periodic_stopped` |
| 回环自检（loopback，真实硬件） | 单发帧回环 `data=112233` 成功收到；周期发每 200ms 连续回环 3 帧 `32 0102`——帧确实出/回适配器 |
| `python -m compileall app plugins/peakcan_plugin.py` | 通过 |

> 备注：`can0` 控制器 `berr-counter tx≈100 rx=0`（ERROR-WARNING）——发出的帧没有节点应答。回环自检已证明
> 软件/驱动链路正常，此残留属**硬件层**问题（对端 MG100 未上总线 / 波特率 / 终端电阻 / 监听模式），
> 需在硬件侧排查；软件侧"命令不被识别"的 bug 已彻底修复。

---

## 2026-10-06: 修复 PeakCAN「只收不发」+ 生成设备丢失 + 运行时按图执行（v0.8.0）

> 分支 `feature/flow-enhancements`。问题根源：用例生成的 PeakCAN 分支设备栏为空、执行时 PeakCAN 一条报文都没发。

### 根因链（结论：是生成/执行链路的 bug，不是 PeakCAN 插件/skill）

1. **设备信息在"生成→流程图"被丢弃**：`testgen_service._description_to_flow` 把 `device_id` 写死 `None`，
   AI 输出的 `device_type`/`devices_required` 被忽略，前端也从不传 `available_devices` → PeakCAN 节点设备栏为空。
2. **PeakCAN 命令无法被识别**：`_extract_commands` 只认 MG100 的 `@NN_CMD;`，PeakCAN 的
   `{"action":"send",...}` / `"123#11223344"` 提取不到 → `commands=[]` → 步骤被当"无设备指令"跳过。
3. **设备解析静默错发**：`_resolve_device` 无 device_id 时回退 `devices[0]`（可能发给 MG100）→ PeakCAN 一条不发，
   而 MG100 在总线上发帧，PeakCAN 作为监听端"收到了消息"（日志全是 RECV、无 SEND）。
4. **运行时不执行 loop**：`loop` 节点直接 `passed / "Loop completed"`，"每 200ms"周期语义根本没落地（还假通过）。

### P0（链路正确性）

- **生成回填设备**：`testgen_service` 新增 `_match_device` / `_device_hints`，把 `device_type` / 设备名 /
  `devices_required` 映射到真实设备，写入节点 `config.device_id` + `device_protocol`；`import` 路径无设备列表时
  回退查询数据库里的设备；条件/循环的 body、merge 占位节点同样带设备。前端 AIChat 生成/导入时传递 `available_devices`。
- **命令识别**：`_extract_commands` 新增 `_JSON_CMD_RE`（校验 `action`/`arbitration_id` 等键）+ `"ID#DATA"` 字符串；
  `_infer_protocol` 支持 JSON/`ID#DATA` → `peakcan`。
- **设备解析**：`_resolve_device` 按「device_id → 推断协议 → 任意设备」顺序；推断出协议但无匹配设备时返回 None，
  由 `_missing_device_hint` 给出明确失败原因（"未找到已连接的 peakcan 设备，命令未下发"），不再静默错发。

### P1（周期发送参数化 + skill 同步）

- **PeakCAN 插件**：新增 `send_periodic` / `stop_periodic` action；`period_ms` 是**参数**（按用例需求填，非写死 200ms），
  支持 `count`（发满自动停）与 `key`（精确停止）；抽出 `_build_message` 复用，断开时自动停止所有周期发送。
- **skill**：`peakcan_skill.md` 增周期发送章节 +「命令必须写进 `parameters.command`，禁止写 python-can 伪代码」；
  `mini_gateway100_skill.md` 周期场景改为「默认优先 PROCESS、但非必须」，并注明 PROCESS 槽位有限（最多 32 个进程）。
- **prompt**：`ai_service` 系统提示词新增 COMMAND RULES（命令结构化、禁止库调用伪代码、周期用设备周期能力且
  `period_ms` 按需求填）。

### P2（运行时按 edges 执行，与 codegen 对齐）

`_execute_flow` 从"扁平顺序遍历"改为**沿 edges 走图**：`condition` 真正走 true/false 分支，
`loop` 真正按次数（for）或条件（while）迭代循环体；节点重复访问复用同一步骤行（带"第 N 轮"标记），
`step_index` 仍是节点在流程中的位置（UI 步骤列表不变）；带 `MAX_NODE_EXECUTIONS` / `MAX_LOOP_ITERATIONS` 防死循环上限。
`start_execution` 现在同时读取并传入 `flow.edges`。

### 验证（真实硬件：Mini Gateway 100 + PeakCAN USB）

| 项目 | 结果 |
|------|------|
| P0/P2 纯逻辑（命令识别/协议推断/设备匹配/循环次数/分支选择） | 20 项断言全过 |
| 线性 MG100 用例（回归） | `passed`（7 通过 / 0 失败 / 8 步） |
| 循环节点（for 3 轮，body 发 `@11_HELLO;`） | `passed`，loop 显示"循环共执行 3 轮"，body 显示"第 3 轮 @11_HELLO; -> 2,11,12" |
| 条件节点（`1>0` / `1<0`） | 只执行对应分支，另一分支跳过 |
| PeakCAN 单发 | `{"status":"sent","arbitration_id":32,...}`（命令正确路由到 PeakCAN） |
| PeakCAN 周期发（`period_ms=500`，非 200） | 返回 `period_ms: 500.0`，`stop_periodic` 生效 |
| `python -m compileall app` / `npx tsc --noEmit` | 均通过 |

> 备注：测试时曾出现一次 MG100 "no data" 报错，根因是**两个后端进程同时抢占 `/dev/ttyACM0`**（复现实例未关），
> 关闭多余实例后恢复正常——非代码问题。

---

## 2026-10-06: BugFix — 启动执行后不实际运行（v0.7.4）

> 现象：点「启动」后执行一直是 running、步骤与终端（实时通信监控）**一条消息都没有**，
> `test_step_results` 为 0 行。v0.7.3 引入的回归。

### 根因：后台任务与请求共用一个 AsyncSession

v0.7.3 为了在标题显示用例名，在 `POST /api/executions/run` 里**在 `asyncio.create_task()` 之后**
又 `await db.execute(select(TestCase...))` 查用例名。而后台任务 `_run_execution` 拿到的 `db`
正是同一个**请求作用域**会话（`Depends(get_db)`），它内部用 `async with db as session:` —— 退出时
会 `close()`。两者并发 → SQLAlchemy 抛出：

```
IllegalStateChangeError: Method 'close()' can't be called here;
method '_connection_for_bind()' is already in progress ... (isce)
```

异常发生在**第一个步骤落库之前**，被 `_run_execution` 的兜底 `except` 吞掉（只广播了一条
`execution_error`，而 UI 没订阅该事件）→ 表现为「启动成功但一直空转」，执行记录永远卡在
`running`，「启动」按钮也因此一直禁用。
数据库佐证：10:30 之后的 5 次执行 `step_results` 均为 0 行，而改动前 09:39 的那次有 12 行。

### 修复

- **`execution_service.start_execution`**：后台任务改为使用**自己的会话** `async_session()`，
  不再与请求会话共享 —— 请求处理器随后做什么都不会再与任务打架
- **`_run_execution`**：拆成 `_run_execution`（包装，负责 `finally: await db.close()`）
  + `_execute_flow`（原逻辑），会话生命周期由任务自己负责
- **`executions.py`**：`_testcase_names()` 移到 `start_execution()` **之前**（用 `data.test_case_id`
  查），请求处理器在 `create_task` 之后不再触碰 `db`
- **`main.py` 启动**：新增 `execution_engine.reset_stale_executions()` —— 把上次进程留下的
  `running` 执行标记为 `error`（"服务重启，执行中断"），并把卡在 `running` 的用例改回 `draft`；
  否则重启后「启动」按钮会永久禁用

### 验证（真实硬件 Mini Gateway 100 / `dev_7d2cc656`，`/dev/ttyACM0` @115200）

| 项目 | 结果 |
|------|------|
| 修复前复现 | `exec_8f7a7f08` → 0 条 `step_results`，日志报 `IllegalStateChangeError` |
| 修复后 API 执行 | `passed`，9 步 8 通过 1 跳过，每步都有真实应答（如 `@11_MSGRX=CAN1,RPLY1,8; -> CAN1,RPLY1,0X`） |
| WebSocket `/ws/executions/{id}` | 20 条事件（`step_started` / `step_completed` / `execution_completed`） |
| WebSocket `/ws/devices/{id}`（终端） | 21 条事件（`command_sent` / `command_response`）—— 终端不再空白 |
| 停止 | `POST /{id}/stop` → `stopped`，步骤已落库 |
| 停止后再次启动 | 再次 `passed`（8 通过 / 0 失败 / 9 步） |
| 启动清理 | 3 条卡住的 `running` 执行被标记为 `error` |
| `npx tsc --noEmit` / `python -m compileall app` | 均通过 |

---

## 2026-10-06: 执行界面启动/停止 + 流程图全屏与选中高亮 + 用例重命名/一键清空（v0.7.3）

> 分支 `feature/flow-enhancements`

### 1. 测试执行界面（Executions.tsx）

- **标题显示当前执行的用例名称**：后端 `executions.py` 新增 `_testcase_names()`（一次 `select` 批量查
  `TestCase.id/name`），`/run`、`/`、`/{id}` 三个接口统一回传 `testcase_name`；前端类型
  `TestExecution` 补齐 `testcase_id / testcase_name / started_at / completed_at / total_steps /
  passed_steps / failed_steps`。列表没有名字时前端按 `testcase_id` 逐个拉取补全（带缓存）
- **启动 / 停止按钮**：
  - 「启动」打开 Modal，从 `testCaseAPI.list()` 选一个用例 → `executionAPI.run(caseId)`
    → 成功后自动选中该执行开始跟踪
  - 「停止」优先停当前跟踪的执行，否则停列表里第一个 `running` 的执行；没有运行中的执行给提示
  - 原「刷新」按钮保留，三个按钮同处工具栏

### 2. 流程图编辑器（TestFlowEditor.tsx）

- **全屏编辑**：工具栏新增「全屏 / 退出全屏」按钮，画布容器切到 `position: fixed; inset: 0`
  铺满视口（脱离页面 header/侧边栏），Esc 退出
- **选中高亮**：`useMemo` 派生 `displayNodes / displayEdges` 传给 ReactFlow ——
  选中节点加 3px 蓝色外发光描边并提升 `zIndex`；选中连线改蓝色加粗（`strokeWidth: 3`）+ `animated`
  流动效果，标签同步高亮；未选中连线统一 `strokeWidth: 2`

### 3. 测试用例界面（TestCases.tsx）

- **重命名**：列表每个用例新增「重命名」按钮 → Modal 输入新名称 → `testCaseAPI.update(id, {name})`，
  空名称拦截
- **一键清空**：工具栏「清空」按钮 + `Popconfirm` 二次确认（显示将删除的数量），
  循环调用删除接口，统计失败数量并提示（部分失败会提示刷新重试）

### 验证

| 项目 | 结果 |
|------|------|
| `npx tsc --noEmit` | 通过 |
| `python -m compileall app` | 通过 |
| 后端接口 | `/run`、`GET /`、`GET /{id}` 均返回 `testcase_name` |

---

## 2026-10-05: 延时节点 + 节点复制入口 + 并行流程生成 + 执行界面多列（v0.7.2）

### 1. 延时节点（单位：毫秒）

- 画布：新增「延时」类型节点（橙色、⏱ 图标），卡片直接显示 `延时 N ms`；
  节点编辑弹窗用 `InputNumber`（addonAfter `ms`）配置时长
- **代码生成器**（`codegen_service.py`）：新增 `delay` 分支 ——
  `_delay_ms = _cast(_r(..., ctx), 'float')` → `time.sleep(max(0, _ms)/1000)` → 计入 `results['passed']`
- **运行时执行引擎**（`execution_service.py`）：新增 `delay` 分支，`{占位符}` 用流程上下文渲染后
  `asyncio.sleep(ms/1000)`，`actual` 记录实际延时毫秒数
- 用例生成（`testgen_service._description_to_flow`）：`flow_type=delay` → 延时节点（`duration_ms`）

### 2. 节点复制（可视化入口）

原有 Ctrl+C / Ctrl+V / Ctrl+D 只有快捷键、界面上不可见 —— 工具栏补「复制 / 粘贴 / 创建副本」三个按钮
（逻辑复用既有 `handleCopy / handlePaste / handleDuplicate`，带 Tooltip 说明快捷键）。

### 3. 「测试用例生成」Skill：多设备默认拆成并行独立流程

`ai_service.generate_test_cases` 的系统提示词更新：

- 新增 `delay` 节点类型（要求设备稳定时间用延时节点表达，不要只写在描述里）
- 新增 **MULTI-DEVICE RULE**：涉及 2 台及以上设备时，**不同设备的操作与指令必须拆成互相独立的
  test case**（每台设备一条并行流程），`devices_required` 只填一台，用 `并行:<组名>` tag 归组，
  各流程自带 start→steps→end，需要同步时用延时节点而非跨设备依赖

### 4. 测试执行界面

- 实时通信监控由 1 个窗口改为 **A / B 两个独立窗口**：抽出 `useDeviceMonitor(devices, slot)` hook
  （设备选择 + WebSocket + 暂停/清空各自独立），两个窗口默认选中不同设备（已连接的优先）
- 执行步骤状态改为**按执行设备分列**：列数取决于实际用到的设备数量（不限 2 列），
  每列带通过/失败/步数统计；抽出 `StepList` 组件复用渲染
- 流程节点编辑弹窗新增「执行设备」选择（`config.device_id`），这样“按设备分列”才有数据来源；
  留空时仍由执行引擎 `_resolve_device` 自动挑选已连接设备

### 验证

| 项目 | 结果 |
|------|------|
| `npx tsc --noEmit` / `npm run build` | 通过 |
| 延时节点生成代码后执行（300+200 ms） | 实测 502 ms，`passed=2` |
| API 真实执行（初始化 `wait_ms=300` → 延时 `{wait_ms}` → 延时 200） | 3 步 passed，1.1 s，占位符解析正确 |
| `_description_to_flow` 延时分支 + 提示词关键词 | 断言通过 |
| `python -m compileall app` | 通过 |

---

## 2026-10-05: PeakCAN 插件真实硬件联调（收发链路跑通）

> 硬件：PCAN-USB FD（USB `0c72:0012`），SocketCAN `can0` @ 500 kbps

### 环境验证

- 插件 `connect()` 走 `socketcan/can0` 连接成功；标准帧 / 字符串简写 /
  扩展帧发送均返回 `status=sent`，`receive()`、`disconnect()` 正常
- REST 链路端到端通过：`POST /api/devices/connect` → `/{id}/command` →
  全局接收监听抓到帧并落库 `communication_logs`（同时 WebSocket 广播）
- 物理层结论：`bus_state.rx=0 / tx=128` → **总线上没有任何节点应答**，
  需在硬件侧确认：对端上电、波特率一致、两端各一个 120Ω 终端电阻、CAN_H/CAN_L 未接反

### 代码修复

- `get_status()` / `diagnose()` 新增 `bus_state`（解析 `ip -details link show`）
  与 `bus_hint`：直接给出 ERROR-PASSIVE / BUS-OFF 的排查建议与复位命令
- 错误帧处理：默认 `skip_error_frames=true`，错误帧不再伪装成正常响应；
  显式开启时返回带 `error_desc`（中文解码：无 ACK / 发送 ERROR-PASSIVE / BUS-OFF …）
- 新增 `loopback` 自检开关：总线上没有对端时，用内核回环自发自收验证整条链路
- `_usb_hint()`：pyusb 枚举 USB，区分「没插 PEAK 设备」与「插了但内核模块未加载」
- 文档同步：`docs/PEAKCAN_PLUGIN.md`（配置项、返回字段、总线状态表）

---

## 2026-07-04: 项目启动 — 需求定义与架构设计

### 产品需求文档 (PRD v1.0)

- 完成《AITestLab — AI 驱动硬件测试平台》产品需求文档编写
- 定义了 **9 大功能模块**：
  - F1: 设备连接与仪器控制（电源、示波器、万用表、电子负载、信号发生器）
  - F2: 多接口通信协议（SCPI、CAN/CAN FD、串口、以太网）
  - F3: 插件扩展系统（进程隔离安全沙箱）
  - F4: AI 大模型集成（OpenAI/Ollama/Anthropic，支持混元/通义千问）
  - F5: 测试用例生成（自然语言 → AI → 结构化用例 + 流程图）
  - F6: 测试执行引擎（顺序/并行/条件/循环，变量系统，钩子系统）
  - F7: 日志与结果存储（SQLite + CSV 双写）
  - F8: 自然语言查询（NL2SQL）
  - F9: 测试报告（自定义模板，PDF/HTML/Markdown 输出）
- 拆解 **58 个子任务**，规划 **12 周里程碑**（M0-M5）
- 总预估工时：约 120 人天

### 系统架构设计

- 完成 `docs/ARCHITECTURE.md`：五层分层架构（前端展示层 → API 网关层 → 业务逻辑层 → 通信协议层 → 数据持久化层）
- 完成 `docs/API_SPEC.md`：40+ REST 端点、WebSocket 协议、13 个错误码
- 完成 `docs/DB_DESIGN.md`：11 张核心数据表设计、索引策略、迁移方案
- 完成 `docs/TECH_DECISIONS.md`：9 项技术选型分析、5 条 ADR 决策记录
- 完成 `docs/USER_MANUAL.md`：详细操作使用手册

### 技术栈确定

| 层级 | 技术选型 |
|------|----------|
| 前端 | React 18 + TypeScript + Ant Design 5 + ReactFlow 11 + Zustand + Vite 5 |
| 后端 | Python + FastAPI + SQLAlchemy 2.0 (async) + SQLite (WAL 模式) |
| 通信 | PyVISA + python-can + pyserial |
| AI | OpenAI SDK + Ollama（本地）+ Anthropic |

---

## 2026-07-05 ~ 2026-07-07: 基础框架搭建 (M0)

### 后端基础框架

- FastAPI 应用入口搭建（`backend/app/main.py`）
- 核心配置模块（`backend/app/core/config.py`）：Pydantic Settings 配置管理
- 数据库连接与会话管理（`backend/app/core/database.py`）：SQLite + aiosqlite + WAL 模式
- 自定义异常处理（`backend/app/core/exceptions.py`）
- 11 张 ORM 数据模型定义（`backend/app/models/models.py`）
- Pydantic 请求/响应 Schema（`backend/app/schemas/schemas.py`、`common.py`）
- 依赖注入模块（`backend/app/api/deps.py`）

### 前端基础框架

- Vite 5 + React 18 + TypeScript 项目搭建
- Ant Design 5 UI 框架集成
- 路由配置（React Router 6）：Dashboard、Devices、TestCases、Executions、Logs、Reports、AIChat、Plugins
- 主布局组件（AppLayout）：侧栏导航 + 头部 + 内容区
- WebSocket Provider 连接管理
- Zustand 状态管理初始化
- API 服务层封装（axios）

### 设备管理与通信协议层

- 通信协议抽象接口 `CommunicationInterface` 设计与实现
- SCPI 协议适配器（基于 PyVISA + PyVISA-py）
- CAN/CAN FD 协议适配器（基于 python-can）
- 串口 RS232/RS485 协议适配器（基于 pyserial）
- 以太网 TCP/UDP Socket 协议适配器
- 设备管理器：发现/连接/状态/重连
- 设备管理 CRUD API（`/api/devices`）
- 设备管理前端页面

### AI 服务集成

- AI 服务抽象层：Provider 模式，统一 OpenAI/Ollama/Anthropic 接口
- Ollama 本地模型集成
- OpenAI 兼容云端 API 集成
- AI 模型配置管理（切换/Fallback/统计）
- AI 对话界面（聊天窗口 + 上下文管理）
- AI 配置管理 UI

### 测试用例系统

- 测试用例数据模型与 CRUD API（`/api/testcases`）
- AI 测试需求解析 Prompt 工程
- 测试用例生成服务（NL → TestCase JSON）
- 测试用例管理前端页面
- ReactFlow 流程图渲染组件
- 流程图编辑交互（拖拽/连线/编辑节点）

### 测试执行引擎

- 测试执行引擎核心：调度/状态机/超时控制
- 变量系统与作用域
- 并行执行与条件执行
- 钩子系统（setup/teardown/on_error）
- 测试执行 CRUD API（`/api/executions`）
- WebSocket 实时状态推送
- 测试执行仪表盘前端页面
- 实时执行监控页面

### 通信日志系统

- 通信日志写入服务（SQLite + CSV 双写）
- 日志查询与过滤 API（`/api/logs`）
- 日志查看器前端页面（表格/搜索/导出）
- 通信日志实时显示组件

### 测试报告系统

- 报告模板数据模型与 CRUD API（`/api/reports`）
- 报告生成引擎（Jinja2 + python-docx）
- 报告模板编辑器前端页面
- 报告生成与下载前端页面

### 插件系统

- 插件 SDK 接口规范定义
- 插件管理器：加载/生命周期/进程隔离
- 插件配置持久化
- 插件管理 API（`/api/plugins`）
- 插件管理前端页面
- Modbus RTU 示例插件（`example_plugin.py`）

---

## 2026-07-08: 调试终端功能 — 设计与规划

### 需求背景

用户需要一个多窗口通信调试终端，能够直接与已连接设备进行原始命令交互，用于调试和诊断。

### 设计文档

- 完成 `SPEC_DEBUG_TERMINAL.md`：完整的调试终端设计规范
  - 后端 WebSocket 端点 `/ws/terminal/{device_id}` 协议定义
  - 前端组件树设计：TerminalPage → DeviceSidebar + TerminalTabs + TerminalWindow
  - 消息格式契约：`terminal.command`、`terminal.response`、`terminal.unsolicited`、`terminal.error`、`terminal.ping/pong`
  - 后台 unsolicited 数据轮询机制
  - 前端状态管理方案（Zustand terminalStore）
  - 测试策略（后端 10 项 + 前端 7 项 + 集成 3 项）
- 完成 `TASKS_DEBUG_TERMINAL.md`：任务分配与执行顺序
  - Arch：4 项设计审核任务
  - BaJie（后端）：5 项后端开发任务
  - WuKong（前端）：10 项前端开发任务
  - WuJin（测试）：5 项测试任务

---

## 2026-07-09 ~ 2026-07-10: 调试终端功能 — 实现与修复

### 后端实现

- **TASK-BE-001**: 在 `DeviceService` 中新增 `send_command_raw()` 方法，不依赖 DB session
- **TASK-BE-002**: 创建终端 WebSocket 端点 `backend/app/api/terminal_ws.py`
  - WebSocket 路由: `/ws/terminal/{device_id}`
  - 连接验证、命令执行、ping/pong 心跳
  - 后台 unsolicited 数据轮询任务管理
- **TASK-BE-003**: 实现后台轮询任务 `_poll_unsolicited_data()`
- **TASK-BE-004**: 路由注册到 `main.py`

### 前端实现

- **TASK-FE-001**: 创建终端状态管理 Store（`terminalStore.ts`）
- **TASK-FE-002**: 创建 WebSocket Hook（`useTerminalWebSocket.ts`）
- **TASK-FE-003**: 创建 DeviceSidebar 组件
- **TASK-FE-004**: 创建 MessageBubble 组件
- **TASK-FE-005**: 创建 MessageList 组件（自动滚动 + 手动暂停）
- **TASK-FE-006**: 创建 CommandInput 组件（命令历史 Up/Down 导航）
- **TASK-FE-007**: 创建 TerminalWindow 组件
- **TASK-FE-008**: 创建 TerminalPage 主页面
- **TASK-FE-009**: 添加路由 `/terminal` 和导航菜单项
- **TASK-FE-010**: 补充 TypeScript 类型定义

### Bug 修复

- **Python 3.8 兼容性问题**：`asyncio.to_thread` 在 Python 3.8.10 中不可用（3.9+ API）
  - 创建 `_run_in_thread()` 兼容函数，使用 `loop.run_in_executor()` + `ThreadPoolExecutor`
  - 替换 `backend/app/communication/__init__.py` 中所有 10 处 `asyncio.to_thread()` 调用
- **串口发送阻塞问题**：`SerialInterface.send()` 使用 `read_until('\n')` 在设备不发送换行符时永久阻塞
  - 修复：发送前 `reset_input_buffer()`，先尝试 `read_until`，超时后 fallback 到 `read(1024)`

---

## 2026-07-11: 通信日志与前端时间戳增强

### 通信文件日志系统

- 创建 `backend/app/services/com_logger.py`：文件旋转日志记录器
  - 日志路径：`backend/logs/communication/<device_id>/comm_<YYYYMMDD>_<seq>.log`
  - 格式：`[ISO_timestamp] SEND/RECV/SYSTEM/ERROR: data`
  - 旋转策略：单文件超过 10MB 自动创建新序号文件（`_001` → `_002`）
  - 线程安全：使用 `threading.Lock`
- 集成日志记录到 WebSocket 命令处理流程
- 集成日志记录到设备服务 `send_command()`
- 添加系统事件日志（WebSocket 连接/断开等）

### 前端时间戳增强

- `DebugTerminal.tsx` 消息时间戳增加毫秒级显示（`HH:MM:SS.mmm` 格式）
- WebSocket 消息处理使用服务器端 ISO 8601 时间戳

### 设备连接诊断

- 发现并修复设备 `dev_90555925` 串口配置错误（`/dev/tty` → `/dev/ttyACM0`）
- 诊断串口权限问题（需要用户加入 `dialout` 组）
- 创建 Mock 设备进行端到端测试验证

---

## 2026-07-14: 项目发布准备

### Git 初始化与 GitHub 上传

- 创建 `.gitignore` 文件（排除 venv、node_modules、日志、数据库、报告文件等）
- Git 仓库初始化
- 创建 `HISTORY.md`（本文件）：完整项目工作记录
- 更新 `README.md`
- 代码推送到 GitHub: https://github.com/JoeDlinG/TestCopilot

---

## 2026-07-20: 自定义协议插件（Mini Gateway 100）与 AI 模型配置前端

### Mini Gateway 100 协议插件

- 新增 `backend/plugins/mini_gateway100_plugin.py`，实现手册定义的 `@<ID>_<CMD>=<PARAMS>;` 命令协议，覆盖 22 条命令（HELLO / SYSID / PSUV / PSUC / PSDV / PSDC / ETH / RTC / STORAGE / SETDIG / CLRDIG / GETDIG / CALBRT / GETVOLT / SETVOLT / OPEN / CLOSE / CONFIG / TSTRT / TSTOP / MSGTX / MSGRX）
- 响应解析支持 `[时间戳,size]#<ID>_<CMD>=<RESULT>;` 格式
- 按用户确认实现：
  - **PSU RS-232 电源开关命令**：暂跳过（无应用场景）
  - **USB-C 主机口波特率**：默认 `115200`，可选 9600–921600
  - **板卡 ID**：可配置，默认 `11`
- 提供 `get_config_schema()`（连接配置 UI schema）、`get_device_template()`（设备模板）、`get_commands()`（命令帮助）供前端使用

### 插件系统增强

- 补齐缺失的 `BaseProtocolPlugin` 基类（`backend/app/services/plugin_service.py`），原被 `example_plugin.py` 引用但未定义；新增 `get_plugin_class_by_protocol()` 辅助方法
- `device_service.connect()` 路由：当设备 `protocol` 为非标准协议时，自动加载并启用对应插件实例作为通信后端（`send_command` 直接复用）
- 新增后端端点 `POST /api/plugins/{id}/add-device`：按插件 `get_device_template()` 一键创建设备

### 前端插件管理增强

- `Plugins.tsx` 新增「已发现的插件」卡片：自动扫描 `plugins/` 目录，支持一键安装
- 插件列表新增「添加设备」按钮（调用 add-device 端点），启用后方可使用
- `types/index.ts`：`INTERFACE_TYPES` 增加 `mini_gateway100`，`DEVICE_TYPES` 增加 `gateway`

### AI 模型配置前端

- 后端原本已有 `AIModelConfig` 模型与 `ProviderFactory`（OpenAI/Anthropic/Ollama/混元/通义/文心等），但缺前端管理页，导致 AI 助手无法配置使用
- 新增 `frontend/src/pages/ModelConfig.tsx`：模型列表（供应商/模型名/Base URL/状态/默认标记）、添加/编辑（名称、供应商、模型名、API Key、Base URL、是否默认、高级参数）、测试连接、设为默认、删除
- `App.tsx` + `AppLayout.tsx`：新增「模型配置」路由与侧边导航
- `services/api.ts`：新增 `updateModel` / `deleteModel` / `testModel` 方法
- `types/index.ts`：对齐 `AIModel` 类型，新增 `PROVIDERS` 供应商元数据
- `AIChat.tsx`：无模型时按钮直达「模型配置」页

### 验证

- 后端 `py_compile` 通过；插件加载、命令构建、响应解析、基类导入验证通过
- 前端 `tsc --noEmit` 类型检查通过

---

## 2026-07-20 (下午): AI 供应商扩展、模型对话窗口、AI 助手无响应修复

### 新增 AI 供应商：DeepSeek、MiniMax
- 后端 `app/ai/__init__.py` 的 `ProviderFactory.PROVIDER_MAP` 新增 `deepseek`、`minimax`（均基于 OpenAI 兼容协议 `OpenAIProvider`）
- `app/models/models.py` 的 `ModelProvider` 枚举补充 `DEEPSEEK`、`MINIMAX`
- 前端 `types/index.ts` 的 `PROVIDERS` 补充 DeepSeek（`https://api.deepseek.com/v1`，模型 `deepseek-chat`/`deepseek-reasoner`）与 MiniMax（`https://api.minimax.chat/v1`，模型 `abab6.5-chat`/`MiniMax-Text-01`）

### 模型配置页新增「对话测试」窗口
- `ModelConfig.tsx` 每个模型行新增「对话测试」按钮，打开 Drawer 聊天窗口，直接调用 `aiAPI.chat` 与该模型对话验证
- 对话失败时在窗口内联显示后端返回的真实错误原因

### 修复 AI 助手发送对话无响应
根因分析（通过 mock provider 复现与单测定位）：
- **根因 1**：`AIModelConfigCreate` schema 缺失 `is_default` 字段，前端创建时勾选「设为默认」被后端忽略
- **根因 2**：`ai_service.test_model` 测试成功后未将 `status` 重置为 `active`；一旦某次测试失败 `status` 置为 `error`，AI 助手 `loadModels` 仅自动选中 `is_default` 或 `status==='active'` 的模型 → 该模型不再被选中 → 发送按钮禁用 → 表现为「发送无响应」
修复：
- `AIModelConfigCreate` 增加 `is_default`；`configure_model` 创建时若 `is_default` 为真则互斥取消其他模型默认
- `test_model` 成功时将 `status` 置为 `active`（失败置 `error`）
- AI 助手自动选择策略放宽：优先 `is_default` → 其次 `status==='active'` → 否则首个模型，确保发送按钮可用
- 对话失败时除错误提示外，在对话流中内联显示错误并给出真实原因，保证用户始终有可见反馈

### 验证
- 后端单测（mock provider）覆盖：创建默认/互斥、测试成功状态、对话成功、测试失败路径，均符合预期
- 前端 `tsc --noEmit` 通过

### 项目看板
- 新增 `KANBAN.md`：同步项目进展、计划与看板（待办/进行中/已完成），与 `HISTORY.md`、`README.md` 配套

---

## 2026-07-25: 修复 AI 模型「连接失败」（JoeAI / DeepSeek）

### 问题现象
用户新增模型 `JoeAI`（供应商选 `custom`，模型名 `Deepseek`，填写了有效 API Key），但「测试连接」始终失败，无明确原因。

### 根因定位（通过真实 API 探测 + 代码走查）
1. **后端默认 Base URL 缺失（主因）**：`OpenAIProvider.__init__` 在 `base_url` 为空时硬编码回退到 `https://api.openai.com/v1`。而 `custom` 供应商的 JoeAI 存储 `base_url=None`，导致请求被发往 **OpenAI** 而非 DeepSeek —— 本环境访问 OpenAI 超时，表现为「连接失败」。供应商专属默认地址（如 DeepSeek `https://api.deepseek.com/v1`）此前仅存在于前端 `PROVIDERS`，后端并未使用。
2. **模型名已废弃**：即便指向 DeepSeek，模型名 `Deepseek`/`deepseek-chat` 已被新版 API 弃用，需使用 `deepseek-v4-pro` / `deepseek-v4-flash`。
3. **测试错误被吞掉**：`AIProvider.test_connection` 捕获所有异常仅返回 `False`，真实原因（401 无效 Key / 400 模型名错误 / 主机不可达）从不返回，用户只见「失败」。
4. **`custom` 供应商无 Base URL 校验**：允许保存 `custom` + 空 URL，造成静默回退。
5. **无会话首条消息崩溃**：`chat_history.session_id` 为 `NOT NULL`，而前端首条消息未带 `session_id`，导致第一次对话即 `IntegrityError`。
6. **更新接口无法修正供应商/模型名**：`AIModelConfigUpdate` 缺少 `provider`/`model_name` 字段，错的配置无法通过 API/UI 改回。

### 修复
- 后端 `ProviderFactory` 新增 `DEFAULT_BASE_URLS`，按供应商解析默认地址；`custom` 为 `None`（必须由用户填写）。JoeAI 现正确指向 `https://api.deepseek.com/v1`。
- `AIModelConfigUpdate` 增加 `provider`、`model_name` 字段。
- `test_model` 返回真实错误：`{"status": "ok"/"failed", "error": <真实原因>}`；`OpenAI/AnthropicProvider` 在 HTTP 错误时把响应体一并抛出。
- 后端 `configure_model`/`update_model` 校验：`custom` 供应商若缺 `base_url` 直接报错。
- `ai_service.chat` 在 `session_id` 为空时自动生成，既满足 `NOT NULL` 又能让前端拿到会话 ID 续聊。
- 前端：`handleTest` 展示后端返回的真实错误；`custom` 供应商保存前强制校验 `base_url`；`PROVIDERS.deepseek` 提示更新为 `deepseek-v4-pro / deepseek-v4-flash`。

### 验证（使用用户真实 API Key 端到端）
- `POST /api/ai/models/model_b9be7020/test` → `{"status":"ok","error":null}`，JoeAI 连接成功。
- `POST /api/ai/chat`（JoeAI）→ DeepSeek 正常回复（如「你好！有什么我可以帮你的吗？😊」）。
- 诊断回归：另一 `deepseek` 模型（Key 无效）测试 → 清晰返回 `HTTP 401: ... Your api key: x is invalid`，证明错误可定位。
- 前端 `tsc --noEmit` 通过。

---

## 2026-07-25: 修复插件「Plugin class not found」+ 插件手册/Skill + AI 助手 Skill 导入

### 问题现象
插件管理中安装 Mini Gateway 100 后，点击「添加设备」报错 `Plugin class not found`。

### 根因定位（影响所有插件的系统性 bug）
1. **返回值语义错误（主因）**：`PluginService._load_plugin_module()` 名为加载"模块"，实际返回的是**类**；而两个调用方（`api/plugins.py` 的 `add-device`、`get_plugin_class_by_protocol`）把返回值当模块再 `getattr(module, class_name)` → 永远得到 `None` → 所有插件的「添加设备」和自定义协议设备连接必然报 "class not found"。
2. **相对路径脆弱**：DB 存储 `file_path='./plugins/xxx.py'`，进程工作目录一变即 `FileNotFoundError`。
3. **模块导入不当**：`device_service.py` 中 `from app.services import plugin_service` 导入的是**模块**而非服务实例，调用 `.get_plugin_class_by_protocol()` 直接 `AttributeError`。
4. **插件设备连接丢配置**：`_get_connect_config` 仅对 `usb` 协议合并设备存储配置，插件设备的 `port/baudrate/board_id` 被丢弃 → 连接报 "Missing 'port'"。
5. **发现扫描属性名错误**：`list_discovered_plugins` 读取 `plugin_version`，而插件定义的是 `version`；且 `hasattr(attr,"protocol_name")` 会把基类 `BaseProtocolPlugin` 也列出来。

### 修复（通用性，不针对单个插件）
- 新增 `load_plugin_class()`：4 级类解析回退（精确类名 → 大小写不敏感 → 模块内唯一插件子类 → 按 protocol 匹配），失败时报错附可用类列表。
- 新增 `_resolve_plugin_file()`：4 级路径解析（原路径 → backend 根相对 → PLUGIN_DIR/文件名 → PLUGIN_DIR/module_name.py）。
- `_exec_module()` 保证 backend 根在 `sys.path`，插件可在任意 CWD 下导入 `app.*`。
- `install/enable/get_plugin_class_by_protocol/add-device` 全部改走 `load_plugin_class()`。
- `device_service`: 修正插件服务导入；`_get_connect_config` 对所有协议合并设备存储配置。
- `list_discovered_plugins` 只列 `BaseProtocolPlugin` 子类、正确读取 `version`。

### 插件手册与 Skill 体系（新增）
- 目录约定：`backend/plugins/manuals/<protocol>.md`（使用手册）、`backend/plugins/skills/<protocol>_skill.md`（AI 测试用例生成 Skill，含 frontmatter：name/protocol/keywords）。
- 已生成：Mini Gateway 100（全命令参考、CAN 流程、边界/错误场景模板）、Modbus RTU。
- 新 API：`GET /api/plugins/skills`（列表）、`GET /api/plugins/skills/{protocol}`（skill+手册全文）。

### AI 助手集成插件 Skill（新增）
- `AIChatRequest`/`TestCaseGenerateRequest` 新增 `skill_protocols` 字段。
- `ai_service`：`_build_skill_context()` 将 skill+手册注入 system prompt；支持**显式导入** + **关键词自动检测**（对话中提到 "Mini Gateway 100"/"mg100"/"modbus" 等即自动附加对应知识）。
- 前端 AIChat 页新增「导入插件 Skill」多选器，对话与生成用例均携带所选 skill。

### 验证（真实硬件端到端）
- 单元测试 10 项全过：类解析 4 级回退、路径回退、FileNotFoundError、发现扫描、skill 列表/内容/关键词匹配。
- API 实测：`add-device` 成功创建设备（原报错点）→ `connect` 成功打开 /dev/ttyACM0 → `@11_HELLO;` 真实硬件应答 `2,11,12`（30ms）→ `disconnect` 正常。
- AI 实测（DeepSeek）：显式导入 skill 后正确识别设备；**未导入**仅在对话中提及 "Mini Gateway 100"，AI 自动读取手册并准确回答 `@11_GETVOLT=3;`；生成用例严格遵循协议（先 HELLO/SYSID 握手、R1/R96 边界）。
- 前端 `tsc --noEmit` 通过。

---

## 技术架构总览

```
┌─────────────────────────────────────────────────────────────┐
│                   Frontend (React 18 + TypeScript)            │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌───────────────┐  │
│  │ 仪表盘   │ │ 设备管理  │ │ 测试用例  │ │ 执行监控      │  │
│  │ 通信日志 │ │ 测试报告  │ │ AI 对话  │ │ 调试终端      │  │
│  └──────────┘ └──────────┘ └──────────┘ └───────────────┘  │
│                                                               │
│              WebSocket / REST API (FastAPI)                    │
├─────────────────────────────────────────────────────────────┤
│                   Backend (Python + FastAPI)                   │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌───────────────┐  │
│  │ 设备管理  │ │ AI 服务   │ │ 执行引擎  │ │ 数据/报告     │  │
│  │ 通信协议  │ │ 插件系统  │ │ 日志系统  │ │ WebSocket    │  │
│  └──────────┘ └──────────┘ └──────────┘ └───────────────┘  │
├─────────────────────────────────────────────────────────────┤
│                      数据层 (SQLite + CSV)                    │
└─────────────────────────────────────────────────────────────┘
```

## 已完成的 API 端点

| 模块 | 前缀 | 端点数量 | 状态 |
|------|------|----------|------|
| 设备管理 | `/api/devices` | 7 | ✅ |
| AI 服务 | `/api/ai` | 7 | ✅ |
| 测试用例 | `/api/testcases` | 6 | ✅ |
| 测试执行 | `/api/executions` | 6 | ✅ |
| 通信日志 | `/api/logs` | 3 | ✅ |
| 测试报告 | `/api/reports` | 5 | ✅ |
| 插件管理 | `/api/plugins` | 6 | ✅ |
| WebSocket | `/ws/*` | 3 | ✅ |

## 已完成的数据库表

| 表名 | 说明 | 状态 |
|------|------|------|
| `devices` | 设备注册信息 | ✅ |
| `test_cases` | 测试用例 | ✅ |
| `test_flows` | 流程图数据 | ✅ |
| `test_executions` | 测试执行记录 | ✅ |
| `test_step_results` | 步骤执行结果 | ✅ |
| `communication_logs` | 设备通信日志 | ✅ |
| `ai_models` | AI 模型配置 | ✅ |
| `plugins` | 插件注册信息 | ✅ |
| `test_reports` | 测试报告 | ✅ |
| `report_templates` | 报告模板 | ✅ |
| `system_config` | 系统配置 | ✅ |

## 已完成的文档

| 文档 | 说明 | 大小 |
|------|------|------|
| `docs/PRD.md` | 产品需求文档 | 32.2 KB |
| `docs/ARCHITECTURE.md` | 系统架构设计 | 27.7 KB |
| `docs/API_SPEC.md` | API 契约文档 | 23.9 KB |
| `docs/DB_DESIGN.md` | 数据库设计 | 19.1 KB |
| `docs/TECH_DECISIONS.md` | 技术决策记录 | 19.5 KB |
| `docs/USER_MANUAL.md` | 用户使用手册 | 23.0 KB |
| `SPEC_DEBUG_TERMINAL.md` | 调试终端设计规范 | 14.9 KB |
| `TASKS_DEBUG_TERMINAL.md` | 调试终端任务分配 | 15.6 KB |

---

## 2026-07-26: Bug 修复 — 重置软件、API Key 保存、模型测试 400

### 重置软件进程未完全关闭
- **根因**：`restart_helper.py` 只 `pkill -f 'run.py'` 杀 reloader 父进程，`uvicorn` 的 worker 及其 `multiprocessing` fork 仍占用 8000 端口 → 旧服务未停、重启失败
- **修复**：`restart_helper.py` 重写 — 按端口查 PID（`ss`/`lsof`/`fuser` 回退）→ 杀进程树 → `pkill -f 'run.py'` + `pkill -f 'app.main:app'` 双重兜底 → 重新拉起
- **验证**：真实 HTTP 调用 `/api/system/restart` → 返回 `restarting` → 8s 后健康检查 OK → 模型与数据完整保留

### API Key 配置页显示为空
- **根因**：数据层持久化正常（临时库 + 真实端点双验证 Key 正确落库），前端「编辑」弹窗不显示 Key（安全考虑），用户误以为未保存
- **修复**：编辑时以掩码 `••••••••••••` 显示 → 提交时保留原 Key（掩码或空值发送为 `undefined`）；前端提示"输入新值则覆盖"
- **预防**：模型配置页供应商选择时动态 placeholder 显示该供应商有效模型名（如 DeepSeek → `deepseek-v4-pro / deepseek-v4-flash`）

### 模型测试 400
- **根因**：JoeAI 的 `model_name` 为 `DeepSeek Flash`，DeepSeek API 要求精确名称 `deepseek-v4-pro` 或 `deepseek-v4-flash`
- **修复**：更新 `model_name` 为 `deepseek-v4-flash` → 测试通过 `status: ok`、对话正常返回

---

## 2026-07-27: 流程图增强 — 判断/循环/拖拽编辑/可执行代码生成

### AI 驱动流程图生成
- 更新 `ai_service.py` 测试用例生成 prompt：要求 AI 在每步骤中输出 `flow_type`（action/condition/loop）、条件表达式、循环参数
- 更新 `testgen_service.py` `_description_to_flow`：根据 `flow_type` 生成 **判断节点**（菱形，含 true/false 分支 + 合并点）和**循环节点**（for/while，含 body + exit 边）
- 流程图以 ReactFlow JSON（nodes/edges）存储于 `test_flows` 表

### 流程图编辑器重写（frontend/pages/TestFlowEditor.tsx）
- **自定义节点**：Start（绿色药丸）、Action（蓝色矩形）、**Condition（黄色菱形）**、**Loop（紫色矩形）**、End（红色药丸）
- **节点面板**：左侧 120px 侧边栏，拖动节点到画布即添加
- **双击编辑**：Action 节点可编辑命令/预期结果；Condition 可编辑条件表达式 + true/false 标签；Loop 可编辑 for/while + 循环变量 + 次数
- **边编辑**：双击边可编辑标签（用于条件分支）
- **删除**：选中节点/边后按 Delete 或点击「删除选中」按钮（开始/结束节点受保护）

### 可执行代码生成
- 新增 `backend/app/services/codegen_service.py`：遍历流程图拓扑，递归生成完整 Python 测试脚本
  - Action → `send_command()` + `assert` + 步骤计数
  - Condition → `if/else` 块
  - Loop → `for i in range(n)` / `while condition`
- 新增 API 端点：`POST /api/testcases/{id}/generate-code`
- 前端「生成代码」按钮 → 调用后端 → Drawer 展示代码 → 一键复制
- 验证：10 节点 12 边的温度监控流程图 → 生成 90 行 Python，含嵌套 if/else + for 循环 + 断言

### 前端 API 方法扩展
- `testCaseAPI.generate` — AI 生成并保存测试用例
- `testCaseAPI.getFlow` / `createFlow` / `updateFlow` — 流程图 CRUD
- `testCaseAPI.generateCode` — 流程图转代码

---

## 2026-08-01: 流程图编辑器 Bug 修复 + 撤销/重做 + 代码生成器修复

### Bug 修复: 连线选中后无法删除

- **根因**：`TestFlowEditor.tsx` 中 `handleDelete` 的边过滤条件写反 — `eds.filter((e) => e.selected || ...)` 意图删除已选中的边，但逻辑上是「保留」已选中的边，导致选中边后按 Delete 无反应
- **修复**：`e.selected` → `!e.selected`（删除选中的边而非保留），同时修复 `handleDelete` 的回调依赖使其在键盘快捷键中正常工作
- **快捷键增强**：Delete/Backspace 键现在直接触发删除（不受输入框聚焦影响），Ctrl+Z 撤销、Ctrl+Y 重做

### 新功能: 撤销/重做 (Undo/Redo)

- **历史栈**：`useRef` 存储 nodes/edges 快照数组，最大 50 步上限
- **快照时机**：拖拽添加节点、连线、编辑节点配置、编辑边标签、删除操作前自动 push
- **撤销/重做**：`_skipHistoryRef` 防止还原时的二次记录；`canUndo`/`canRedo` 控制按钮状态
- **UI**：工具栏新增「撤销」「重做」按钮（ArrowLeftOutlined 图标，重做按钮水平翻转显示）

### 代码生成器修复 (backend/app/services/codegen_service.py)

修复了 3 个 bug：

1. **函数体缩进错误**：初始 `walk()` 调用 `indent=2`（8 空格）→ 改为 `indent=1`（4 空格），末尾 `log.info`/`return results` 缩进同步修正
2. **f-string 引号嵌套语法错误**：断言消息 `f'Expected {expected!r}...'` 在 expected 为 `'OK'` 时生成 `f'Expected 'OK'...'` → 语法错误；改为双引号外层 `f\"Expected {expected}...\"`
3. **条件分支汇聚点错误嵌套**：`walk(true_target)` 会继续递归 walk 其剩余邻居 → 汇聚点（如 loop_repeat）被写入 if 分支内部；新增 `no_remaining` 参数，条件分支 walk 时 `no_remaining=True`，汇聚点由 condition handler 在 if/else 后通过取两个分支目标的直接后继交集显式 walk

### 测试验证

- 5 类流程图全覆盖测试全部通过：顺序流 / while 循环 / 中文标签(是/否) / YesNo 标签 / 无标签 fallback
- API 端到端验证：`POST /api/testcases/{id}/generate-code` → 生成代码编译为合法 Python
- 前端 `tsc --noEmit` 类型检查通过

---

## 2026-08-05: AI Token 预算与 JSON 输出优化

### 问题背景

DeepSeek V4 是推理模型，`max_tokens` 在 `reasoning_content`（内部推理）和 `content`（最终输出）之间共享。模型优先将 token 分配给推理过程，导致 JSON 输出被截断，测试用例生成为空。

### 实施方案（5 项优化）

1. **System Prompt 优化**：`ai_service.py` 中 `generate_test_cases` 的 system prompt 从约 2500 字符压缩到紧凑 schema 描述（~800 字符），节省约 700 tokens，直接让渡给 JSON 输出。

2. **前端默认 max_tokens 提升**：`ModelConfig.tsx` 新建模型时默认 `max_tokens` 从 2048 提升到 16384，placeholder 同步更新。

3. **Chat 场景 min_tokens 提升**：`ai_service.py` 中 `chat` 方法的 token 下限从 4096 提升到 16384。

4. **reasoning_content 提取**：`OpenAIProvider.chat()` 返回结果增加 `reasoning_content` 字段，便于日志观测。

5. **生成用例保持 32768**：压缩后的 system prompt 配合 32768 token 预算已足够。

### 关键文件变更
| 文件 | 变更 |
|------|------|
| `backend/app/services/ai_service.py` | System prompt 压缩 + chat min_tokens 4096→16384 |
| `backend/app/ai/__init__.py` | `OpenAIProvider.chat()` 增加 `reasoning_content` |
| `frontend/src/pages/ModelConfig.tsx` | 默认 max_tokens 2048→16384 + placeholder 更新 |
| `KANBAN.md` | 新增优化记录 |
| `HISTORY.md` | 本记录 |

---

## 2026-08-05 (上午): AI 测试用例生成超时修复 + 鲁棒性增强

### 问题现象

AI 模型配置正常，对话有回复。但 AI 助手中点击「生成测试用例」时提示 "AI请求失败"（前端 30s 超时），而后端直接调用 curl 却能成功（耗时约 70 秒）。

### 根因定位

**前端 axios 默认超时 30 秒**。DeepSeek V4 是推理模型，`completion_tokens` 的约 70% 被 `reasoning_content`（内部推理）消耗。例如用"mini-Gateway100 读 DIG1 → CAN1 发送 0x850102"测试时，实际 API 调用：`prompt_tokens=2558, completion_tokens=14928, reasoning_tokens=10510`，耗时约 70 秒——远超前端 30s 超时。

这是一个**之前未被发现的系统性 bug**：上次 Token 预算优化已增加后端 min_tokens（32768）和 httpx 超时（120s），但未同步更新前端 axios 超时。

### 修复（4 项 + 日志增强）

1. **前端 axios 超时分层**：新增 `apiLongTimeout` 实例（300s）；AI 类 API（chat/generate/query/test/speech）全部切到长超时；基础 API 保持 120s
2. **后端 httpx 分层超时**：`OpenAIProvider.chat()` 超时从 `timeout=120.0` → `httpx.Timeout(300.0, connect=30.0)`（总超时 5 分钟，连接超时 30 秒）
3. **超时友好提示**：`apiHelper.ts` 检测 `ECONNABORTED`/`ETIMEDOUT`，提示"推理模型可能需要 1-3 分钟生成回复"，避免用户困惑
4. **日志增强**：`generate_test_cases` 增加 `elapsed` 耗时 + `reasoning_tokens` 单独计数日志，便于后续排查

### 关键文件变更

| 文件 | 变更 |
|------|------|
| `frontend/src/services/api.ts` | 新增 `apiLongTimeout`（300s），AI API 全部切到此实例 |
| `frontend/src/services/apiHelper.ts` | 超时/网络错误特殊提示 |
| `backend/app/ai/__init__.py` | httpx 超时 `httpx.Timeout(300, connect=30)` |
| `backend/app/services/ai_service.py` | 导入 `time`，`generate_test_cases` 耗时+token 日志 |
| `KANBAN.md` | 新增优化记录 |
| `HISTORY.md` | 本记录 |

### 验证

- 用户需求文本"链接mini-Gateway100，通过mini-Gateway100读取数字通道1，如果读到是0，则通过CAN1，发送CAN消息 0x850102，CAN ID=0x10，并读取回复的消息，如果没有回复，提示time out" → 生成 7 个测试用例（正常/异常/边界全覆盖）
- 后端 Python 编译 ✅ | 前端 TypeScript 编译 ✅
- 耗时 ~70s，`completion_tokens=14928, reasoning_tokens=10510`

---

## 2026-10-04 ~ 2026-10-05: Windows 兼容改造 + 打包为 Windows 安装包

### 背景

项目原先在 Linux 下开发，存在多处硬编码的 POSIX 路径与进程管理逻辑；本次目标：
① 让后端/前端/插件/测试在 Windows 上可运行；② 依赖可在 Python 3.13 上安装；
③ 产出开箱即用、内含全部测试运行环境的 Windows 安装包。

### 一、Windows 兼容修复（5 处硬编码）

| 文件 | 问题 | 修复 |
|------|------|------|
| `backend/app/communication/__init__.py` | `SerialInterface.connect()` 用 `os.path.exists(port)` 校验串口，Windows 下 COM 口不是文件 → 合法端口被拒 | 按平台分支：NT 用正则 `^COM\d{1,3}$` 校验后交 pyserial；POSIX 保持 `os.path.exists` |
| `backend/app/main.py` | `/api/system/restart` 用 `start_new_session=True` + 日志写死 `/tmp` | Windows 改用 `CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS`；日志路径改 `tempfile.gettempdir()` |
| `backend/restart_helper.py` | 依赖 `pkill`/`ss`/`lsof`/`fuser`/`killpg`，Windows 全不可用 | 重写跨平台：端口探测用 `netstat -ano`，杀进程树用 `taskkill /F /T`，按命令行匹配用 PowerShell `Get-CimInstance Win32_Process`；支持 frozen 重新拉起 exe |
| `backend/plugins/mini_gateway100_plugin.py`、`example_plugin.py` | 默认串口写死 `/dev/ttyACM0`、`/dev/ttyUSB0` | 新增 `_default_port()`：NT 返回 `COM3`，POSIX 保持原路径 |
| `backend/plugins/rigol_oscilloscope_plugin.py` | 截图默认路径 `/tmp/...`，Windows 无 `/tmp` | 改 `tempfile.gettempdir()/aitestlab_rigol/screen.png` |

### 二、依赖可在 Python 3.13 安装（`backend/requirements.txt`）

- 移除未被任何模块引用的 `pandas<2.0` / `numpy<1.25`（旧 pin 在 Py3.13 无 wheel）
- `sqlalchemy 2.0.23 → 2.0.36`（2.0.23 在 Py3.13 触发 TypingOnly 断言）
- `pydantic 2.5.2 → 2.10.6`、`pydantic-settings 2.1.0 → 2.7.1`（旧版依赖 pydantic-core 2.14.5，Py3.13 无预编译 wheel，强制源码编译 Rust）

### 三、前端类型修复（`tsc` 严格模式）

TypeScript 5.9 + `noImplicitAny` 下 13 处回调参数隐式 `any` → 全部补显式类型（`WidgetConfigDrawer.tsx`、`ResultParserConfig.tsx`、`CustomDashboard.tsx`、`Executions.tsx`、`Logs.tsx`、`ModelConfig.tsx`），前端 `build` EXIT=0。

### 四、独立运行 / 打包支持

- `backend/app/core/config.py`：新增 `_bundled_dir()`，frozen 时插件/静态资源从 `sys._MEIPASS` 解析；CORS 增加 `localhost:8000` / `127.0.0.1:8000`；新增 `STATIC_DIR`
- `backend/app/main.py`：挂载 `static/` 托管前端产物 + SPA fallback，使单进程 `:8000` 同时提供 UI 与 API
- `backend/run.py`：frozen 时 `chdir` 到 `%LOCALAPPDATA%\AITestLab`（可写数据目录），传 app 对象 + `reload=False`；dev 仍用 import string + `reload=True`；支持 `--restart-helper` 参数；启动后自动打开浏览器
- 新增 `backend/aitestlab.spec`（PyInstaller onedir，hiddenimports 覆盖 uvicorn/fastapi/sqlalchemy/pydantic/anyio/httpx/pyvisa/can/serial win32 后端/aiosqlite 等，datas 打包 static+plugins+manuals+skills+文档）
- 新增 `backend/make_icon.py`（PIL 生成 `static/aitestlab.ico`）
- 新增 `backend/aitestlab.nsi`（NSIS 脚本，安装到 `%LOCALAPPDATA%\Programs\AITestLab`，含开始菜单/桌面快捷方式与卸载器）

### 五、测试与验证

- 后端 `compileall` + `import app.main` 通过；服务冒烟：`/api/health`、`/api/devices`、`/api/devices/discover`、`/api/plugins/discovered`（2 插件）、`/api/dashboards/snapshot`、`/api/testcases/` 全部正常
- 单测：`test_codegen`、`test_can_comlog`、`test_mg100_skill_syntax`（改为相对路径）通过；`test_serial_multiline`（依赖 POSIX `pty`）加 Windows 跳过
- 前端 `npm install` + `vite build` + `tsc --noEmit` 通过
- 打包产物验证：`AITestLab.exe` 启动 → 服务/前端/API 全通，数据落 `%LOCALAPPDATA%\AITestLab`；NSIS 静默安装到测试目录成功（含 exe、Uninstaller、Python 运行时）

### 交付产物

- `backend/dist/AITestLab-Setup-v1.0.0.exe`（NSIS 安装包，~21 MB，内含全部测试运行环境）
- `backend/dist/AITestLab/AITestLab.exe`（PyInstaller onedir 可直接运行版）

### 备注

`.gitignore` 新增忽略 `node_modules/`、`frontend/dist/`、`backend/static/`、`build/`、`dist/`、`.workbuddy/`；构建产物不入库（通过 Release 分发）。

---

## 2026-10-05: 节点输入/输出（Issue #4）+ Skill 编辑器 + 插件编辑器（v0.7.0）

> 分支 `feature/flow-enhancements`

### Issue #4：所有节点支持输入参数与输出返回值

- 新增 `backend/app/services/flow_context.py`，作为**代码生成器**与**运行时执行引擎**共用的
  单一实现，保证「生成代码」与「实际执行」对变量的解析行为完全一致：
  - `render_template()`：`{占位符}` 渲染，未知占位符原样保留便于发现拼写错误
  - `coerce_value()`：string / int / float / bool / hex 类型强转，失败回退原文不中断执行
  - `safe_eval()` / `eval_condition()`：白名单内置函数的安全表达式求值
  - `seed_context()`：从初始化节点变量播种上下文
  - `resolve_inputs()`：输入参数取值优先级 = 上下文（前序节点同名输出）→ 声明默认值
  - `collect_outputs()`：按 `response` / `parsed_N` / 解析字段名取值，空表达式默认 `response`
  - `available_variables()`：供 UI 展示「可用变量」清单
- **代码生成器**（`codegen_service.py`）：
  - 注入 `_r / _cast / _p / _out / _cond` 运行时助手，`ctx` 在 `run()` 开头初始化
  - 命令与预期结果统一包 `_r(..., ctx)`；初始化节点变量同时写入 `ctx`
  - 条件 / while / 进入条件 / 跳出条件改用 `_cond(expr, ctx)`，可直接写 `voltage > 10`
  - 操作节点与循环节点在解析后追加输出返回值赋值与日志
- **运行时执行引擎**（`execution_service.py`）：每步先解析输入 → 渲染命令/预期 → 下发 →
  用 `response / parsed_N / 解析字段名` 作用域收集输出 → 写回上下文；
  `step_completed` WebSocket 事件新增 `context` 字段
- **前端**（`TestFlowEditor.tsx`）：节点编辑弹窗新增「输入参数 / 输出返回值」Form.List
  （名称 / 类型 / 默认值或表达式 / 说明），以及「可用变量」标签（点击即复制 `{变量名}`）；
  画布上的操作 / 初始化 / 循环节点显示 in/out 数量徽标

### Skill 编辑器（`/skill-editor`）

- 左侧列表选择现有 Skill，右侧编辑名称 / 协议标识 / 关键词 / Markdown 正文，保存写入
  `plugins/skills/<protocol>_skill.md`（frontmatter 自动生成）；修改协议标识会同步重命名文件
- 支持上传或粘贴 `.md` 导入，protocol 从 frontmatter 或文件名（`foo_skill.md` → `foo`）推断
- 后端新增 `POST /api/plugins/skills`、`PUT /api/plugins/skills/{protocol}`、
  `POST /api/plugins/skills/import`、`DELETE /api/plugins/skills/{protocol}`；
  `plugin_service` 新增 `save_plugin_skill` / `import_plugin_skill` / `delete_plugin_skill`

### 插件编辑器（`/plugin-editor`）+ 插件模板

- 新增 `backend/app/services/plugin_editor_service.py` 与 `backend/app/api/plugin_editor.py`
  （`/api/plugin-editor/templates`、`/files`、`/validate`）
- 4 套模板放在 `backend/plugins/templates/`（子目录不会被插件扫描器当成插件）：
  **通信协议**、**设备驱动**、**数据解析**、**报告模板**；每套都带可运行示例与 TODO 标注
- 新建插件时按 `{{PLUGIN_NAME}} / {{CLASS_NAME}} / {{PROTOCOL_NAME}} / {{VERSION}} / {{DATE}}`
  占位符自动填充，生成的文件可直接通过语法校验并含插件类
- 编辑器支持在线改源码、「语法校验」（`compile` + AST 找 `BaseProtocolPlugin` 子类）、
  删除文件；插件管理页新增两个入口按钮

### 验证

- 4 套模板渲染后 `compile()` 全部通过；Skill 增 / 改 / 删 / 导入实测通过
- 前端 `tsc --noEmit` 与 `npm run build` 通过

---

## 2026-10-05: PeakCAN 连接鲁棒性加固（v0.7.1）

> 背景：`Test/Issue_Bug/PeakCAN无法链接.png` —— Windows 上连接 PeakCAN 设备报
> `[WinError 10047] 使用了与请求的协议不兼容的地址`，且错误信息中没有任何可定位的原因。

### 根因分析

- `[WinError 10047]`（`WSAEAFNOSUPPORT`）是 **Windows 上创建 AF_CAN socket** 时产生的，
  即 SocketCAN 被用在了 Windows 上。SocketCAN 依赖 Linux 内核 CAN 子系统，Windows 不存在。
- 错误文本**没有**插件包装层（如 `Failed to open CAN channel ...`），说明它不是被
  `connect()` 的 `except can.exceptions.CanError` 捕获后重新抛出的 —— python-can 在
  建 socket 阶段抛的是裸 `OSError`，因此直接穿透 `device_service` 到了前端。
- 原 `auto` 检测是“单次盲试”：一旦选错组合（例如 `can0` 存在但 `operstate=down`、
  或 PCAN-Basic 驱动缺失）就没有任何回退，失败原因也看不到。

### 修复内容（`backend/plugins/peakcan_plugin.py` → v1.1.0）

- **多候选按序重试**：`_candidate_list()` 生成有序 `(接口, 通道)` 列表 —— 显式 channel
  （按名字猜驱动：`can0`/`vcan0` → socketcan，其它 → pcan）→ 已 UP 的 SocketCAN 接口 →
  其它 SocketCAN 接口 → 检测到的 PCAN 通道 → 平台默认。
  **Windows 上 SocketCAN 永远不会成为候选**；显式传 socketcan 或 `can0` 通道时直接给出中文说明。
- **不再泄漏裸 OS 错误**：`can.interface.Bus()` 改为捕获 `Exception`，把每个候选的失败原因
  逐条收集，最终抛出带完整尝试清单 + 平台修复提示的 `ConnectionError`。
- **`_explain()` 错误翻译**：`10047` / `Network is down` / `No such device` / 缺 PCAN DLL
  等分别转为可操作的中文原因与命令。
- **`_socketcan_channels(only_up=True)`**：读 `/sys/class/net/*/operstate`，把 `down`
  的接口排到后面，避免“接口存在但打不开”导致的误判。
- **新增诊断能力**：`send({"action": "diagnose"})`（环境报告：平台、python-can 版本、
  候选顺序、检测通道、上次失败原因、修复提示）与 `send({"action": "scan"})`（通道列表），
  **断开状态即可调用**；`get_status()` 增加 `platform` / `is_windows` / `last_error` /
  `available_socketcan_up_channels`；`Error` 场景下 `send()` 会把上次失败原因一并带出。
- **JSON 命令字符串归一化**：UI / 调试终端下发的是字符串，原 `send()` 只认 `id#hex` 或 dict，
  于是手册与 Skill 里写的 `{"action": "scan"}`、`{"arbitration_id": 291, "data": [...]}`
  会被当成 CAN 字符串并报 `Invalid CAN string format`。现在以 `{` 开头的字符串先尝试
  `json.loads`，成功则按 dict 处理（`action` → 分发；其余 → 正常发帧）。

### 文档

- `docs/PEAKCAN_PLUGIN.md`：补充「候选顺序」说明、`diagnose` 命令与返回示例，
  故障排查表新增 `WinError 10047` 一行（指向 PCAN-Basic 驱动与 `interface=pcan`）及推荐排查顺序。

### 验证

- 插件文件语法/结构检查通过（无 lint 错误）；候选顺序逻辑覆盖 Linux / Windows 两条分支。
- 受限于当前环境（Linux，无 PCAN 硬件、无 Windows），硬件连接需在设备机上通过
  `{"action": "diagnose"}` 的输出最终确认。

---

## 下一步计划
- [ ] 端到端集成测试（AI → 流程图 → 编辑 → 代码 → 执行）
- [ ] 性能优化（启动速度、大数据渲染）
- [ ] 国际化（中英文界面切换）
- [x] 打包与安装程序制作（v1.0.0 Windows 安装包 ✅）
- [ ] 更多仪器驱动的适配与测试
- [ ] CI/CD 流水线搭建
- [ ] 流程图编辑器能力增强（详见 GitHub Issues：复制粘贴/节点类型切换/循环节点动作/循环条件/节点输入输出/初始化节点）

---

> 最后更新：2026-10-05