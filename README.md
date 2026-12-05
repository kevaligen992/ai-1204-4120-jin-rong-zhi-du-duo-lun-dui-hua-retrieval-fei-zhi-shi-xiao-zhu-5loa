> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# policy_rag_revoker

金融合规制度多轮对话检索、废止条款即时失效传播与逐句引用核验服务（纯 Python 3.11 标准库后端，CLI + HTTP JSON API）。

## 核心能力

- **Unicode 精确条文切分（M1 `regulation_sectioner`）**：解析中英文合规制度条、款、项，建立 NFKC 检索归一化文本的同时严格保留原文 `[char_start, char_end)` 字符偏移。
- **多轮追问状态追踪（M2 `multiturn_state_tracker`）**：跨轮次继承业务线、监管辖区、查询生效日期与主题锚点，解析省略式追问并在显式切换时覆盖槽位。
- **废止链有向图传播（M3 `repeal_chain_propagator`）**：基于 SQLite WAL 持久化制度废止/替代/部分修订有向边，前置三色 DFS 环路拦截并滚动计算全库 `policy_hash` 驱动缓存失效。
- **半开生效窗口门控（M4 `effective_date_gate`）**：按 `[effective_from, repealed_at)` 判定条文活性，废止日零点精确剔除，同时检测同家族同条文的重叠修订窗口。
- **异构分数校准与 RRF 混合检索（M5 `clause_hybrid_retriever`）**：融合 BM25 与 96 维金融合规概念稠密向量余弦相似度，经 z-score + sigmoid 通道校准和倒数排名融合（RRF）排序，严格排除已废止条款。
- **逐句引用核验与校准拒答门控（M6 `sentence_citation_check`）**：逐句验证答案与现行条文的词法/数值支撑度，强制零废止引用，并对超域（OOD）或低置信度查询执行温度缩放校准拒答。
- **合规问答与废止谱系审计台账（M7 `compliance_qa_ledger`）**：将废止事件跨模块传播至门控、检索、核验与台账层，自动标记受影响的历史问答回执并校验 SHA-256 摘要完整性。

## 快速开始

### 1. 运行完整单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. 运行 CLI 演示与异常退化验证

```bash
# 正常银行/券商合规多轮检索 + 废止传播演示
PYTHONPATH=src python3 -m policy_rag_revoker.cli demo

# 异常与边界门控验证（环路废止 / 重叠窗口 / 废止边界零点 / OOD 拒答 / 全角偏移）
PYTHONPATH=src python3 -m policy_rag_revoker.cli degraded
```

### 3. 启动 HTTP JSON API 服务

```bash
PYTHONPATH=src python3 -m policy_rag_revoker.api --host 0.0.0.0 --port 8000
```

或通过 Docker Compose 启动（默认宿主机映射端口 `18220`）：

```bash
docker compose up --build
curl http://127.0.0.1:18220/healthz
curl http://127.0.0.1:18220/routes
```

## 目录结构

- `src/policy_rag_revoker/core/`：SQLite WAL 引擎、原子 JSON 持久化与领域异常
- `src/policy_rag_revoker/{7 个独立业务子包}/`：契约（`contracts.py`）、核心算法与服务门面（`service.py`）
- `src/policy_rag_revoker/cli.py`：命令行工具（`demo` / `degraded` / `publish-rule` / `repeal` / `ask` / `ledger`）
- `src/policy_rag_revoker/api.py`：纯标准库 `ThreadingHTTPServer` JSON API
- `configs/compliance_rag.json`：检索、校准、拒答阈值与 WAL 存储配置
- `sample_data/`：银行/券商合规制度样例、废止修订链样例与退化边界样例
- `docs/SPEC.md`：接口契约、存储表结构与模块依赖拓扑说明
- `docs/DEPTH.md`：功能模块清单与工程陷阱登记
- `tests/`：7 个模块独立单测套件 + 端到端集成测试
