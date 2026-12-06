# 架构与核心设计 · nuclear_maint_rag · 核电常规岛检修规程对话检索与辐射区权限失效系统

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：多轮核电设备指代消解、前置 Deny-First 辐射区 ACL 裁剪、UTC 半开作业包修订窗过滤、BM25+稠密投影 RRF 融合与稳定 Softmax、NFKC 字符偏移精确溯源与温度校准 OOD 拒识、SQLite WAL 乐观锁版本台账与跨模块 `config_hash` 缓存失效。
- **业务场景**：核电常规岛检修工程师与大修值班主管在冷停堆/换料大修期间检索现行有效工艺规程，防止承包商越权访问红区文档及误用已作废作业包。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `island_query_resolver` | 多轮阀门/主泵指代消解与停堆工况分类 | `src/nuclear_maint_rag/island_query_resolver/contracts.py` `src/nuclear_maint_rag/island_query_resolver/coref_engine.py` `src/nuclear_maint_rag/island_query_resolver/service.py` | `tests/test_island_query_resolver.py` |
| `radzone_acl_pruner` | 检索前辐射区 Deny-First 权限裁剪与版本缓存 | `src/nuclear_maint_rag/radzone_acl_pruner/contracts.py` `src/nuclear_maint_rag/radzone_acl_pruner/zone_lattice.py` `src/nuclear_maint_rag/radzone_acl_pruner/service.py` | `tests/test_radzone_acl_pruner.py` |
| `workpack_rev_filter` | 作业包 UTC 半开生效窗过滤与修订重叠诊断 | `src/nuclear_maint_rag/workpack_rev_filter/contracts.py` `src/nuclear_maint_rag/workpack_rev_filter/lifecycle_window.py` `src/nuclear_maint_rag/workpack_rev_filter/service.py` | `tests/test_workpack_rev_filter.py` |
| `reactor_hybrid_search` | BM25+稠密投影 RRF 融合、IPS 纠偏与稳定 Softmax | `src/nuclear_maint_rag/reactor_hybrid_search/contracts.py` `src/nuclear_maint_rag/reactor_hybrid_search/dual_retriever.py` `src/nuclear_maint_rag/reactor_hybrid_search/service.py` | `tests/test_reactor_hybrid_search.py` |
| `step_ground_verify` | NFKC 多字节字符偏移溯源与温度校准 OOD 拒识 | `src/nuclear_maint_rag/step_ground_verify/contracts.py` `src/nuclear_maint_rag/step_ground_verify/span_calibrator.py` `src/nuclear_maint_rag/step_ground_verify/service.py` | `tests/test_step_ground_verify.py` |
| `answer_scope_arbiter` | 目标设备口径裁定、停堆工况门禁与同系统安全提示隔离 | `src/nuclear_maint_rag/answer_scope_arbiter/contracts.py` `src/nuclear_maint_rag/answer_scope_arbiter/arbiter.py` `src/nuclear_maint_rag/answer_scope_arbiter/phase_guard.py` | `tests/test_answer_scope_arbiter.py` |
| `nuke_doc_versioner` | SQLite WAL 乐观锁版本发布回滚与原子快照 | `src/nuclear_maint_rag/nuke_doc_versioner/contracts.py` `src/nuclear_maint_rag/nuke_doc_versioner/revision_ledger.py` `src/nuclear_maint_rag/nuke_doc_versioner/service.py` | `tests/test_nuke_doc_versioner.py` |
| `maint_rag_audit` | 溯源检修答复单合成与 SQLite WAL 审计落盘 | `src/nuclear_maint_rag/maint_rag_audit/contracts.py` `src/nuclear_maint_rag/maint_rag_audit/report_builder.py` `src/nuclear_maint_rag/maint_rag_audit/service.py` | `tests/test_maint_rag_audit.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | `radzone_acl_pruner`：承包商同时命中临时 ALLOW 与红区 DENY 规则：显式 `DENY > ALLOW > DEFAULT_DENY` 优先级格，规则乱序结果不变且审计被覆盖规则 | `src/nuclear_maint_rag/radzone_acl_pruner/zone_lattice.py:48` | `tests/test_radzone_acl_pruner.py::TestRadzoneAclPruner::test_deny_overrides_allow_regardless_of_rule_order` |
| INV-02 | `workpack_rev_filter`：`+08:00` 与 `Z` 混用且相邻/重叠作业包修订窗同时存在：统一解析至 UTC 并采用半开区间 `[from, until)`，检测同族活跃修订重叠并给出冲突诊断 | `src/nuclear_maint_rag/workpack_rev_filter/lifecycle_window.py:98` | `tests/test_workpack_rev_filter.py::TestWorkpackRevFilter::test_half_open_utc_boundary_and_timezone_normalization` |
| INV-03 | `nuke_doc_versioner`：并发发布辐射区 ACL 或废止作业包时陈旧请求后到达：SQLite WAL 下使用 `BEGIN IMMEDIATE` 校验 `expected_version`，陈旧提交抛出 `StaleRevisionError` | `src/nuclear_maint_rag/nuke_doc_versioner/revision_ledger.py:162` | `tests/test_nuke_doc_versioner.py::TestNukeDocVersioner::test_optimistic_lock_rejects_stale_expected_version` |
| INV-04 | `reactor_hybrid_search`：极端放大融合 Logits（如 `±500`）送入 Softmax：最大值平移 `exp(x - max(x))` 与下溢保护，60 位 `Decimal` 参考误差 `<1e-9` | `src/nuclear_maint_rag/reactor_hybrid_search/dual_retriever.py:32` | `tests/test_reactor_hybrid_search.py::TestReactorHybridSearch::test_extreme_logits_stable_softmax_against_decimal_oracle` |
| INV-05 | `step_ground_verify`：食堂菜单等域外查询或极高自信未校准 Logits 被误放行：温度缩放校准降低 ECE，结合词汇重叠与校准支持度门限触发 `ABSTAIN_OOD` 拒识 | `src/nuclear_maint_rag/step_ground_verify/span_calibrator.py:145` | `tests/test_step_ground_verify.py::TestStepGroundVerify::test_ood_query_triggers_explicit_abstention` |
| INV-06 | `step_ground_verify`：含 `℃`、`①`、全角数字及警示符号的规程经 NFKC 归一后切片错位：逐码点构造归一字符到原始 `[raw_start, raw_end)` 的映射表保证原串切片逐字吻合 | `src/nuclear_maint_rag/step_ground_verify/span_calibrator.py:13` | `tests/test_step_ground_verify.py::TestStepGroundVerify::test_multibyte_cjk_and_nfkc_symbol_offset_fidelity` |
| INV-07 | `reactor_hybrid_search`：BM25（`0..20`）与余弦相似度（`-1..1`）量纲悬殊且首屏存在位置偏置：采用尺度无关 RRF 秩融合 `1/(rrf_k+rank)` 与 IPS 逆倾向加权纠偏 | `src/nuclear_maint_rag/reactor_hybrid_search/dual_retriever.py:130` | `tests/test_reactor_hybrid_search.py::TestReactorHybridSearch::test_rrf_invariance_to_linear_channel_score_scaling` |
| INV-08 | `radzone_acl_pruner`：上游发布作废作业包或更新超参后下游仍返回陈旧缓存：`nuke_doc_versioner` 变更后广播新 `config_hash`，失效 ACL、修订过滤与混合检索三路缓存 | `src/nuclear_maint_rag/radzone_acl_pruner/service.py:23` | `tests/test_radzone_acl_pruner.py::TestRadzoneAclPruner::test_cache_invalidation_on_config_hash_change` |
| INV-09 | `answer_scope_arbiter`：追问的阀门目标设备现行作业包全废或辐射区越权被拦：整单拒答避免旁路设备凑数，但不得连带检索关联设备步骤以致跨设备误操作；系统裁定 `SYSTEM_SAFETY_ONLY` 清空检索集合，仅保留同设备系统已授权安全提示并显式标注非作业步骤 | `src/nuclear_maint_rag/answer_scope_arbiter/arbiter.py:119` | `tests/test_answer_scope_arbiter.py::TestAnswerScopeArbiter::test_revoked_target_yields_isolated_same_system_safety_notice` |
| INV-10 | `answer_scope_arbiter`：满功率工况查询冷停堆解体规程：按 `POWER_OPS` 与停堆工况互斥门禁剔除，不误推解体规程 | `src/nuclear_maint_rag/answer_scope_arbiter/phase_guard.py:26` | `tests/test_answer_scope_arbiter.py::TestAnswerScopeArbiter::test_full_power_query_never_surfaces_cold_shutdown_disassembly` |
| INV-11 | `nuke_doc_versioner` + `island_query_resolver`：版本热更新增设备别名后需即时生效且相同提问重放幂等；别名随 `config_hash` 广播热更，逐单 `effective_basis` 记录版本、别名指纹与裁决依据 | `src/nuclear_maint_rag/island_query_resolver/service.py:19` | `tests/test_answer_scope_arbiter.py::TestAnswerScopeArbiter::test_hot_alias_publish_and_replay_idempotent` |
