> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# nuclear_maint_rag · 核电常规岛检修规程对话检索与辐射区权限失效系统

- **领域**：`AI/ML - 搜索与推荐`（对话检索 RAG 与文档权限/版本失效）
- **运行依赖**：Python 3.11 纯标准库零第三方依赖（`sqlite3` WAL、`http.server.ThreadingHTTPServer`、`argparse`、`dataclasses`、`hashlib`、`unicodedata`）
- **核心业务目标**：面向核电检修工程师的多轮设备工艺问答，在检索前强制执行辐射区 Deny-First ACL 裁剪与作业包 UTC 半开生效窗过滤，经目标设备口径裁定与停堆工况门禁、BM25 + 稠密投影 RRF 融合、温度校准 OOD 拒识与多字节精确字符偏移溯源，逐单产出附带有效依据的检修答复报告。

## 快速运行

```bash
# 1. 运行全量单元测试（纯标准库）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 2. 运行基线多轮对话演示（输出 JSON）
PYTHONPATH=src python3 -m nuclear_maint_rag.cli demo

# 3. 运行退化与越权/作废/OOD 拦截演示（输出 JSON）
PYTHONPATH=src python3 -m nuclear_maint_rag.cli degraded

# 4. 启动 HTTP JSON 服务（默认 8000，Compose 映射 18518）
PYTHONPATH=src python3 -m nuclear_maint_rag.server --host 0.0.0.0 --port 8000
```

## HTTP API 路由

- `GET /healthz`：存活探针与当前活跃 `version_id` / `config_hash` / 设备别名指纹
- `GET /routes`：接口清单
- `GET /api/v1/version/history`：SQLite WAL 策略修订历史
- `GET /api/v1/audit/records`：持久化检修答复审计台账
- `POST /api/v1/query/resolve`：多轮指代消解与工况识别
- `POST /api/v1/acl/check`：辐射区 Deny-First 权限裁决
- `POST /api/v1/workpacks/status`：指定 UTC 时点的作业包生效/剔除清单
- `POST /api/v1/rag/ask`：全链路预裁剪对话检索与溯源答复
- `POST /api/v1/version/publish`：基于乐观锁的作业包作废或 ACL 升版发布
