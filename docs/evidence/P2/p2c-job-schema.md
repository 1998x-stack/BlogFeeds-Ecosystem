# P2-C Task 1 — jobs schema

基线 357c5d0；SQL 文件 SHA256 `a9e8314d2e04982eb054ac1d043151e37c821c8e00ff7a988e7201d1de3819f5`。

独立 Python sqlite3 3.46.1 实验：空内存库执行 INSERT → `no such table: jobs`（RED）；应用 0003 后合法 PENDING→RUNNING→SUCCEEDED；拒绝非法 state、负 attempt、max_attempts=0、attempt 超上限、无租约 RUNNING、无完成时间 SUCCEEDED、非运行态残留 token、非终态完成时间、空幂等键、非整数优先级。相同 job_type/idempotency_key 冲突；integrity_check=ok，foreign_key_check=[]。实验仅覆盖 SQL，不使用仓库迁移执行器，不冒充 pytest RED/GREEN。

新增 pytest 覆盖 0001/0002→0003 升级保留数据及 checksum、约束、迁移幂等、索引、完整性。全仓库本地测试 NOT RUN（运行环境 GitHub DNS 不可达）；远端 CI 以 PR exact-head 结果为准。无真实网络采集、Worker、FTS、备份或 G2 验收。任务状态：代码提交，待 CI。
