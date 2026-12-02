# 公共路径与隔离守卫（`common/`）

| 文件 | 作用 |
| --- | --- |
| `paths.py` | 仓库根、`config/`、`data/`、`data/acceptance/`、`models/` 等共用路径 |
| `nodepath.py` | 把仓库根与各节点目录加入 `sys.path`，支持跨节点按模块名导入，同时支持 `voice/` 与 `webapp/` 作为包导入 |
| `isolation.py` | 隔离路径守卫（`prepare_run` / `assert_isolated`），拦截真实 `data/memory.db` 与 `data/evidence/` |
| `accept_paths.py` | 严格验收路径守卫，仅放行 `data/acceptance/` 下的隔离路径 |
