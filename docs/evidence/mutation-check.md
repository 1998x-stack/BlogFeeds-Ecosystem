# 变异验证证据（测试真的能抓住缺陷）

对每个 P0 缺陷把代码**改回缺陷状态**，运行对应回归测试，预期 FAIL；恢复后预期 PASS。

| 项 | 值 |
|---|---|
| 提交 | `611462395f59fd474d8e152782e38471dc1e9622` |
| 采集时间 (UTC) | 2026-12-11T09:46:41Z |

```text
#    变异（重新引入缺陷）                       期望                         实际
------------------------------------------------------------------------------------------------
D1   DirectFetcher 构造参数不匹配            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.57s
      恢复后: 1 passed in 0.57s
D2   Session 未被关闭                     FAIL -> PASS               mutated_rc=4 restored_rc=0  OK
      变异后: 1 error in 0.09s
      恢复后: 1 passed in 0.63s
D3   保存时忽略 run_date                   FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.58s
      恢复后: 1 passed in 0.57s
D4   不校验 fetcher 链名称                  FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed, 7 passed in 4.05s
      恢复后: 8 passed in 4.05s
D8   统计最新一份 summary 而非请求日期            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.08s
      恢复后: 1 passed in 0.07s
D9   确定性模式下仍用墙钟                       FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.61s
      恢复后: 1 passed in 0.57s
D5   损坏 Feed 仍算成功（忽略解析器告警）            FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.04s
      恢复后: 1 passed in 0.02s
D6   HTTP 错误响应仍算成功（不看状态码）             FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.58s
      恢复后: 1 passed in 0.58s
D7   合法空 Feed 仍算失败                    FAIL -> PASS               mutated_rc=1 restored_rc=0  OK
      变异后: 1 failed in 0.03s
      恢复后: 1 passed in 0.03s

变异验证通过：9 项缺陷全部能被对应回归测试捕获

exit code: 0
```
