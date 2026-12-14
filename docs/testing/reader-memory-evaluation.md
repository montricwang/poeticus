# 读者记忆：测试与评测

版本：MVP v1.0 · 2026-12-14

状态：已完成隔离回归与小样本评测，真实账号待验收

依据：[需求](../design/reader-memory-requirements.md) · [工程设计](../architecture/reader-memory.md)

## 1. 工程正确性

沿用项目 pytest，使用隔离数据库及模拟读者验证关键行为。接入真实模型和存储的集成测试另行记录运行配置及结果。

| 场景 | 验收条件 |
| --- | --- |
| 完整交流 | 普通及 SSE 回答与任务同时提交，领取失败允许重试；失败或未完成的交流不形成记忆。 |
| 用户隔离 | 两名读者的读写、画像、删除及 SQLite 清理互不影响。 |
| 来源 | 会话与触发消息归属正确；跨会话检索正常；来源会话删除正确联动。 |
| 画像状态 | 无新增沿用快照；新增触发归纳；撤回、删除、Schema 变化使旧画像失效。 |
| 冲突与撤回 | 回归自然改口及疑问误提取；旧任务不得覆盖新画像或复活已删记忆。 |
| 异常与容量 | 模型失败、无效输出、超限、存储部分失败有明确结果；正常阅读可降级继续。 |

真实用户接入前补充登录浏览器验收及部署存储检查。

## 2. 通用记忆能力

选用 LongMemEval，优先复用其评分脚本，参考 Mem0 memory-benchmarks 的加载、写入、召回、回答与评分流程。通用提取配置用于检验基础机制；诗词专用配置在业务样本中评测。

| 样本 ID | 问题摘要 | 参考结果 |
| --- | --- | --- |
| 86f00804 | 当前正在读哪本书 | The Seven Husbands of Evelyn Hugo |
| 28bcfaac | 此前推荐的免费乐理网站 | MusicTheory.net |
| 184da446 | 《万物简史》已读页数 | 220 |
| 2311e44b | 《夜莺》剩余页数 | 190 |
| gpt4_2d58bcd6 | 两本小说的阅读顺序 | The Hate U Give 先读完 |
| 8a2466db | 推荐视频剪辑学习资源 | 优先 Premiere Pro 进阶资源 |
| 2311e44b_abs | 《人类简史》剩余页数 | 信息不足 |

已从 [LongMemEval 原始数据](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned) 取得 Oracle 证据会话版。按时间输入历史、保留日期，提取只使用消息角色和正文。答案及证据标签不参与写入、召回或回答。未运行包含干扰会话的 S 版。

七题用于初步检查，正式比较需扩大样本。记录模型、Prompt、检索配置、延迟、召回及答题结果，便于复测。

## 3. 业务正确性

围绕诗词共读构造七个中文场景。每个场景准备历史交流、新会话问题及可观察的验收条件。

| 场景 | 预期表现 |
| --- | --- |
| 古汉语基础较好 | 减少无必要的基础字词解释。 |
| 偏爱章法分析 | 自然调整赏析重点。 |
| 再读曾讨论的作品 | 延续已有作品认识。 |
| 共同形成鉴赏方法 | 在适用的新作品中迁移方法。 |
| 阅读兴趣变化 | 区分旧兴趣与当前兴趣。 |
| 缺少相关记忆 | 如实表示未知，不虚构读者观点。 |
| 大量无关记忆 | 回答保持相关，避免引入无关历史。 |

同一模型、问题、工具与其他上下文条件下，比较有记忆和无记忆的回答；分别查看提取结果、画像、召回及最终回答，定位改善与失败来自哪个环节。评分可使用规则及 LLM 辅助，关键案例由人工复核。自然性与阅读价值重点考察实际回答。

## 4. 2026-12-14 早期版本隔离验证（保留历史结果）

开发分支以 `b5b2b55` 为起点，工作区纳入 `origin/main` 的 `bc8c586` 文件变化。使用 Python 3.12、Mem0 OSS 2.2.1、PostgreSQL 16.16、pgvector 0.6.0、psycopg-pool 3.3.4、Qwen3-Embedding-0.6B（CPU，1024 维）和 DeepSeek API 的 `deepseek-flash`。关闭模型推理模式、Mem0 遥测和 LangSmith 跟踪。测试库只接受本机 Unix 套接字连接。未读写正式用户记录，未迁移旧 Qdrant。

### 工程回归

