# 开源鸿蒙标准版值守端

本目录是主赛道新增的原生 ArkUI 值守端。它保留现有 Jetson 网关作为数据源，读取
`/api/zones`、`/api/watch?zone=<区域>` 和 `/api/station?zone=<区域>`，在标准版设备上
展示分区状态、告警详情、基线/占道测距对照、ESP32-S3 BOOT 现场回执和后续扫描恢复记录。
当 Jetson 已配置 Atlas 时，详情同时展示视觉任务状态、复核结论、检测框数量和关键帧地址；视觉复核失败不影响雷达、现场确认和恢复流程。

## 当前验收状态

- **已完成：** ArkUI 原生界面源码、区域切换、事件号/会话号核对、测距对照、现场确认与恢复记录展示、证据齐全后交班签收、离线回放数据和回放校验脚本。
- **已完成：** Atlas 视觉字段兼容展示，读取 `/api/watch` 中的 `vision` 结果并标注任务进行中、完成、失败或未配置。
- **已完成：** Jetson 网关增加 `--host` 参数，可在受信局域网向标准版终端提供同一套接口；默认仍绑定 `127.0.0.1`。
- **回放验证：** “木板回放”读取应用资源中的原始测距、AW1 回执和恢复记录。运行 `python3 standard_attendant/tools/replay_validate.py` 核对夹具。AW2 补传是独立的告警注入试验。
- **待验收：** HAP 构建、安装和标准版真机联调。用 DevEco Studio 和标准版设备与 Jetson 实时接口逐项核对，并保存终端截图及网关日志。

## 构建与运行

1. 使用 DevEco Studio 打开本目录，选择 OpenHarmony 标准版 SDK（API 12 或赛事指定版本）。
2. 等待 Hvigor 同步依赖，选择 `entry` 模块构建 HAP。
3. 在 `entry/src/main/ets/common/Config.ets` 中把 `gatewayBaseUrl` 改为 Jetson 的局域网地址，例如 `http://192.168.50.73:8787`。
4. 在受信局域网内，从 Jetson 的项目根目录启动单通道服务：

   ```bash
   python3 ws63_node/dashboard/server.py --host 0.0.0.0 --port 8787
   ```

   单通道读取 `ws63_node/dashboard/watch.json`。已建立多通道配置的设备可添加 `--zones-config`，具体字段见 [Jetson 节点说明](../ws63_node/README.md#将多个通道接入同一看板)。

5. 安装 HAP 后，点击“刷新网关”。用于复核已有实测时，点击“木板回放”。

## 接口身份核对

原告警使用三元组 `(zone, session, event_id)` 核对。`monitoring_status` 标记快照的实时性。原告警的 `site_confirmed` 提供已保存的确认状态，`recovery_event_id` 指向其后同一会话的恢复记录。`handover_eligible` 和 `handover_missing` 由网关根据三项证据计算；`handover_signed` 与 `handover_signoff` 来自持久化签收记录。事件时间显示使用 Jetson 的接收时间 `arrived_at`。历史回放不调用签收接口。

## 目录

- `entry/`：ArkUI 标准版原生界面。
- `entry/src/main/resources/rawfile/woodboard_replay.json`：应用和回放脚本共用的木板事件记录。
- `tools/replay_validate.py`：字段、时序和身份三元组校验。
- `docs/jetson-api.md`：Jetson 接口字段和验收步骤。
- `validation/handover_signoff_test_record.md`：交班签收接口示例、逐项测试结果和真机待验收项。
- `../ws63_node/validation/atlas_vision_test_record.md`：Atlas 模拟联调、Jetson 实机环境核对和真机待验收项。
