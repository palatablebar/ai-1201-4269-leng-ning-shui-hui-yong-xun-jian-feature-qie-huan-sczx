# 冷凝水回用巡检特征切换运行手册

## 重放和核对

初次投入时运行 `seed`，随后查看 `status`。运行 `demo` 会自动重复这两个环节并另外处理一次更新。
如果需要按步骤交接，将样本事件文件中 `seed`、`change`、`restore` 分别提取为 JSON，供 `publish` 使用。
依次核对第一次检索、`change.rejected`、第二次检索、回滚版本和复查结果。完整样本位于 `sample_data/condensate_meter_register.json`。

## 值守动作

在 `status` 确认待回退版本，再用单独的发布请求写入 `restore` 及当前 `expected`。命令失败时先读回状态，确认原因码，再决定重试原请求或登记一条新的发布。
文件库使用 WAL。拷贝正在运行的数据库时使用 SQLite 的备份接口，备份内带发布记录、撤回状态与曝光回执。
`docker compose down` 会保留数据卷，下次启动可继续查询；临时重放库由 `demo` 管理。

## 水流量特征主版核对

`flow_calibration` 在 `telemetry_codec` 之后运行，排序单每条记录带 `recheck` 块和 `walk_instructions`。核对要点：

- `recheck.eligible_samples` 只统计查询时刻及之前的复测，晚于查询时刻的条数进 `future_samples`，不进校准样本。
- `flow_baseline.calibration` 为 `branch_shrunk`（样本达标，分层收缩）或 `park_baseline`（小样本，回落园区基线）；`recheck.recheck_required=true` 的支路仍在排序单内，按 `walk_instructions.recheck_meter` 安排现场复测。
- 无有效样本支路 `reason=no_eligible_sample`，不产生校准投票、保留原特征值，不会因校准缺失退出候选。
- 回滚（`restore`）后比对同一支路的 `flow_baseline` 与 `calibrated_flow`，确认换版前后口径一致；`flow_calibration` 配置未发布变更时其 profile 版本号保持不变。
- 本流程止于巡检排序单，没有调参入口；阈值只能通过发布表 `flow_calibration` 的配置发布调整。
