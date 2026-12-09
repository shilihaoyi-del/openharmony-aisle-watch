# Jetson–Atlas 视觉复核验收记录

## 1. 事件身份与触发边界

视觉任务使用 `(zone, session, event_id)`，固定任务号为 `atlas-<zone>-<session>-<event_id>`。服务启动时把当前快照里的 intrusion 视为历史，避免启动即重放；服务运行后只为新的、非 `test=true` 的 `intrusion` 创建任务。心跳、基线、恢复、历史木板回放和看板刷新不会创建任务。

## 2. 本地模拟联调

```powershell
py -X utf8 ws63_node/tests/vision_integration_smoke.py
```

结果：

```json
{
  "status": "pass",
  "startup_history_not_replayed": true,
  "completed_with_keyframe": true,
  "same_event_idempotent": true,
  "restart_persistence": true,
  "identity": ["east", 42, 7],
  "mismatched_result_rejected": true,
  "image_failure_isolated": true
}
```

本测试使用 `tests/atlas_mock.py` 的同一接口契约，覆盖：真实格式占道事件、重复上报只生成一条任务、关键帧落盘、Jetson HTTP 查询、服务重启读取、Atlas 返回错误区域拒绝归档，以及关键帧下载失败不影响原雷达事件。

## 3. 既有事件链回归

```powershell
py -X utf8 ws63_node/tests/handover_signoff_smoke.py
py -X utf8 ws63_node/tests/handover_http_smoke.py
py -X utf8 standard_attendant/tools/replay_validate.py
```

三项均通过。原 WS63 占道测距、星闪事件、ESP32-S3 AW1/AW2 现场确认、恢复匹配和交班签收没有被视觉后台线程阻塞。

## 4. Jetson 实机环境核对

通过 SSH 核对到：

| 项目 | 结果 |
| --- | --- |
| Jetson 地址 | `192.168.50.73` |
| Python | `3.6.9` |
| 默认网关 | `192.168.50.1` |
| 已监听的 HTTP 服务 | 本次核对未发现 `8787`；已有 `8888` 为 Jupyter |
| 局域网邻居 | `192.168.50.174`、`192.168.50.136` |
| Atlas 实机服务 | **待确认**；对上述邻居的 80/8000/8080/8787/9000/5000 端口未探测到开放服务 |

因此当前只完成本地模拟联调，尚未声称 Atlas 真机推理完成。待 Atlas 提供实际 IP、端口和健康检查地址后，填写 `zones-atlas.example.json` 或命令行 `--atlas-url`，再执行局域网联调。

## 5. 固定机位实机验收步骤

1. Jetson 启动 `run_sle_slam.sh`，确认 `watch.json` 持续更新。
2. 启动网关：`python3 dashboard/server.py --host 0.0.0.0 --port 8787 --atlas-url http://<ATLAS_IP>:<PORT>`。
3. 固定机位放入纸箱，记录 `/api/watch` 返回的 `zone/session/event_id` 和 `vision.job_id`。
4. 用同一 `job_id` 对照 Jetson 日志、Atlas 任务状态、关键帧和看板详情。
5. 按 ESP32-S3 BOOT，核对 `site_confirmed=true`；移走纸箱，等待同会话 `restored` 事件。
6. 保存双方日志、带检测框图片和 `/api/vision?zone=<zone>&key=<session>:<event_id>` 响应。

实机纸箱占道、人员经过和 Atlas 真机推理证据：**待 Atlas 地址/服务可达后补齐**。
