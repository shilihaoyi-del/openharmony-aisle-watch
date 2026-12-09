# Jetson 网关接口与验收字段

| 接口 | 用途 | 关键字段 |
| --- | --- | --- |
| `GET /api/zones` | 分区列表 | `default`、`zones[]` 的 `id`、`name`、`state`、`pending` 和 `monitoring_status` |
| `GET /api/watch?zone=default` | 原告警、测距、恢复、视觉复核 | `zone`、`monitoring_status`、`latest`；`events[]` 含 `session`、`event_id`、`first`、`count`、`evidence_mm`、`arrived_at`、`site_confirmed`、`site_pending`、`recovery_event_id` 和 `vision` |
| `GET /api/station?zone=default` | ESP32-S3 链路与回执诊断 | `zone`、`online`、`port`、`received` 和最近一次原始回执 `last_ack` |
| `GET /api/signoff?zone=default&key=469414747:2` | 查询签收资格或已保存签收 | `eligible`、`missing`、`signed`、`record` |
| `POST /api/signoff` | 提交交班签收 | JSON `{ "zone": "default", "session": 469414747, "event_id": 2 }`；证据不足返回 409，重复提交返回原 `record` |
| `GET /api/vision?zone=default&key=469414747:2` | 按原告警查询 Atlas 视觉任务 | 返回 `job_id`、`status`、`attempts`、`last_error`、`result` 和 `image_url` |
| `GET /api/vision/jobs/{job_id}` | 查询视觉任务持久化状态 | 返回同一 `(zone, session, event_id)` 身份和任务结果 |

从 `/api/zones` 获取实际默认区，其他接口使用同一区 ID。网关用 `live`、`awaiting_report`、`stale`、`stopped` 和 `unavailable` 描述数据状态。仅 `live` 时将 `latest` 展示为当前通道状态，其他状态仍可查看历史快照中的证据。

验收按 `(zone, session, event_id)` 核对原告警。前后测距取自 `intrusion`，现场确认以原告警的 `site_confirmed` 为准，恢复取自 `recovery_event_id` 指向的同会话后续 `restored` 事件。只有三项证据同时存在，网关才接受签收，并把告警、测距、确认、恢复和 `signed_at` 写入每个区域独立的 SQLite。重复提交返回原记录，网关重启后仍可查询。浏览端使用 `arrived_at` 显示接收时间。历史回放仅在终端本地展示，按钮保持只读。

## Atlas 视觉复核契约

Jetson 只为服务启动后新收到的真实 `intrusion` 创建任务，任务 ID 固定为：

```text
atlas-<zone>-<session>-<event_id>
```

提交到 Atlas：

```http
POST /api/vision/jobs
Content-Type: application/json

{
  "job_id": "atlas-east-469414747-2",
  "zone": "east",
  "session": 469414747,
  "event_id": 2,
  "alert_received_at": 1796816859.12,
  "camera_profile": "corridor-east",
  "first": 42,
  "count": 3,
  "measurement_summary": {"evidence_mm": [[2500, 1200], [2480, 1190]]}
}
```

Atlas 必须在 POST 或 GET 响应中回显相同的 `job_id`、`zone`、`session` 和 `event_id`。任务状态使用 `queued`、`running`、`completed`、`failed`。完成结果至少包含：

```json
{
  "captured_at": 1796816859.31,
  "conclusion": "物品持续占用",
  "keyframe_url": "/api/vision/jobs/atlas-east-469414747-2/keyframe",
  "image_width": 1920,
  "image_height": 1080,
  "detections": [{"label": "物品", "confidence": 0.96, "box": [120, 80, 640, 420]}]
}
```

Jetson 核对身份后下载同源关键帧，校验 `Content-Type: image/*` 和大小上限，再写入 `vision.sqlite3` 指定的证据目录。视觉失败不会阻塞雷达、ESP32-S3 现场确认或后续恢复；详情页显示失败原因。