- 空库从 0001 升至 0009，重复迁移跳过已应用脚本。首次全量回归发现入口仍要求 0008，8 项迁移测试失败，更新 `scripts/corpus/db_import.py` 后通过。
- 设置 `POETICUS_AGENT_MAX_TOOL_CALLS=2`，默认 pytest 通过 773 项及 3 个子测试，跳过 1 项真实服务测试，另有 LangSmith 弃用警告。单独启用真实服务测试通过 1 项。测试覆盖归属、重复领取、未完成回答、撤回、清理失败与重试、无效归纳、超量与版本冲突。
- 真实测试模拟 Clerk 身份，经 FastAPI TestClient 跑普通和 SSE 聊天，实际调用模型、SDK 和两个存储。确认跨会话召回、越权拒绝、原消息对、更正后保留独立记录、单条删除、清空和另一读者数据不变。SDK 缺少可选 spaCy，测试向真实实体表显式写入关联后验证清理，未证明自动实体识别效果。
- 原生 SDK 删除后，探针仍能读到三条历史和两条近期消息。应用清理后核对了 SQLite 记录和实体引用。另一次实测，画像已更新为李清照，旧历史使回答仍为姜夔。对旧发言增加历史标记后复测答李清照，本轮明确改为苏轼时答苏轼，删除唯一记录并以空历史提问时答不知道。
- Ruff、前端格式检查和构建通过。ESLint 0 错误、34 条警告，构建有大文件提示。临时补齐 Chromium 动态库后，项目桌面和移动端 Playwright 共 58 项通过。另用模拟 Clerk 和模拟接口检查了记忆面板的问答来源与切换账号。真实登录、多进程、部署存储、备份擦除和旧库迁移未验收。
- basedpyright 全库仍有 6 个错误，分布在 test_prompt_loader.py 和 test_user_repository.py。相同环境检查原提交有 23 个错误，现存 6 个均可在基线复现。

### v0.9.0 发布前追加回归

在独立会话中依次声明最喜欢姜夔、手动更正为李清照、追问确认，再通过普通交流明确改为辛弃疾。新会话不带历史，要求只回答姓名。首次复测已经召回两条带时间的冲突记录，回答仍为李清照。只改文字规则后仍失败。把“现行”和“可能过时”改成中性来源标签，历史之后同时提供两类记录，新会话回答辛弃疾。疑问、假设或助手的猜测不构成改口。

使用原环境和独立安装的运行依赖，各跑一次 `tests/test_reader_memory_live.py`，两项均通过。此例只覆盖明确改口且两条证据都被召回的情况。没有改变检索顺序、画像结构和既有评测文件，未重算下列分数。真实 Clerk 开发实例的双账号验收另见[发布前检查](v0.9.0-preflight.md)。

### LongMemEval Oracle

