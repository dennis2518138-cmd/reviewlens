# 开发记录

按天记的，写完就扔这儿。有些结论后来被推翻了，没删，留着看自己当时怎么想的。

## 11-11

装依赖，试 embedding 模型。chromadb 默认那个英文模型下不动，36 KB/s，79 MB 挂了半小时才 40%。
换 BAAI/bge-small-zh-v1.5 的 ONNX 版，21 MB/s，四条文本 11 ms。就它了。

数据是造的。210 条，6 个 SKU，两个品类。当时觉得反正是假的，随手写了个 gold 文件记每条的维度。
后来做评测全靠这个文件，等于误打误撞救了后面的活。

## 11-12

早上还在中转站，晚上切官方。踩了两个。

第一个是 base_url 和模型名得一起换。中转站那个叫 DeepSeek-V4.1-Flash-1017，官方只有 deepseek-flash。
我只改了 base_url，400 了半小时才反应过来。

第二个更烦。with_structured_output 报「Thinking mode does not support this tool_choice」。
翻文档说 deepseek-flash 默认开思考，要在构造的时候传 extra_body={"thinking":{"type":"disabled"}}。
我先试了 .bind()，没用，白多跑一轮。

顺便，那天 shell 里留着 HTTPS_PROXY 但 Clash 关着，httpx 连本地都超时，查了半天以为是代码问题。

## 11-16

chroma 接上了。自定义 embedding function 有个坑：写的时候走 __call__，查的时候走 embed_query。
只实现前者的话，入库存得进去，count 也对，第一次 query 才崩。

检索评测写了 6 组查询，hit@1 和 hit@3 都是 6/6。当时觉得挺行。
（后来发现这 6 个词就是词表里的词，等于自己出题自己答。见 11-26。）

同一批里我顺手试了个型号查询：库里只有 1 条评论写过 HX3216，纯向量的 top3 一条都不沾边，
换成字符串精确匹配，一条就中。更怪的是两个完全无关的查询返回的相似度序列一模一样
（0.501 / 0.491 / 0.490），说明向量在这个量级上已经分辨不出来了。

混合召回就是这天记下的，但当时没做，一直拖到 11-26 才补。

## 11-17

复查数据，发现三个错。

retrieve 取查询词取的是 messages[0]，多轮对话就永远是第一句。改成倒着找最近的 HumanMessage。

脏样本注入用 6 - rating 造矛盾，rating=3 那条算完还是 3，等于没注入。改成按情感直接指定反向评分。

还有索引没去重，10 组重复的白占 topK。加了 seen_texts，入库 200 变 190。

## 11-18

三个工具接上去，跑第一条就出问题：它反复调同一个工具，同一个数字问两遍。
recursion_limit 调到 30 没用，因为一次工具往返就占两步。

改法：tool_rounds 只在真发工具请求时 +1，超过 2 轮直接跳审批。不崩了。
2 这个数是我拍的，没做过对照，先这样。

## 11-19

编排器用 structured output 出 plan。不加限制它会编商品 ID，加了枚举白名单才行。

两个子图并行跑。本来以为能省一半时间，量了一下：并行 8.0s，串行 8.6s，就 0.6s。
因为整条链五六次 LLM 调用里只有两个 judge 能重叠，前后都是串的。
所以简历上不能写"从 45 秒降到 18 秒"这种。能不能写"并行省 0.6 秒"我也犹豫，太寒碜。

审批用 interrupt()。这里有个坑我记到现在：恢复的时候 human_review 整个节点会重跑一遍，
进度条上能看到"等待人工审批 → 撰写报告 → 等待人工审批"。
所以 interrupt 之前的代码不能有副作用，不然一次审批写两次库。

## 11-24

SSE。sse-starlette 的 ServerSentEvent.encode() 只对 data 做 str()，不序列化 JSON。
直接丢 dict 进去会发出 data: {'k': 'v'}，单引号，浏览器 JSON.parse 直接抛。

过滤分两层。token 只认 langgraph_node == agent，一次请求 663 段里只有 277 段是报告，
剩下是 judge 和 compare 的结构化碎片，不放过滤界面上会飘半截 JSON。
进度只认 ev["name"] == node，11 条进度里只有 6 条是真节点。

这块我一开始想用"见过就跳过"去重，后来自己否了：reject 回环时 agent 会真的跑第二遍，
去重会把"正在重写"吞掉。

Docker。上下文 464MB，光 .venv 就 364MB，还是 Windows 的 .pyd，进 Linux 镜像纯属污染。
.dockerignore 写完剩 88KB。基础镜像用 slim，因为 onnxruntime 和 chromadb 只发 glibc 的 wheel。
slim 又缺 libgomp1，不装就 import 报错。

那天还修了这台机的 Docker Desktop。WSL 挂 ext4.vhdx 报 E_ACCESSDENIED，
原因是 Authenticated Users 只有 Modify，补一条 ACE 就好了。
我差点建议 wsl --unregister，因为看那个 vhdx 只有 96MB，以为没东西。
后来发现同目录还有 7.7GB 的 docker_data.vhdx，镜像全在里头。差一点。

## 11-26

补 12 条非同源查询。口语的、比喻的、描述场景的。脚本里加了断言，每条不许出现在自己维度的词表里。
结果 hit@3 12/12，hit@1 10/12，MRR 0.9167。同源那六条还是 6/6，不过这个数现在没什么意义了。

掉出首位的两条没删。"听半集剧就得插线"被"戴一整天追剧"的佩戴类评论抢了第一位，
真讲续航那条排第三。纯向量就这样，语义近邻不等于答案。

脏数据分三栏。语义矛盾那四条规则一条都抓不到，本来就该让下游判断，单列 0/4，不并进召回率。
去重按文本分组算，不按 review_id：-dup 副本排在原件前面时，按 id 对齐会把"删了原件"算成假阳性。
我第一次就是这么误判的，还以为 dedupe 有 bug。

混合召回。chromadb 本地版没有 BM25，自己写了四十行，中文按字 bigram 切。
12 条查询上 MRR 只从 0.9028 到 0.9167，涨得很难看。
但 HX3216 那个查询，纯向量三条全不相关，混合之后排第一；AirPods 也是第三变第一。
权重试了几组，只有 1:1 有用，0.7 和 2:1 都退回基线。

视频返工一次。为了让旁白塞进时间窗口，我把语速提到 +32%，出来人声发尖、断句是碎的。
后来把文案删短，语速回到 0，正常了。这算我一开始就想错了。

## 11-30

README 砍到 207 行。原来那 280 行笔记搬到 docs 下面，就是这份。
首屏换 9 秒 GIF，加了 LICENSE，仓库描述和 topics 也填了。

顺手把 probe 里写死的本机缓存路径改成 tempfile.mkdtemp。别人 clone 下去跑，不该依赖我的目录结构。
