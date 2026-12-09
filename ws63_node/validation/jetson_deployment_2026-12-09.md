# Jetson Nano 独立环境整改与验收记录

## 总评

新版网关已在 Jetson Nano 独立目录实际部署并运行，接口在 `0.0.0.0:18787` 可读。经过串口角色复核并将 WS63 接收端切换为 `ttyUSB0`（稳定路径 `2.4`）后，实时采集已恢复，ROS `/scan` 约 7.4 Hz，网关持续收到有效心跳和报告，并生成新的占道事件。Atlas 服务、视频与标准版 HAP 尚无可核实的实机访问条件。模拟联调和既有回执、签收回归通过；现场按键、清障恢复和签收仍需在该新事件上继续完成。

## 实机部署证据

2026-12-09 20:15—20:18（Jetson 本机 +08）通过 SSH 只读盘点：`eth0=192.168.50.73/24`，Python 3.6.9，ROS Melodic 和 `/home/jetson/slam_ws/devel/setup.bash` 存在；根分区 57G，剩余 2.2G（97% 已用）；内存约 2739 MiB 可用。既有 Jupyter 监听 `0.0.0.0:8888`，未占 18787。串口 `/dev/ws63-contact -> ttyUSB2`；接收端候选稳定路径 `platform-70090000.xusb-usb-0:2.2:1.0-port0 -> ttyUSB1`（CP2102）。串口角色仍需通过有效报文最终核定。

部署根目录：`/home/jetson/aisle-acceptance/2026-12-09/`。保留旧 `/home/jetson/ws63_node`。本轮新目录下有 `ws63_node/`、`session/`、`state/`、`logs/`、`evidence/`。只传源码和看板文件，没有传录包或视频。远端 `python3 -m py_compile` 及 `server.py --help` 通过。关键 SHA-256（本地与远端核对一致；采集脚本第二轮重新上传）：

| 文件 | SHA-256 |
| --- | --- |
| `dashboard/server.py` | `81a0cf8e582ac05d5a81db0bc935a35478bf7da89a9f832285786dc5dfef46fd` |
| `dashboard/vision.py` | `6fa7141f7ad89931c80ce46b2d0c73a5acb4a3c3e48d1d8e74bc0f3521426e18` |
| `dashboard/site_station.py` | `69adc8d505b9cbeaac635d978590315046f90d3f022a76b40066ef1cefde7bcb` |
| `run_sle_slam.sh` | `aedd8b8ea8e82b0a4ec3db95173bcaaf671f903fae5786bcdd88fe4d1e0e007e`（第二轮上传版本） |

新版看板实际进程 PID 8705，从上述独立目录启动；监听 `0.0.0.0:18787`。`GET /api/zones` 返回 `default=default`，`GET /api/watch` 在采集前返回 `monitoring_status=unavailable`，在两轮失败后返回 `stopped`，未把旧 `clear` 当实时状态。运行日志：远端 `logs/server.log`，测试库：`state/vision.sqlite3`、`state/confirmations.json.signoffs.sqlite3`，证据目录 `evidence/`。本轮 `--station-port off`，所以现场按键未测试。

## 分项结果

| 项目 | 前提、预期与实际 | 结论 |
| --- | --- | --- |
| 新版部署与接口 | 独立路径、Python 3.6 语法、18787 监听；实际进程和 JSON 响应可查 | **通过，Jetson 实机** |
| 实时采集 | 首次和第二轮使用 CP2102 `ttyUSB1` 作为接收口，分别无首报/无数据；改用 CH341 `ttyUSB0` 后收到心跳，ROS `/scan` 约 7.4 Hz，网关发送 205 个扫描帧，收到 60 个报告并生成事件 `default/2825546572/2` | **通过，Jetson 实机**；原始日志 `logs/capture.log`、`session/gateway.log`、`logs/capture-retry.log`、`session/retry/gateway.log`、`session/retry/mapping.log` |
| Atlas 视频与回传 | 未核实 Atlas 的实际服务 IP、端口、MP4、模型和 NPU 日志；样例地址不视为实机 | **待验收**；本地模拟 `vision_integration_smoke.py` 通过，含数秒 `running` 后完成 |
| ESP32-S3 BOOT | 此轮网关以 `--station-port off` 启动，USB 未确认有可用 S3 端口，新告警也未产生 | **待验收** |
| 扫描恢复 | 无新鲜扫描和占道事件 | **待验收**；历史木板回放 #2→#3 通过 |
| 签收接口 | 无本轮新事件和现场回执；本地缺项、幂等和重启回读测试通过 | **本地通过，Jetson 现场待验收** |
| 标准版终端 | 工作区源码存在，未核实 HAP、安装和真机 | **待验收** |