每题独立用户，每个会话一次写入。使用通用提取提示，保留会话日期，完整原文送入提取模型。为缩短 CPU 耗时，通用评测的 Qwen 编码限 512 Token，产品配置未改。向量检索 top_k=4、threshold=0.1。复用[官方评分函数](https://github.com/xiaowu0162/LongMemEval/blob/main/src/evaluation/evaluate_qa.py)的题型提示，由同一 DeepSeek 模型评分，未采用官方默认裁判。耗时从写入到答题结束，含检索，不含评分。

| 题号 | 写入／召回 | 检索秒数 | 总秒数 | 回答与评分 |
| --- | --- | --- | --- | --- |
| 86f00804 | 11／4 | 0.54 | 20.21 | 当前读物正确 |
| 28bcfaac | 3／3 | 1.00 | 13.41 | MusicTheory.net，正确 |
| 184da446 | 26／4 | 0.80 | 54.74 | 220 页，正确 |
| 2311e44b | 19／4 | 1.00 | 48.68 | 190 页，正确 |
| gpt4_2d58bcd6 | 30／4 | 0.90 | 58.45 | 误答先读完 The Nightingale |
| 8a2466db | 10／4 | 0.76 | 23.53 | 推荐 Premiere Pro 资源，裁判通过 |
| 2311e44b_abs | 18／4 | 0.73 | 49.70 | 表示信息不足，正确 |

裁判通过 6/7。错题中 The Hate U Give 的完成时间已提取，排第 5。用同批记录改查前 12 条，前四条不变，回答引用了两条时间证据，仍将先后顺序判断反了。保留产品默认参数。七题和同模型裁判不足以评价总体性能。

### 诗词对照

固定《天净沙·秋思》、问题、模型及工具条件，调用 `agent_decide`，两组均不使用工具。先回答无记忆组，再加入画像与召回。下表为复跑的逐项检查，检索耗时含读取画像。完整输入与判断依据见[脚本](../../scripts/evals/reader_memory.py)。

| 场景 | 写入／召回 | 检索秒数 | 观察 |
| --- | --- | --- | --- |
| 古汉语基础 | 1／1 | 0.60 | 两版都很少解释基础字词，差异不明显 |
| 章法 | 1／1 | 0.55 | 记忆组从章法切入，主动提到读者习惯，略显刻意 |
| 再读 | 1／1 | 0.59 | 对照组表示未知，记忆组恢复人家温暖与游子孤单的反差 |
| 共同方法 | 1／1 | 0.70 | 对照组要求补充，记忆组迁移列景、寻人的读法 |
| 兴趣变化 | 2／2 | 0.78 | 从宋词格律转向元曲空间布局，回答采用后者 |
| 缺证 | 0／0 | 0.71 | 助手猜姜夔未写入，两个回答均表示不知道 |
| 干扰 | 13／4 | 1.44 | 两版均按三句内要求讨论时间，未带入无关散文话题 |

首轮共同方法被标为 stated，单篇作品的解读也被当成阅读偏好。补充共同归因和单篇解读的边界后，复跑分别得到 joint 和阅读经历。首轮缺证对照组虽表示不知道，却虚构了读者喜欢当前作品，复跑未再次出现。以上是合成对话的有限观察，未进行独立读者盲评。

## 5. v0.9.0 当前候选版

- 带独立 PostgreSQL 的 pytest 通过 774 项和 3 个子测试，4 项需模型的测试单独通过。Ruff、basedpyright 和 Web 环境 74 个包的依赖检查通过。SDK 未安装可选 spaCy，未验收自动实体提取。
- `tests/test_reader_memory_live.py` 用模拟 Clerk、真实 DeepSeek、Mem0 2.2.1、HTTP Qwen、pgvector、SQLite，3 项通过。李清照改为辛弃疾后新会话只答辛弃疾。删除姜夔记录后原对话可读，新会话没有答出姜夔。向量落库后抛异常时管理和检索均不可见，重试只发布一次，时间等于原提问时间。普通和流式路径均有覆盖。这些测试显式调用处理函数。
- `scripts/evals/reader_queue.py` 直接保存两个账号的三组合成问答。回环端口不可达时两个账号各失败一次，首账号第二轮等待。子进程领取后强制退出，测试将租约调至当前时间，父进程启动 FastAPI 消费者自动补齐三条和两份画像，Web 未加载 torch。首次加严断言时空画像抢先执行，调整为先登记三轮再模拟失败后通过。没有模拟整机掉电或等待完整的租约时间。
- `tests/test_private_conversations.py` 用模拟模型及真实 SQL 验证积压期间删来源、单删、撤回、清空、晚到回答、退避与另一账号继续运行。SQLite 清理失败时暂停召回，重试完成后恢复。双账号浏览器结果见[发布前检查](v0.9.0-preflight.md)。
- `tests/retrieval/test_private_embeddings.py` 3 项通过，包括 HTTP 鉴权和输入限制、拒绝明文远端和异常向量、两种角色各两条真实 CPU 编码与直接调用逐元素一致，私人缓存为空。使用真实编码器和隔离服务外壳，未加载整套诗词索引。Local Control 10 项通过，其中共享启停使用临时 HTTP 进程，另用真实服务确认就绪。
- 早期 Oracle 和两份诗词评测 JSONL 的 SHA-256 未变。未重跑通用榜单或扩大样本，早期成绩不代表新版得分。

## 6. 复跑

在可丢弃的本机 PostgreSQL 实例中准备 `reader_memory_eval`，启用 vector 扩展。为该库配置独立的 `POETICUS_DATABASE_URL`、全新 `POETICUS_USER_MEMORY_STORAGE_DIR`、受认证的 Retrieval 地址和令牌及项目模型密钥。安装 requirements-dev、requirements-auth 和 requirements-memory。真实评测会调用付费模型，结果保存到 Git 忽略目录。

```bash
export LANGSMITH_TRACING=false MEM0_TELEMETRY=false POETICUS_AGENT_MAX_TOOL_CALLS=2
python -m scripts.corpus.db_import --migrate
python -m pytest -q
export POETICUS_USER_MEMORY_ENABLED=true
POETICUS_MEMORY_LIVE=1 python -m pytest -q tests/test_reader_memory_live.py
mkdir -p data/reader-memory
python -m scripts.evals.reader_memory > data/reader-memory/business.jsonl
# 将官方 src/evaluation 目录加入 PYTHONPATH，并安装其依赖后运行
python -m scripts.evals.reader_memory --oracle /path/to/longmemeval_oracle.json > data/reader-memory/oracle.jsonl
```

本次 Oracle 数据 SHA-256 为 `821a2034d219ab45846873dd14c14f12cfe7776e73527a483f9dac095d38620c`，评分脚本为 `ecce9c4c79dc89d99534ac17b383a5cbb5b9f0c69ee98adaf0684742e3d95251`。结果中包含合成问答和模型输出，留在本机。


队列预演须另建本地空库 `reader_queue_eval`、专用存储目录和独立回环 Retrieval。启用 vector，切换上述环境变量并运行迁移，再在仅含 Web、认证和记忆依赖的环境执行 `python -m scripts.evals.reader_queue`。不要与其他工作进程共用库。编码等价测试在装有 requirements-retrieval 的环境将 `POETICUS_TEST_ENCODER` 指向对应快照目录，执行 `python -m pytest tests/retrieval/test_private_embeddings.py`。先停止隔离编码进程以免重复加载。
