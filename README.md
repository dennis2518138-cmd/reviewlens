<div align="center">

# ReviewLens

**一个「先审后发」的电商评论分析 Agent**

问一句「物流在抱怨什么」→ 检索真实评论 → 拆解任务 → 统计与跨口径对比 → 写出**每句都能追溯到原文**的报告；
**但不直接发布**：停下来等人审批，不满意可以打回重写。

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](#快速开始)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.162-009688?logo=fastapi&logoColor=white)](#架构)
[![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1f3b3b)](https://langchain-ai.github.io/langgraph/)
[![Docker](https://img.shields.io/badge/Docker-compose-2496ED?logo=docker&logoColor=white)](#docker)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

[演示](#演示) · [架构](#架构) · [关键设计](#关键设计) · [评测结果](#评测结果) · [快速开始](#快速开始) · [开发日志](docs/DEVLOG.md)

</div>

![ReviewLens demo](demo/preview.gif)

> 完整 25 秒演示：[demo/reviewlens_demo.mp4](demo/reviewlens_demo.mp4)

## 它解决什么

LLM 做评论分析最常翻车的三件事，这个项目逐条对着解：

| 常见翻车 | 这里的做法 |
|---|---|
| **编造**：说得头头是道，原文里没有 | 强制 RAG，结论只能引用检索到的评论；提示词写死「评论里没有的，直接说没有」，报告里的数字全部来自工具输出 |
| **不可控**：一次生成直接交付 | **HITL 中断**：报告写完停在图里等人审，`approve` 才发布，`reject` 带意见回环重写；单号跨进程、跨容器重启都能查回来 |
| **不可证**：不知道准不准、快不快 | 五套可重跑评测：检索（同源/非同源两栏 + 稀有 token）、脏数据（三栏）、协议（14 项）、鉴权边界（11 项）、端到端（5 次中位数） |

数据是 210 条合成评论（6 个 SKU / 2 个品类，含金标注与 28 条人为脏数据），全部入库检索、可核对。

## 演示

| ① 提问 → 6 行进度 → 待审草稿 | ② 写意见拒绝 → 当场重写 | ③ 通过 → 发布留痕 |
|---|---|---|
| ![](demo/shot_5.5.png) | ![](demo/shot_12.0.png) | ![](demo/shot_23.0.png) |

界面是**一个 HTML 文件**（`web/index.html`，无框架无构建），由 FastAPI 同源挂载，SSE 单流驱动：
进度、打字机、审批面板、两轮重写全在同一条事件流上。

## 架构

```mermaid
flowchart TD
    U[用户提问] --> RE[检索: 向量 + BM25 混合召回]
    RE --> O[编排器: structured output 出 plan]
    O -->|fan-out 并行| A[评分分析子图: 取数 → 判断]
    O -->|fan-out 并行| B[话题分析子图: 取数 → 判断]
    A -->|fan-in| C[对比节点: 跨口径综合]
    B -->|fan-in| C
    C --> R[报告 agent: 采用已有结论, 不足时才补调工具]
    R <--> T[ToolNode: clean_data / sentiment_stats / keyword_extract]
    R --> H{HITL 审核}
    H -->|approve| OUT[发布报告]
    H -->|reject 带意见| R
```

- 状态机：LangGraph `StateGraph` + 共享 `AnalysisState`；子图只回写自己那一段，避免互相污染。
- 持久化：`AsyncSqliteSaver` 检查点，`/review/{单号}` 不碰模型就能查这单卡在哪。
- 流式：`stream_run()` 把 LangGraph 事件翻译成 7 种前端事件（`run.started` / `node.progress` / `tool.progress` / `assistant.delta` / `review.required` / `run.completed` / `run.failed`）。

## 关键设计

每条都有实测依据，踩过的坑写在 [docs/DEVLOG.md](docs/DEVLOG.md)。

| 设计 | 为什么这么做 | 实测 |
|---|---|---|
| 编排器用 **structured output + 枚举白名单** | 让模型自由输出任务列表，它会编不存在的任务类型和商品 ID | 任务类型是 `Literal["rating","topic","compare","report"]`，越界直接校验失败；商品 ID 走提示词 + 事后字符串匹配，匹配不到才回退全部 |
| 评分/话题**子图并行 + fan-in** | 两条链路互不依赖，串行是白等 | 并行 8.0s vs 手工串行 8.6s，**只省 0.6s**：瓶颈在 4 次串行 LLM，不在并行度 |
| **工具轮次硬闸** | 模型会为同一批数字反复调工具，递归上限兜不住 | `tool_rounds` 只在真请求工具时 +1，到 2 轮就不再给工具、强制出文本；否则同一条问题有时过有时崩 |
| **子图失败降级** | 一个维度抛异常会让整条链失败，兄弟子图还白跑完 | `attach` 里 try/except，把 `{维度}_error` 写进 state 继续走；实测注入异常后仍有 738 字草稿进审批 |
| **工具报错当数据** | `ToolNode` 默认把工具异常往上抛，一次接口超时就是整条请求 500 | 改 `handle_tool_errors=True`：异常变成 `status=error` 的 `ToolMessage`，模型能看到失败并决定换工具或如实说明 |
| **跨品类不给优劣结论** | 不同品类的评分均分横向比没有业务含义，会得出「谁更值得买」这种假结论 | `compare` 按品类分组，跨品类时 `worst/best` 置空；**全局排序和全局均分都不传给模型**，只给组内顺序 + SKU→品类标签；品类规则也写进两个子图的 judge |
| 检索用 **BM25 + 向量 + RRF** | 纯向量对稀有 token 会休克（库里有、但排不进来） | `HX3216` / `AirPods` 各只有 1 条评论含该词：纯向量**未命中 / 第 3 名** → 混合召回**都是第 1** |
| SSE **双层过滤** | 不过滤会把内部 JSON 碎片和重复进度吐到界面上 | token 只认 `langgraph_node == agent`（663 段里只有 277 段是报告）；进度只认 `ev["name"] == node`（11 条里 6 条才是真节点）。**不能用「见过就跳过」去重**，否则 reject 回环时"正在重写"会被吞 |
| `interrupt` 之前**不许有副作用** | LangGraph 恢复时会把 `human_review` 节点整个重跑 | 实测拒绝后进度是「等待人工审批 → 撰写报告 → 等待人工审批」，写库/扣款放在这里 = 一次审批两次副作用 |

### 编排器：为什么用 structured output 加枚举白名单

让模型自由回答"该跑哪些分析"，它会输出没实现的任务，或者编个商品 ID。所以给它一个 pydantic schema：
`workers: list[Literal["rating","topic","compare","report"]]`，写别的直接校验失败，
路由层就不用写一堆兜底分支。

商品 ID 反过来是软约束：提示词里给 6 个已知 ID，拿到问题后用子串匹配，匹配不到就查全部。
因为「物流怎么样」这种问题里一个商品 ID 都没有，这是合法输入，不该当错误拒掉。

### 子图并行：收益只有 7%，为什么还留着

评分和话题两个分析互不依赖。`route_by_plan` 返回列表触发 fan-out，两条边都指向 compare，
它只跑一次并等两边都完成——这是 LangGraph 的 fan-in 语义，不用自己写锁。

实测并行 8.0s、手工改串行 8.6s，只省 0.6s。整条链五六次 LLM 调用里只有两个 judge 能重叠，
前后都是串的。留着不是为了速度：它把两个分析维度解耦，加第三个维度时不用改串行链，
compare 拿到的也是两边各自的结构化结论，不是揉在一起的一坨。

### 工具轮次闸：为什么不用 recursion_limit

模型会为同一批数字反复调工具。`recursion_limit` 是全局步数上限，一次工具往返就占两步：
设小了正常流程崩，设大了拦不住循环，而且超限是抛 `GraphRecursionError` 直接 500。

改成在 state 里记 `tool_rounds`，只在 `reply.tool_calls` 非空时 +1，到 2 轮就不再给工具。

第一版是"到顶直接跳 human_review"，实测发现不行：模型第 3 次还在要工具，而那一轮的回复是空的，
审批的人看到白屏。现在改成到顶那一轮换成不带工具的模型、强制出文本。中间还踩到一个协议坑：
那条"想调工具但没执行"的 `AIMessage` 不能留在历史里——OpenAI 要求 `tool_calls` 后面必须跟配对结果，
留着它整条会话都会 400，得用 `RemoveMessage` 删掉。

2 这个数是拍的，没做对照实验。

### 子图失败：为什么一个维度挂掉不拖垮整条链

默认行为实测过：一个节点抛异常，`compare` 不会被调度，整条 run 直接失败。更亏的是**兄弟子图不会被取消**
——异常 0.36s 才抛出，另一个子图 0.30s 已经跑完，那部分 token 白烧。

所以 `attach` 里包了 try/except：子图失败就把 `{维度}_error` 写进 state，让链路继续走。
`compare` 拿不到评分时要分两种情况：**没被计划**（问题只问话题）什么都不写；**计划了但失败**才记 `compare_error`。
第一版没分，结果只排 `topic` 的问题全被误报"评分缺失"，测试当场抓到。

报告 agent 的提示词里加了一条：有维度失败必须写明缺哪个、为什么，不许用推测填补。

实测（把 `judge_rating` 改成抛 `RuntimeError`）：链路不崩，`rating_error` 和 `compare_error` 都进了 state，
738 字草稿正常进审批，报告明确说了评分维度失败，同时 agent 自己调工具把评分数据补上了。
代价在「已知限制」：兄弟子图不会被取消，失败那一半的 token 已经花掉，也没做重试。

工具报错是同一个思路的另一个入口：`ToolNode` 默认 `raise`，工具一抛异常整条 run 就失败。
改成 `ToolNode(TOOLS, handle_tool_errors=True)`，异常会变成一条 `status=error` 的 `ToolMessage`
（内容形如 `Error: RuntimeError('模拟：数据库超时') Please fix your mistakes.`），模型读到之后可以换工具，
也可以如实说取不到。A/B 实测：默认直接抛 `RuntimeError`；加了开关后节点正常返回 `ToolMessage`，`tool_call_id` 保留。

### 跨品类：为什么这时候不给「最差/最好」

问「耳机和牙刷哪个更值得买」时，问题里没有任何 SKU，`pick_ids` 回退全部 6 个，
耳机和牙刷的评论就混进同一张评分表。按均分排序给出 worst / best，等于告诉用户
「XX 比 YY 更值得买」——这两个品类的评分基准、使用场景、评价维度都不一样，横向比没有意义。

现在 `compare` 先按品类分组、组内排序；**跨品类时 `worst`/`best` 直接置空**，
不给任何能被读成「谁更好」的值。前端在这种情况下把「支撑最强 / 最反对」显示成「跨品类，不做优劣排序」。

光禁结论不够，得断掉原料：跨品类时**全局排序和全局均分都不传给模型**，只给「品类内顺序 + 组内均分」，
外加一张 SKU → 品类的标签表（不给标签它会说「数据不足」，给标签它才做得了组内排序）。
这张表是 `data/catalog.json`，由 `scripts/build_index.py` 从评论数据里生成；
第一版我是用 ID 前缀硬算的，后来才发现 Chroma 的 metadata 里早就写着 `category`，只是全项目没人读它。
品类规则也塞进了评分子图和话题子图的判断提示词——第一版只加在 `compare` 里，结果 `rating_finding`
自己先做了横向比较，那句话一路传到报告里。

实测：问「耳机和牙刷哪个更值得买」，`cross_category=True`、`worst/best=None`，
报告开头是「不能比较，也无法给出购买建议……只各自在品类内部排序」，接着列
「耳机：TWS-M2 3.47 → TWS-P3 3.61 → TWS-X1 3.71」和牙刷一组，全文没有「低于/高于/不如」这类跨品类比较。
单品类的问题不受影响，worst / best 仍是 TWS-P3 / TWS-X1。

### 混合召回：为什么是 BM25 + 向量 + RRF

向量擅长语义，但它把整句压成一个 512 维向量，**具体型号串会丢**：查 `HX3216` 时三条结果全不相关，
因为模型没见过这个型号，只知道"像个电子产品型号"。BM25 数词的精确出现，那条一带就命中，
但它不懂同义（查"续航"找不到只写"电池"的评论）。所以两路各取 top20 再合并。

合并不能用加权求和：cosine 相似度是 0~1，BM25 分数没有上界，直接相加等于让 BM25 碾压向量。
RRF（Reciprocal Rank Fusion）只用**名次**——`score = Σ w / (60 + rank)`，60 是原论文的平滑常数，
防止任何一路的第一名压倒性领先。两路用同一种语言（名次），就不需要校准分数。

代价写在「已知限制」里：12 条非同源查询 MRR 只从 0.9028 到 0.9167，涨得不多。

### 实时推送：为什么用 SSE 而不是 WebSocket

这条链路只需要**服务端往下推**：6 行进度、逐字 token、审批结果。用户的问题是另一次普通请求，
不需要在长连接上往回说话。单向就够，所以选 SSE（Server-Sent Events，浏览器原生 `EventSource`）。

| | SSE | WebSocket |
|---|---|---|
| 方向 | 服务端 → 浏览器 | 双向 |
| 协议 | 普通 HTTP 长连接 | 独立协议，要 Upgrade 握手 |
| 断线重连 | **浏览器自带** | 要自己写 |
| 数据 | 文本帧（`event:` + `data:`，空行分隔） | 文本 + 二进制 |

代价是三个具体的坑，都踩过：

- **只能 GET**：`EventSource` 不能设请求头、不能带 body。审批参数只能塞 query（`decision`、`note` 要
  `encodeURIComponent`），后来加鉴权时 SSE 也只能用 `?token=` 而不是 `Authorization` 头。
- **中间代理会缓冲**：攒够一块才转发，表现是"卡很久然后一次性全出来"。所以配了 `ping=15` 心跳撑住连接。
  （这条只是配置，**没有实测触发过**，见「已知限制」。）
- **断连不会自动停服务端**：浏览器关了，异步生成器还在跑就会继续烧 LLM 调用。所以每条事件之间查
  `request.is_disconnected()`，断开后 `aclose()`。

### SSE：为什么需要两层过滤

`astream_events` 会把图内部**所有**事件都吐出来，噪声来自两个完全不同的地方，判据也不同：

| 噪声 | 一次请求的实测 | 判据 |
|---|---|---|
| 别的节点也在调模型 | `on_chat_model_stream` 663 段里只有 **277 段**属于报告节点，其余是 judge / compare / orchestrator 的结构化 JSON 碎片 | `metadata.langgraph_node == "agent"` |
| 节点内部还会发同名事件 | 11 条 `on_chain_start` 里只有 **6 条**是真节点；RunnableSequence、结构化输出 parser、子图、条件路由函数都带着同一个 `langgraph_node` | `ev["name"] == node` |

不能图省事用"见过就跳过"去重：reject 回环时 agent 会**真的跑第二遍**，
按集合去重会把第二轮吞掉，前端就停在"正在重写"不动了。

### 中断点：为什么 interrupt 之前不能有副作用

LangGraph 恢复时会把 `human_review` 节点**从头重跑一遍**，`interrupt()` 第二次执行才返回
resume 进去的值。所以 interrupt 之前的代码会跑两次：写库就写两条，发通知就发两次。

现在的节点在 interrupt 之前只读 state、算一个 info 字典，纯计算，副作用都在 resume 之后。
证据在界面上：进度条会显示「等待人工审批 → 撰写报告 → 等待人工审批」，那三行就是节点重跑。

## 评测结果

五套评测都可重跑，结果落盘 `data/eval_*.json`（数字是真实输出，未挑选）。

### 检索

同源 6 条、非同源 12 条、稀有 token 2 条。

| 套件 | n | hit@1 | hit@3 | MRR |
|---|---|---|---|---|
| 同源（查询词=词表词） | 6 | 6/6 | 6/6 | 1.000 |
| **非同源（口语/比喻/场景）** | 12 | 10/12 | **12/12** | **0.9167** |
| 稀有 token `HX3216` | 1 | 纯向量未命中 → 混合 **第 1** | | |
| 稀有 token `AirPods` | 1 | 纯向量第 3 → 混合 **第 1** | | |

同源满分没有意义（自己出题自己答）；**非同源 hit@3 12/12 才是这套检索的真实水平**，掉出首位的 2 条样本保留在报告里不藏。

### 脏数据检测

210 条全量，真值 `is_dirty`：28 脏 / 182 净。

| 类别 | 结果 |
|---|---|
| 格式类（规则可达） | recall **14/14**，误杀干净样本 **0** |
| 重复类（按文本分组） | 11 组全部正确塌缩 |
| 语义矛盾（评分与文本相反） | 规则 **0/4** —— 设计如此，交给下游判断，不并入格式召回率 |

### 协议 / 入参回归

14/14：空问题 422、非法 decision 422、不存在单号 409、422 必须发生在开流之前、`/review/stream` 不被 `/review/{thread_id}` 抢占。

### 端到端

同问题连跑 5 次，容器内。

| 指标 | 中位数 | 区间 |
|---|---|---|
| 首字 | 4.36s | 4.07 ~ 5.42 |
| 出草稿 | 6.08s | 5.43 ~ 6.72 |
| 审批发布 | 1.42s | 1.32 ~ 1.52 |
| 全程 | 7.47s | 6.95 ~ 8.22 |

> 服务端固定开销约 25ms（图启动 2~127ms、检索 warm 17~27ms）；那 1 秒级的冷启动已用
> `lifespan` 预热挪到启动阶段。5 次完整问答的成本在 ¥0.01 量级。

## 快速开始

需要 Python 3.12 与本机 embedding 模型（94 MB，二进制不入库）。

```bash
# 1) 依赖
uv venv --python 3.12 .venv && .venv\Scripts\activate
pip install -r requirements.txt

# 2) 配置（仓库不含 .env）
#    LLM_BASE_URL / LLM_MODEL / LLM_API_KEY / CHROMA_PATH

# 3) 下模型 → 建索引 → 起服务
python scripts/build_index.py        # {"indexed": 186, "skipped": 24, "count": 186}
python -m uvicorn app.main:app --port 8000
```

打开 <http://127.0.0.1:8000/>，输入「物流方面用户在抱怨什么？」：
先看 6 行中文进度，然后是**待审批草稿**；`拒绝，按意见重写` 会实时重写第二版，`通过并发布` 才出报告。

## Docker

```bash
docker compose up -d --build      # → http://127.0.0.1:8800
```

镜像 925 MB、构建上下文 87.75 KB（`.venv` 364 MB 与 91 MB 权重都不进镜像）。三处取舍：

| 决定 | 依据 |
|---|---|
| 基础镜像 `python:3.12-slim`，**不用 alpine** | `onnxruntime`/`chromadb` 只发 glibc 的 wheel；alpine 是 musl，装不上 |
| slim 里补 `libgomp1` | 不装则 `import onnxruntime` 直接报 `libgomp.so.1: cannot open shared object file` |
| **不加 `--workers`** | 检查点是单文件 SQLite（单写者），多进程会互相锁 |

密钥走 `env_file`、数据走卷；镜像内实测没有 `.env`／`.venv`／`models`。
设了 `API_TOKEN` 之后，业务接口要求 `Authorization: Bearer`（SSE 用 `?token=`），`/health` 与首页不挡。

## 项目结构

```
app/
  graph.py        状态图装配（节点、条件边、并行 fan-in）
  orchestrator.py 编排器：structured output 出 plan + 路由
  workers.py      评分/话题子图，compare 汇总
  tools.py        三个工具：清洗 / 评分统计 / 关键词统计
  rag.py          混合检索（向量 + BM25 + RRF）、索引构建
  streaming.py    LangGraph 事件 → 前端 7 种事件
  hitl.py         审批节点（interrupt）
  persistence.py  AsyncSqliteSaver 生命周期
  main.py         路由、SSE、鉴权、静态挂载
web/index.html    单文件前端（进度/打字机/审批面板）
scripts/          索引、评测、探针（见下表）
data/catalog.json product_id → 品类；build_index 从评论数据生成，业务代码不靠 ID 前缀猜
demo/             演示视频、首屏 GIF 与三张截图
docs/DEVLOG.md    实测原始记录与踩坑
```

评测与探针脚本（都能单独跑，不花或极少花 token）：

| 脚本 | 作用 |
|---|---|
| `evaluate_retrieval` | 检索三栏（同源/非同源/稀有 token）+ MRR |
| `evaluate_dirty` | 脏数据三栏（格式/重复/语义矛盾） |
| `evaluate_protocol` | 协议 14 项（422/409/路由抢占/开流顺序） |
| `evaluate_auth` | 鉴权 11 项（401/放行边界） |
| `evaluate_e2e` | 端到端 5 次取中位数 |
| `probe_graph_startup` / `probe_latency_layers` | 分层计时，零 LLM |
| `probe_streaming_events` | 流式事件形状（FakeListChatModel，零 LLM） |

## 已知限制

- 没有真实用户数据：210 条是合成评论，结论说明的是链路正确，不是业务洞察。
- 鉴权是最小实现：单一 `API_TOKEN`，没有多用户、没有审批权限分级；`thread_id` 本身仍是能力凭证。
- 单机单写者：SQLite 检查点决定了不能水平扩容，要做多实例得换 Postgres saver 或外置状态。
- **本机实例和容器不能同时跑**：两边共用 `data/checkpoints.db`，跨 VM 的文件锁会打架，
  症状是接口 500 加 `sqlite3.OperationalError: disk I/O error`。要么跑 8799，要么跑 8800。
- BM25 用字 bigram：不引分词依赖的代价是同义改写仍靠向量；权重扫描显示 1:1 之外收益消失。
- 混合召回的净增益有限：非同源 MRR +0.0139（2 升 1 降），真正的价值在稀有 token 精确命中。
- 心跳 `ping=15` 未实测触发：链路最长空窗 0.77s，够不到 15 秒，没有观测证据。
- `data/catalog.json` 是快照：评论数据变了要重跑 `build_index.py` 才会更新品类表（表里没有的 ID 退回前缀猜）。
- 工具失败同样只降级不重试：错误回给模型由它决定，没有超时重试或熔断。
- 子图失败只做了降级没做恢复：失败维度记进 state、报告里交代，但兄弟子图不会被取消，那一半 token 已经花掉；没有重试。

## 里程碑

| 时间 | 做了什么 |
|---|---|
| 11-11 ~ 11-16 | 环境与数据 → 最小图 → 检索闭环（含离线评测） |
| 11-17 ~ 11-19 | 三工具与轮次闸 → 编排器 + 子图并行 → 检查点与审批中断 |
| 11-24 | SSE 流式 + 单页前端（真浏览器端到端）→ Docker 部署 |
| 11-26 | 五套评测（含鉴权边界）→ 混合召回（BM25+RRF）、接口鉴权、延迟分层 → 25 秒演示视频 |
| 11-30 | README 与仓库整理 |
| 12-01 | 子图失败降级；工具轮次到顶改「强制出文本」（修悬空 `tool_calls` 的 400）；跨品类不给优劣结论；品类改为读 `data/catalog.json`；工具报错改为回给模型 |

## License

MIT © 2026 李富春