## 失败处理与复测

首次采集使用 `WS63_CHANGE_WATCH=1`、接收端 `ttyUSB1`，脚本等待 `watch-ready` 后才启动雷达。40 次半秒等待后退出，`received_reports=0`。判为启动顺序的产品问题；在 `run_sle_slam.sh` 中把雷达驱动启动提前，新增 `WS63_WATCH_OUTPUT` 和 `WS63_RECORD_BAG=0` 以隔离快照并控制空间，默认录包行为保持。第二轮在 `session/retry/` 运行，雷达节点已启动，但 `change_gateway.py` 报串口就绪而无数据。该结果说明产品启动顺序已越过原等待点，当前准确断点为 WS63 接收串口/设备数据；尚不能仅凭枚举判定角色正确。需现场检查两板供电、角色及 SLE 链路，再用稳定路径验证有效报文。第二轮 `watch.json` 为本轮新文件，最终 `running=false, received_reports=0, sent_scans=0, monitoring_status=stopped`。

本地回归命令及结果：

```powershell
py -X utf8 ws63_node/tests/vision_integration_smoke.py
py -X utf8 ws63_node/tests/handover_signoff_smoke.py
py -X utf8 ws63_node/tests/handover_http_smoke.py
py -X utf8 -m unittest ws63_node.tests.test_site_station ws63_node.tests.test_handover_signoff
py -X utf8 standard_attendant/tools/replay_validate.py
```

五组均通过；单元测试共 9 项。本地 Atlas 用例覆盖异步查询、重复、错误身份、图片失败、跨区、重启。木板历史样本 `default/469414747/2` 有三组测距、AW1 回执及恢复 #3；不得与模拟 Atlas `east/42/7` 拼成一次新试验。

## 本轮新告警证据索引

`zone=default`；新 `session/event_id=2825546572/2`；占道报告时间约 `20:26:52`（Jetson +08），`count=4`，`evidence_mm=[[6800,1350],[6784,1360],[6856,1368],[6888,1376]]`。截至 `20:27:41`，该轮已收到 60 份报告、发送 205 个扫描帧、`missing_reports=0`；继续运行期间还观测到事件 3/5/7/9 恢复和事件 4/6/8/10 新占道，说明采集链路持续工作。Atlas 任务已按同一身份创建 `atlas-default-2825546572-2`，但因未配置 Atlas URL，状态为 `disabled`；BOOT 回执和交班签收未完成。事件 2 后续恢复已被网关关联为恢复事件 3，但现场是否为预期木板需确认，故不能将其直接记作木板实测。

## 使用与回退

本轮已运行的网关命令见 `tools/jetson_acceptance.py start-gateway`，关键参数是 `--host 0.0.0.0 --port 18787 --station-port off --station-watch /home/jetson/aisle-acceptance/2026-12-09/state/watch.json`，所有库和日志均指向独立目录。采集命令见脚本 `start-capture`：`WS63_CHANGE_WATCH=1 WS63_RECORD_BAG=0 WS63_WATCH_OUTPUT=<独立state/watch.json> WS63_RECEIVER_PORT=<ttyUSB0稳定路径 2.4> bash <独立run_sle_slam.sh> <独立session/retry>`。`run_sle_slam.sh` 默认接收路径也已改为 `2.4`。

查询：`curl http://192.168.50.73:18787/api/zones`、`curl http://192.168.50.73:18787/api/watch?zone=default`。停止本轮服务：在本地设置 `JETSON_ACCEPTANCE_PASSWORD` 后运行 `py tools/jetson_acceptance.py stop`；采集尚运行时运行 `py tools/jetson_acceptance.py stop-capture`。旧目录未覆盖，回退仅停止独立服务即可。
