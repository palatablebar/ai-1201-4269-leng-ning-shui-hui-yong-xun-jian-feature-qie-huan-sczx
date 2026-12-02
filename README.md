> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 冷凝水回用巡检特征切换

园区运维巡检员用它处理冷凝回水支路巡查点，输出单位兼容或退化时的巡检点顺序。特征字段主版本提升，未知和过期读数走保守来源。

水流量特征主版（`flow_calibration`）在遥测归一之后按园区分层、支路收缩校准：充足样本支路做经验贝叶斯收缩，小样本支路回落园区基线并保留异常信号，无样本支路不退出候选；样本不足或来源退化的支路在巡检排序单上带复测标记（`walk_instructions.recheck_meter`）。晚于查询时刻的复测不进校准样本，换版/回滚前后同一支路口径一致。流程止于巡检排序单，不提供调参入口。

## 终端演示

```sh
PYTHONPATH=src python3 -m condensateops demo
python3 -m unittest -v
PYTHONPATH=src python3 -m condensateops seed
PYTHONPATH=src python3 -m condensateops order-walk sample_data/request.json
PYTHONPATH=src python3 -m condensateops status
```

`demo` 在临时库跑完初始发布、增量、降级、回滚和复查。`seed`、`publish`、`order-walk` 与 `status` 则共享 `--db` 所指的 SQLite 台账，进程重启可继续使用。首次样本发布的预期版本为 0；同一个导入命令可以重复执行。

## 本机 API

```sh
docker compose up -d --build --wait
docker compose exec -T app python3 -m condensateops seed
curl -s http://127.0.0.1:18368/healthz
curl -s http://127.0.0.1:18368/routes
curl -s http://127.0.0.1:18368/api/order-walk \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer condensateops-replay-local' \
  --data-binary @sample_data/request.json
docker compose down
```

如需更换本机监听端口，启动 Compose 时设置 `HTTP_PORT`。CLI 可用 `--db` 指定台账位置。

`sample_data/condensate_meter_register.json` 保存可重放的台账变更和查询请求。服务应答包含发布版本、各模块所用配置、结果和降级原因。业务字段见 [接口与数据契约](docs/SPEC.md)，业务规则与单独的回归测试见 [规则和回归索引](docs/DEPTH.md)。
