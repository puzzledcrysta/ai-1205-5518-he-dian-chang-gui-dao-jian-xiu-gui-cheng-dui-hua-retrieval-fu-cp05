# 规格与数据契约 · nuclear_maint_rag

## 1. 模块契约与 DAG 边界

系统划分为 7 个独立领域子包，顶层编排器 `NuclearRagPipeline` 串联执行，兄弟子包仅通过 `contracts.py` 与 `service.py` 衔接，无环依赖：

1. `island_query_resolver`：输入 `DialogueTurn` 序列，输出 `ResolvedMaintQuery`（`resolved_equipment`、`coref_links`、`plant_phase`、`intent_category`、`search_terms`）。
2. `radzone_acl_pruner`：输入工作包语料与 `EngineerAccessContext`（`role`, `clearance_level`, `extra_rules`），按 `DENY > ALLOW > DEFAULT_DENY` 优先级裁剪辐射区文档，输出 `PrunedCorpusResult`。
3. `workpack_rev_filter`：输入权限内文档与 `as_of_utc`，解析 `Z`/`+08:00` 时区至 UTC，按半开区间 `[effective_from_utc, effective_until_utc)` 校验并拒绝 `REVOKED`/`SUPERSEDED` 版本，输出 `FilteredRevisionBatch`。
4. `reactor_hybrid_search`：输入有效文档切片 `SearchChunkInput`，计算核电编码加权 BM25（`k1=1.45, b=0.72`）与 32 维符号特征哈希余弦相似度，经 RRF（`1/(k+rank)`）与 IPS 曝光纠偏融合，再通过最大值平移稳定 Softmax 输出 `HybridSearchOutput`。
5. `step_ground_verify`：建立 NFKC 兼容折叠字符与原串 `[char_start, char_end)` 的逐码点偏移映射表；对候选得分执行温度缩放校准（`T=1.35`）与 OOD/低证据拒识门控，输出 `GroundingVerdict`。
6. `nuke_doc_versioner`：基于 SQLite WAL（`PRAGMA journal_mode=WAL`）与 `BEGIN IMMEDIATE` 乐观锁（`expected_version`）维护 `nuke_policy_epochs` 与 `nuke_epoch_pointer`，计算规范化 JSON 的 SHA-256 `config_hash` 并原子写入快照文件，触发下游缓存失效钩子。
7. `maint_rag_audit`：汇总全部阶段裁决结果生成 `MaintRagReport`，写入 `maint_rag_audit_log` 持久化表。

## 2. 数学公式与数值容限

- **RRF 秩融合**：`score_rrf(d) = 1 / (rrf_k + rank_bm25(d)) + 1 / (rrf_k + rank_dense(d))`，对任意正单调通道放大保持排序严格不变。
- **稳定 Softmax**：`p_i = exp(z_i - max(z)) / sum_j exp(z_j - max(z))`，在 `±500` 极端 Logits 下无 `NaN/Inf`，相对 60 位高精度 `Decimal` 参考实现绝对误差 `< 1e-9`。
- **预期校准误差（ECE）**：分桶计算 `sum_b (|B_b| / N) * |acc(B_b) - conf(B_b)|`，温度缩放后 ECE 显著低于未校准基线。

## 3. 退化与拒识原因码

- `ACL_DENY_OVERRIDES_ALLOW`：请求携带或匹配 `ALLOW` 规则，但被显式 `DENY` 策略压制拦截。
- `ACL_CLEARANCE_INSUFFICIENT`：剂量授权等级低于辐射区要求。
- `STATUS_REVOKED` / `STATUS_SUPERSEDED` / `WINDOW_EXPIRED` / `NOT_YET_EFFECTIVE`：作废、被替代或超出 `[start, end)` UTC 生效窗。
- `ABSTAIN_OOD` / `ABSTAIN_LOW_EVIDENCE` / `ABSTAIN_NO_CANDIDATES`：分布外问题或支撑证据不足时触发拒识，禁止编造步骤。
