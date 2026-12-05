# policy_rag_revoker 技术契约与架构规范（SPEC）

## 1. 系统定位与模块依赖拓扑

本服务面向金融合规制度检索与审计场景，核心业务对象为**金融合规多轮追问与制度条文生效/废止版本链**，核心输出为**零引用废止条文的合规检索答案与逐句证据核验报告**。

7 个业务子包按严格有向无环图（DAG）分层组织，跨模块只允许导入公开门面（`__init__`、`contracts`、`service`），禁止穿透私有算法文件：

1. **M1 `regulation_sectioner`** -> 仅依赖 `core`
2. **M2 `multiturn_state_tracker`** -> 仅依赖 `core`
3. **M3 `repeal_chain_propagator`** -> 依赖 `core`、`regulation_sectioner.contracts`
4. **M4 `effective_date_gate`** -> 依赖 `core`、`repeal_chain_propagator.{contracts,service}`
5. **M5 `clause_hybrid_retriever`** -> 依赖 `core`、`effective_date_gate.{contracts,service}`、`repeal_chain_propagator.service`
6. **M6 `sentence_citation_check`** -> 依赖 `core`、`clause_hybrid_retriever.contracts`、`effective_date_gate.{contracts,service}`、`repeal_chain_propagator.service`
7. **M7 `compliance_qa_ledger`** -> 协调 M1..M6 的 `contracts` 与 `service`

## 2. HTTP JSON API 契约

服务监听端口默认 `8000`（`compose.yaml` 映射 `${PORT:-18220}:8000`），所有端点返回 `application/json; charset=utf-8`：

| Method | Path | 说明 | 状态码 |
| --- | --- | --- | --- |
| `GET` | `/healthz` | 健康探针，返回 WAL 日志模式、当前 `epoch_id` 与 `policy_hash` | `200` |
| `GET` | `/routes` | 返回所有可用 JSON API 路由目录 | `200` |
| `POST` | `/api/rules/publish` | 解析制度条文、验证 Unicode 偏移、可选拦截窗口重叠并写入 WAL | `201` / `400` / `409` |
| `POST` | `/api/rules/repeal` | 校验废止链无环、原子更新条文失效时间、轮转 `policy_hash` 并传播至台账 | `200` / `400` / `409` |
| `POST` | `/api/ask` | 执行多轮上下文解析、现行条文混合检索、逐句核验与台账留痕 | `200` / `400` |
| `GET` | `/api/ledger` | 查询合规问答回执（支持 `session_id` 与 `limit` 参数）与谱系完整性审计摘要 | `200` |

## 3. CLI 子命令规范

入口命令：`PYTHONPATH=src python3 -m policy_rag_revoker.cli [--db PATH] [--config PATH] <subcommand>`

- `demo`：运行银行/券商合规制度发布、多轮追问、废止传播及废止后零旧规引用复查，输出 JSON。
- `degraded`：运行 5 类边界与异常守卫（全角偏移、循环废止、废止零点边界、重叠生效窗口、OOD 拒答），输出 JSON。
- `publish-rule`：发布单份合规制度并入库。
- `repeal`：登记制度全量废止（`REPEALS` / `SUPERSEDES`）或单条修订（`PARTIAL_AMENDS`）。
- `ask`：提交多轮会话中的单次合规查询并输出逐句证据报告。
- `ledger`：导出问答台账条目与完整性校验摘要。

## 4. SQLite WAL 数据表与失效传播语义

数据库强制启用 `PRAGMA journal_mode=WAL`、`PRAGMA foreign_keys=ON` 与 `PRAGMA busy_timeout=5000`：

- `regulations`：制度主表，记录 `rule_id`、`rule_family`、`effective_from`、`repealed_at`、`status`、`raw_text` 与 `content_sha256`。
- `clauses`：条文子句表，保存原文切片 `exact_text`、NFKC 检索文本 `normalized_text` 与精确字符区间 `[char_start, char_end)`。
- `repeal_edges`：制度废止与修订有向边表，入库前必须通过三色 DFS 环路检测。
- `policy_epochs`：策略图谱哈希历史表，每次发布或废止均基于排序后的规则/条文/废止边重新计算 SHA-256 `policy_hash`。
- `sessions` / `session_turns`：多轮对话槽位与滑动历史窗口表。
- `qa_ledger` / `ledger_citations`：合规问答回执、逐句引用明细、SHA-256 完整性校验与 `stale_after_repeal` 标记。
- `invalidation_events`：废止事件传播日志，记录受影响条文数与受影响历史回执数。

## 5. 时间窗口与拒答核心不变量

1. **半开生效区间**：条文在查询时间 `T` 有效当且仅当 `effective_from <= T` 且（`repealed_at is None` 或 `T < repealed_at`）；`T == repealed_at` 必须被判定为 `EXPIRED_AT_BOUNDARY`。
2. **缓存即时失效**：M4 与 M5 的所有内存缓存键均绑定当前 `policy_hash`；废止事件触发哈希轮转后，旧缓存命中自动失效并被清理。
3. **零废止引用**：M6 在输出前再次核验每一句引用的 `clause_id` 是否全部处于 M4 返回的现行集合中；一旦检测到非现行条文引用，立即拦截输出并置 `abstained=true`。
4. **校准拒答**：当检索最高融合分、逐句支撑比例或温度缩放校准置信度低于配置阈值时，系统明确拒答而非编造合规结论。
