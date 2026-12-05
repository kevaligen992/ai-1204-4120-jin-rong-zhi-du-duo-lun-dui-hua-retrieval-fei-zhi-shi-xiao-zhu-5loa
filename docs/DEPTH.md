# policy_rag_revoker 工程深度与陷阱登记（DEPTH）

- 项目名称：`policy_rag_revoker`（金融合规制度多轮对话检索、废止条款即时失效传播与逐句引用核验服务）
- 领域：AI/ML - 搜索与推荐
- 运行形态：纯 Python 3.11 标准库后端（CLI + HTTP JSON API，零第三方依赖）
- 持久化引擎：SQLite WAL + 原子 JSON 清单持久化

## 功能模块

| 编号 | 模块名 | 核心职责 | 核心源码文件 | 独立测试 |
| --- | --- | --- | --- | --- |
| M1 | `regulation_sectioner` | 金融合规制度条文切分与精确 Unicode 字符偏移保留 | `src/policy_rag_revoker/regulation_sectioner/contracts.py` `src/policy_rag_revoker/regulation_sectioner/article_span_parser.py` `src/policy_rag_revoker/regulation_sectioner/service.py` | `tests/test_regulation_sectioner.py` |
| M2 | `multiturn_state_tracker` | 多轮合规追问业务线/辖区/查询日期继承与省略改写 | `src/policy_rag_revoker/multiturn_state_tracker/contracts.py` `src/policy_rag_revoker/multiturn_state_tracker/context_carryover.py` `src/policy_rag_revoker/multiturn_state_tracker/service.py` | `tests/test_multiturn_state_tracker.py` |
| M3 | `repeal_chain_propagator` | 制度废止/修订有向图环路拦截与全库策略哈希轮转 | `src/policy_rag_revoker/repeal_chain_propagator/contracts.py` `src/policy_rag_revoker/repeal_chain_propagator/repeal_graph_engine.py` `src/policy_rag_revoker/repeal_chain_propagator/service.py` | `tests/test_repeal_chain_propagator.py` |
| M4 | `effective_date_gate` | 半开生效区间判定、废止零点剔除与修订重叠窗口检测 | `src/policy_rag_revoker/effective_date_gate/contracts.py` `src/policy_rag_revoker/effective_date_gate/temporal_interval_gate.py` `src/policy_rag_revoker/effective_date_gate/service.py` | `tests/test_effective_date_gate.py` |
| M5 | `clause_hybrid_retriever` | BM25 + 稠密语义通道分数校准与 RRF 混合检索 | `src/policy_rag_revoker/clause_hybrid_retriever/contracts.py` `src/policy_rag_revoker/clause_hybrid_retriever/hybrid_rrf_ranker.py` `src/policy_rag_revoker/clause_hybrid_retriever/service.py` | `tests/test_clause_hybrid_retriever.py` |
| M6 | `sentence_citation_check` | 逐句证据支撑度核验、零废止引用拦截与 OOD 校准拒答 | `src/policy_rag_revoker/sentence_citation_check/contracts.py` `src/policy_rag_revoker/sentence_citation_check/grounding_verifier.py` `src/policy_rag_revoker/sentence_citation_check/service.py` | `tests/test_sentence_citation_check.py` |
| M7 | `compliance_qa_ledger` | SQLite WAL 合规问答台账、跨模块废止传播与回执完整性审计 | `src/policy_rag_revoker/compliance_qa_ledger/contracts.py` `src/policy_rag_revoker/compliance_qa_ledger/lineage_orchestrator.py` `src/policy_rag_revoker/compliance_qa_ledger/service.py` | `tests/test_compliance_qa_ledger.py` |

## 深度与陷阱登记

| 陷阱编号 | 所属类别 | 问题场景与处理机制 | 处理位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| TRAP-20 | 图环路与递归溢出 | 废止链写入前通过三色 DFS 检测 `A->B->A` 环路与自引用，拒绝提交并回滚事务 | `src/policy_rag_revoker/repeal_chain_propagator/repeal_graph_engine.py:27` `src/policy_rag_revoker/repeal_chain_propagator/repeal_graph_engine.py:63` | `tests/test_repeal_chain_propagator.py::TestRepealChainPropagator::test_trap20_rejects_cyclic_repeal_chain_a_to_b_to_a` |
| TRAP-23 | 半开时间边界误差 | 采用半开区间 `[effective_from, repealed_at)` 评估活性，精确命中 `repealed_at` 边界时返回 `EXPIRED_AT_BOUNDARY` 并剔除 | `src/policy_rag_revoker/effective_date_gate/temporal_interval_gate.py:27` | `tests/test_effective_date_gate.py::TestEffectiveDateGate::test_trap23_half_open_boundary_includes_start_and_excludes_exact_repeal_ts` |
| TRAP-25 | 重叠修订时间窗口 | 按 `(rule_family, article_no, product_line, jurisdiction)` 扫描半开交集，识别并阻断同条文多版本并行重叠生效窗口 | `src/policy_rag_revoker/effective_date_gate/temporal_interval_gate.py:138` | `tests/test_effective_date_gate.py::TestEffectiveDateGate::test_trap25_detects_overlapping_amendment_windows_in_same_family_article` |
| TRAP-44 | 超域/无依据拒答校准 | 结合检索融合分、逐句支撑比例与温度缩放逻辑校准输出置信度，对 OOD 问题与无依据句子触发明确拒答 | `src/policy_rag_revoker/sentence_citation_check/grounding_verifier.py:115` | `tests/test_sentence_citation_check.py::TestSentenceCitationCheck::test_trap44_refuses_ood_ungrounded_question_with_calibrated_confidence` |
| TRAP-45 | Unicode 归一化偏移错位 | 在原始字符串上定位条文 `[char_start, char_end)`，仅派生独立 `normalized_text` 供匹配，确保全角数字与符号文本切片零偏移 | `src/policy_rag_revoker/regulation_sectioner/article_span_parser.py:152` | `tests/test_regulation_sectioner.py::TestRegulationSectioner::test_trap45_preserves_exact_unicode_offsets_with_fullwidth_and_symbols` |
| TRAP-50 | 异构检索通道分数校准与融合 | 对无界 BM25 与稠密余弦通道分别实施 z-score + sigmoid `[0, 1]` 校准，并与加权 RRF 融合排序，避免单通道尺度吞没 | `src/policy_rag_revoker/clause_hybrid_retriever/hybrid_rrf_ranker.py:134` `src/policy_rag_revoker/clause_hybrid_retriever/hybrid_rrf_ranker.py:187` | `tests/test_clause_hybrid_retriever.py::TestClauseHybridRetriever::test_trap50_calibrated_bm25_and_dense_scores_are_bounded_and_rrf_fused` |
| TRAP-54 | 策略图谱变更缓存脏读失效 | 基于排序后的制度、条文与废止边生成 SHA-256 `policy_hash` 并绑定至 M4/M5 缓存键，废止提交后即时淘汰旧纪元缓存 | `src/policy_rag_revoker/repeal_chain_propagator/repeal_graph_engine.py:109` `src/policy_rag_revoker/clause_hybrid_retriever/service.py:39` | `tests/test_repeal_chain_propagator.py::TestRepealChainPropagator::test_trap54_policy_hash_rotates_and_invalidates_stale_cache_probe` `tests/test_clause_hybrid_retriever.py::TestClauseHybridRetriever::test_trap54_repeal_immediately_invalidates_retriever_cache_and_drops_old_clauses` |
