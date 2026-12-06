# 系统设计文档 · 核电常规岛检修规程对话检索与辐射区权限失效（`nuclear_maint_rag`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：多轮核电设备指代消解、前置 Deny-First 辐射区 ACL 裁剪、UTC 半开作业包修订窗过滤、BM25+稠密投影 RRF 融合与稳定 Softmax、NFKC 字符偏移精确溯源与温度校准 OOD 拒识、SQLite WAL 乐观锁版本台账与跨模块 `config_hash` 缓存失效。
- 使用者与场景：核电常规岛检修工程师与大修值班主管在冷停堆/换料大修期间检索现行有效工艺规程，防止承包商越权访问红区文档及误用已作废作业包。
- **业务对象与输出**：对象：核电检修工程师多轮工艺问答与辐射区作业包 ACL/修订链；结果：前置权限裁剪且剔除作废作业包的可溯源检修答复报告
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| `island_query_resolver` | 多轮阀门/主泵指代消解与停堆工况分类 | 模块门面 `service.py` | `src/nuclear_maint_rag/island_query_resolver/contracts.py` `src/nuclear_maint_rag/island_query_resolver/coref_engine.py` `src/nuclear_maint_rag/island_query_resolver/service.py` | `tests/test_island_query_resolver.py` |
| `radzone_acl_pruner` | 检索前辐射区 Deny-First 权限裁剪与版本缓存 | 模块门面 `service.py` | `src/nuclear_maint_rag/radzone_acl_pruner/contracts.py` `src/nuclear_maint_rag/radzone_acl_pruner/zone_lattice.py` `src/nuclear_maint_rag/radzone_acl_pruner/service.py` | `tests/test_radzone_acl_pruner.py` |
| `workpack_rev_filter` | 作业包 UTC 半开生效窗过滤与修订重叠诊断 | 模块门面 `service.py` | `src/nuclear_maint_rag/workpack_rev_filter/contracts.py` `src/nuclear_maint_rag/workpack_rev_filter/lifecycle_window.py` `src/nuclear_maint_rag/workpack_rev_filter/service.py` | `tests/test_workpack_rev_filter.py` |
| `reactor_hybrid_search` | BM25+稠密投影 RRF 融合、IPS 纠偏与稳定 Softmax | 模块门面 `service.py` | `src/nuclear_maint_rag/reactor_hybrid_search/contracts.py` `src/nuclear_maint_rag/reactor_hybrid_search/dual_retriever.py` `src/nuclear_maint_rag/reactor_hybrid_search/service.py` | `tests/test_reactor_hybrid_search.py` |
| `step_ground_verify` | NFKC 多字节字符偏移溯源与温度校准 OOD 拒识 | 模块门面 `service.py` | `src/nuclear_maint_rag/step_ground_verify/contracts.py` `src/nuclear_maint_rag/step_ground_verify/span_calibrator.py` `src/nuclear_maint_rag/step_ground_verify/service.py` | `tests/test_step_ground_verify.py` |
| `answer_scope_arbiter` | 目标设备口径裁定、停堆工况门禁与同系统安全提示隔离 | 模块门面 `__init__.py` | `src/nuclear_maint_rag/answer_scope_arbiter/contracts.py` `src/nuclear_maint_rag/answer_scope_arbiter/arbiter.py` `src/nuclear_maint_rag/answer_scope_arbiter/phase_guard.py` | `tests/test_answer_scope_arbiter.py` |
| `nuke_doc_versioner` | SQLite WAL 乐观锁版本发布回滚与原子快照 | 模块门面 `service.py` | `src/nuclear_maint_rag/nuke_doc_versioner/contracts.py` `src/nuclear_maint_rag/nuke_doc_versioner/revision_ledger.py` `src/nuclear_maint_rag/nuke_doc_versioner/service.py` | `tests/test_nuke_doc_versioner.py` |
| `maint_rag_audit` | 溯源检修答复单合成与 SQLite WAL 审计落盘 | 模块门面 `service.py` | `src/nuclear_maint_rag/maint_rag_audit/contracts.py` `src/nuclear_maint_rag/maint_rag_audit/report_builder.py` `src/nuclear_maint_rag/maint_rag_audit/service.py` | `tests/test_maint_rag_audit.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 (`radzone_acl_pruner`) | 承包商同时命中临时 ALLOW 与红区 DENY 规则；常见误区：按数组遍历顺序后者覆盖前者，调换规则顺序即越权泄密 | 显式 `DENY > ALLOW > DEFAULT_DENY` 优先级格，规则乱序结果不变且审计被覆盖规则 | `src/nuclear_maint_rag/radzone_acl_pruner/zone_lattice.py:48` | `tests/test_radzone_acl_pruner.py::TestRadzoneAclPruner::test_deny_overrides_allow_regardless_of_rule_order` |
| 版本生效时间窗重叠控制 (`workpack_rev_filter`) | `+08:00` 与 `Z` 混用且相邻/重叠作业包修订窗同时存在；常见误区：直接字符串比较或闭区间判断，导致边界重复生效或取到旧版 | 统一解析至 UTC 并采用半开区间 `[from, until)`，检测同族活跃修订重叠并给出冲突诊断 | `src/nuclear_maint_rag/workpack_rev_filter/lifecycle_window.py:98` | `tests/test_workpack_rev_filter.py::TestWorkpackRevFilter::test_half_open_utc_boundary_and_timezone_normalization` |
| 并发更新乐观锁冲突拦截 (`nuke_doc_versioner`) | 并发发布辐射区 ACL 或废止作业包时陈旧请求后到达；常见误区：无条件 `UPDATE` 覆盖最新修订，静默丢弃他人已发布变更 | SQLite WAL 下使用 `BEGIN IMMEDIATE` 校验 `expected_version`，陈旧提交抛出 `StaleRevisionError` | `src/nuclear_maint_rag/nuke_doc_versioner/revision_ledger.py:162` | `tests/test_nuke_doc_versioner.py::TestNukeDocVersioner::test_optimistic_lock_rejects_stale_expected_version` |
| 极端得分数值溢出稳定性 (`reactor_hybrid_search`) | 极端放大融合 Logits（如 `±500`）送入 Softmax；常见误区：直接调用 `math.exp(x)` 触发 `OverflowError` 或产出 `NaN` | 最大值平移 `exp(x - max(x))` 与下溢保护，60 位 `Decimal` 参考误差 `<1e-9` | `src/nuclear_maint_rag/reactor_hybrid_search/dual_retriever.py:32` | `tests/test_reactor_hybrid_search.py::TestReactorHybridSearch::test_extreme_logits_stable_softmax_against_decimal_oracle` |
| 置信度校准与分布外拒识 (`step_ground_verify`) | 食堂菜单等域外查询或极高自信未校准 Logits 被误放行；常见误区：直接用未校准得分超过阈值即生成引用，出现高置信误答 | 温度缩放校准降低 ECE，结合词汇重叠与校准支持度门限触发 `ABSTAIN_OOD` 拒识 | `src/nuclear_maint_rag/step_ground_verify/span_calibrator.py:145` | `tests/test_step_ground_verify.py::TestStepGroundVerify::test_ood_query_triggers_explicit_abstention` |
| 多字节混排与偏移映射保真 (`step_ground_verify`) | 含 `℃`、`①`、全角数字及警示符号的规程经 NFKC 归一后切片错位；常见误区：用 NFKC 展开后的索引直接切片原字符串导致引号/末尾截断错位 | 逐码点构造归一字符到原始 `[raw_start, raw_end)` 的映射表保证原串切片逐字吻合 | `src/nuclear_maint_rag/step_ground_verify/span_calibrator.py:13` | `tests/test_step_ground_verify.py::TestStepGroundVerify::test_multibyte_cjk_and_nfkc_symbol_offset_fidelity` |
| 多路异构分数融合与位置纠偏 (`reactor_hybrid_search`) | BM25（`0..20`）与余弦相似度（`-1..1`）量纲悬殊且首屏存在位置偏置；常见误区：原始分直接线性相加致 BM25 垄断排序 | 采用尺度无关 RRF 秩融合 `1/(rrf_k+rank)` 与 IPS 逆倾向加权纠偏 | `src/nuclear_maint_rag/reactor_hybrid_search/dual_retriever.py:130` | `tests/test_reactor_hybrid_search.py::TestReactorHybridSearch::test_rrf_invariance_to_linear_channel_score_scaling` |
| 设备口径裁定与安全提示隔离 (`answer_scope_arbiter`) | 追问目标设备作业包全废/越权被拦时，整单拒答可防旁路设备凑数，但会漏掉同系统安全提示；附带关联设备参考又易酿跨设备误操作 | 系统裁定 `TARGET_DEVICE` / `SYSTEM_SAFETY_ONLY` / `UNSCOPED`：目标可用时仅检索本设备；目标不可用时清空作业步骤检索集合，仅输出同设备系统已授权安全提示并标注非作业步骤 | `src/nuclear_maint_rag/answer_scope_arbiter/arbiter.py:119` | `tests/test_answer_scope_arbiter.py::TestAnswerScopeArbiter::test_revoked_target_yields_isolated_same_system_safety_notice` |
| 停堆工况互斥门禁 (`phase_guard`) | 满功率运行中误推冷停堆解体规程导致误操作 | `POWER_OPS` 仅匹配 `POWER_OPS` 规程，其余停堆工况共享停堆类规程；被剔除切片记录 `PHASE_GUARD` 原因码 | `src/nuclear_maint_rag/answer_scope_arbiter/phase_guard.py:26` | `tests/test_answer_scope_arbiter.py::TestAnswerScopeArbiter::test_full_power_query_never_surfaces_cold_shutdown_disassembly` |
| 版本热更别名与重放幂等 (`island_query_resolver`) | 新增设备别名需即时生效；重复提问需可复现且可追溯本次采用依据 | 别名随 `config_hash` 广播热更并失效缓存；`effective_basis` 逐单记录版本/哈希/别名指纹，相同有效依据重放产生相同 `report_id` | `src/nuclear_maint_rag/island_query_resolver/service.py:19` | `tests/test_answer_scope_arbiter.py::TestAnswerScopeArbiter::test_hot_alias_publish_and_replay_idempotent` |
| 版本与参数变更缓存自动失效 (`radzone_acl_pruner`) | 上游发布作废作业包或更新超参后下游仍返回陈旧缓存；常见误区：缓存仅按查询文本做键，忽略版本 `config_hash` 变更 | `nuke_doc_versioner` 变更后广播新 `config_hash`，失效 ACL、修订过滤与混合检索三路缓存 | `src/nuclear_maint_rag/radzone_acl_pruner/service.py:23` | `tests/test_radzone_acl_pruner.py::TestRadzoneAclPruner::test_cache_invalidation_on_config_hash_change` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
