# 陶片接缝拼圈工作台

给还没拼齐的陶器做「干拼」判断：录入最多 10 片陶片，按「左片 → 右片」登记候选接缝，
工作台穷举所有能首尾闭合成整圈的拼法，告诉修复员**哪些缝现在就可以粘**。

## 规则映射

| 需求 | 实现 |
| --- | --- |
| 最多 10 片陶片 | `MAX_FRAGMENTS = 10`；DAO 计数在锁内检查，超出时拒绝写入 |
| 按左片、右片登记候选接缝 | `POST /seams`，存 `left_id`、`right_id`，方向即整圈的环向 |
| 整圈用上每片一次 | 有向哈密顿回路：每片恰好一次，首尾接缝（含闭合边）都要存在 |
| 保留所有已粘的缝 | 已粘接缝是强制边，只有包含全部强制边的整圈才被计入 |
| 列出至少一种整圈会用到的缝 | 只展示 `usage > 0` 的候选/已粘缝，并给出「X / Y 种拼法」 |
| 每种拼法都用的才标可粘 | `safe = usage == total`（且 `total > 0`）；页面「可以先粘的缝」区块只列这些 |
| 未粘的缝试合失败可排除 / 可撤销 | `POST /seams/<id>/exclude`、`POST /seams/<id>/undo-exclude`；已粘缝拒绝排除 |
| 登记已粘时若已不再可粘就退回 | `POST /seams/<id>/glue` 在事务内重算，`total == 0` 或 `id ∉ safe_ids` 时回滚并提示「已退回」 |
| 排不出整圈就停发建议 | `total == 0` 时所有「登记已粘」按钮禁用，汇总条显示暂停提示；排除/已粘记录不动 |
| 保留排除和已粘记录 | 状态存 `seams.status ∈ {candidate, excluded, glued}`，排不出整圈时不清理 |
| Docker Compose 启动并演示 | `docker-compose.yml` + `Dockerfile`，见下 |

## 算法

`ring_logic.analyze()` 是纯函数，输入陶片与接缝状态，返回全部整圈的计数、
每条缝出现在多少种整圈里、以及示例整圈：

* **无已粘缝**：子集 DP（`O(2^n·n^2)`）。正向前缀 DP 与反向 DP 组合，
  得到「每条缝被多少种整圈使用」。10 片全连接图（362,880 种整圈）约 0.05 s。
* **有已粘缝**：强制边把搜索剪得很小，用 DFS 枚举（最坏约 `(n-2)!`，
  一个强制边 + 全连接 10 片约 0.3 s），同时统计和取样。
* 强制边自相矛盾（同一片两条出边、闭环子环等）直接判 `total = 0`。
* 示例整圈用有界 DFS 采样，**只在 `total > 0` 时才跑**，避免无解图上的浪费。

## 运行

```bash
docker compose up --build
# 打开 http://localhost:8080
```

数据落在命名卷 `pottery-data` 的 `/data/pottery.db`。演示模式（`DEMO_MODE=1`）下
页面有「清空演示数据」按钮；真实部署把 `DEMO_MODE` 去掉即可。

不使用 Docker 时：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
DEMO_MODE=1 PORT=8080 python3 app.py
```

## 测试

```bash
python3 -m unittest test_ring_logic.py test_app.py
```

* `test_ring_logic.py`：环数、每条缝使用次数、排除、已粘强制边、无解、
  全连接图计数等。
* `test_app.py`：最多 10 片、排除/撤销、已粘锁定、降级退回、无整圈时暂停建议
  且保留记录。

## 已知未完成项

* 没有删除陶片/接缝的入口（需求没要求；清空仅限演示模式）。
* 反转方向需另登记反向接缝（有向模型，不自动当作无向边）。
* 单进程开发服务器 + 线程锁；没有分页、用户/权限，也没有真实的「试合」几何校验，
  「试合失败」由修复员人工判断后点按钮。
* 尚未用 `docker compose` 实测：本环境没有 Docker 守护进程，只有使用 Flask
  开发服务器与真实浏览器（Playwright/Chromium）走通的等价流程。
