# 交班签收业务流程测试记录

## 1. 本轮交付范围

本轮保留 WS63 端侧占道判定、双板星闪上报和 ESP32-S3 BOOT 回执，只新增 Jetson 交班签收接口、区域级 SQLite 持久化，以及标准版 ArkUI 的签收状态与按钮。

唯一业务身份为 `(zone, session, event_id)`。签收的必要条件为：

1. 原事件为 `kind=intrusion`，并带非空 `evidence_mm`；
2. 原事件 `site_confirmed=true`，来源为 ESP32-S3 回执持久化；
3. 同一 `session` 中存在由 `recovery_event_id` 精确指向的 `kind=restored`、`state=clear` 事件。

## 2. 测试命令与结果

| 类别 | 命令/证据 | 结果 |
| --- | --- | --- |
| 本地软件测试 | `py -X utf8 ws63_node/tests/handover_signoff_smoke.py` | **通过**：完整链、重复提交、重启查询、缺确认、旧恢复阻断、跨区隔离 |
| 本地 HTTP 测试 | `py -X utf8 ws63_node/tests/handover_http_smoke.py` | **通过**：POST 创建、重复返回原记录、GET 查询、跨区缺证据返回 409 |
| 真实日志回放 | `py -X utf8 standard_attendant/tools/replay_validate.py` | **通过**：木板事件 `default/469414747/2`，三组测距、AW1 回执、恢复事件 3 一致 |
| HAP 构建 | DevEco/Hvigor SDK | **待完成**：当前环境未发现 `hvigor`、`hdc`、`ohpm` 或标准版 SDK |
| 标准版真机联调 | 安装 HAP，接入 Jetson，复现木板事件后签收 | **待完成**：缺少标准版真机 |

## 3. 接口示例

查询签收资格：

```http
GET /api/signoff?zone=default&key=469414747:2
```

证据齐全时返回：

```json
{
  "zone": "default",
  "session": 469414747,
  "event_id": 2,
  "eligible": true,
  "missing": [],
  "signed": false,
  "record": null
}
```

提交签收：

```http
POST /api/signoff
Content-Type: application/json

{"zone":"default","session":469414747,"event_id":2}
```

首次提交返回 `created=true`，重复提交返回 `created=false` 和同一 `record`。证据不足返回 HTTP 409，并在 `missing` 中列出 `measurement`、`confirmation` 或 `recovery`。

## 4. Jetson 与标准版终端验收步骤

1. Jetson 启动 `python3 ws63_node/dashboard/server.py --host 0.0.0.0 --port 8787 --zones-config ...`。
2. 标准版终端读取 `/api/zones`，使用返回的 `default`，不写死区域。
3. 木板进入固定机位扫描面，读取 `/api/watch` 的占道事件和 `evidence_mm`。
4. 现场按 ESP32-S3 BOOT，确认 `site_confirmed=true` 且会话号/事件号一致。
5. 移走木板，等待同会话 `recovery_event_id` 对应的恢复事件。
6. 标准版终端开放“交班签收”，提交后重新 GET `/api/signoff` 和 `/api/watch`，确认 `handover_signed=true`。
7. 重启 Jetson 服务，再用同一 `(zone, session, event_id)` 查询，确认 `record` 仍在。

## 5. 剩余验收项

- 标准版设备安装 HAP 并保存分区切换、详情页、缺项提示、签收成功截图。
- 用同一次木板试验保存 Jetson JSON、ESP32-S3 串口回执和签收 SQLite 查询结果。
- 补测跨区同时告警的双实物场景；当前仅完成软件隔离测试。
