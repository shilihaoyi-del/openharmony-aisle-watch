# Jetson Nano 产品验收记录（2026-12-09）

## 总评

工作区的 Jetson 网关可将占道事件的测距、现场回执、恢复与签收按 `(zone, session, event_id)` 关联；Atlas 模拟联调可按同一身份归档视觉 JSON 和关键帧。本轮发现并修复 Atlas 正常 `running` 状态只查询一次便失败的产品缺陷，数秒异步任务复测通过。Jetson 实机尚运行旧版代码且采集服务未启动，因此五项证据在一条现场告警中闭环仍**待验收**，不能以本地测试代替实机结论。

## 设备现状

| 设备或服务 | 本轮实际看到的状态 | 影响与分类 |
| --- | --- | --- |
| Jetson Nano | SSH `192.168.50.73`；Python 3.6.9；`/opt/ros/melodic` 存在；系统时间 2026-12-09 20:08 +08 | 实机只读盘点通过 |
| 存储与内存 | 根分区 57G，已用 52G，余 2.2G（97%）；可用内存约 2739 MiB | 后续部署和保存视频需检查余量 |
| 运行进程和端口 | 未见 `roscore`、`roslaunch`、`change_gateway.py`、`server.py`；未监听 8787；8888 为 Jupyter | 现场链路待验收，属于服务未启动 |
| 实机源码 | `/home/jetson/ws63_node/dashboard/server.py` 时间 2026-11-27 16:30，SHA-256 `db326aa0bf30841eeaf8919be05f1a848cc5da988c0ca2b1e95bc9a4c10a8126`；未见 `vision.py` | 实机部署落后于工作区，不能宣称已部署 Atlas 功能 |
| 快照与确认 | `watch.json` 停在 2026-11-27 17:10，`site_confirmations.json` 停在 17:02 | 只可作历史数据；实时告警与 BOOT 待验收 |
| 串口/USB | `/dev/ws63-contact -> ttyUSB2`；另有稳定路径到 ttyUSB1、ttyUSB2、ttyUSB0；USB 见 CP210x 和两块 CH340，未见 ESP32-S3 常见 303a:1001 | 物理串口存在，角色及持续有效报文待运行确认；当前 BOOT 待验收 |
| Atlas | Jetson 邻居表有 `.174` 和 `.136`；此前对常见端口 80/8000/8080/8787/9000/5000 未探测到开放服务 | 只证明网络邻居，不证明哪台是 Atlas、视频可读或 NPU 推理；真机联调待验收 |
| 标准版值守端 | 工作区有 ArkUI 源码和木板回放；本轮未见 HAP/设备安装证据 | Jetson 接口可测，标准版真机签收待验收 |

只读核对使用 `ssh jetson@192.168.50.73` 后的 `date -Is`、`hostname -I`、`python3 --version`、`df -h /`、`free -m`、`ss -ltnp`、`pgrep -af`、`stat`、`sha256sum`、`ip neigh`、`lsusb` 和串口符号链接。未改变运行中的服务。

## 验收结果

| 用例 | 前提与预期 | 实际结果 | 结论与证据 |
| --- | --- | --- | --- |
| Atlas 数秒异步任务 | 模拟服务 POST 返回 queued，GET 约 2 秒内持续 running，Jetson 应继续轮询并归档 | 修复后完成，`attempts=0` | **通过**，本地模拟；`vision_integration_smoke.py` 输出 `delayed_running_completed=true` |
| 身份与持久化 | 同号跨区独立、错误区域拒绝、重复任务一份、重启回读 | 均符合 | **通过**，本地模拟；同一脚本输出 |
| 关键帧 | 图像下载后才标记完成、下载失败保留原告警 | 本地 PNG 可通过 Jetson HTTP 读取；失败项单独记录 | **通过**，本地模拟；同一脚本。实机检测框对齐待验收 |
| 现场回执/恢复/签收 | 缺项阻断，齐全后签收，重复与重启读原记录 | 5 项 `test_site_station`、4 项 `test_handover_signoff` 均通过；两个 smoke 均通过 | **通过**，本地软件测试；下列命令输出 |
| 木板历史样本 | 告警 #2 对恢复 #3，测距三组，AW1 已确认 | 身份 `default/469414747/2`、首格 42、恢复 #3 | **通过**，历史日志回放；`replay_validate.py` 输出 |
| 实时雷达、星闪、ESP32-S3 | ROS `/scan` 持续更新、WS63 有新上报、按 BOOT 确认 | 采集服务未运行，快照陈旧，未作现场操作 | **待验收**，实机服务及人员操作条件不足 |
| Atlas 真机视频与 NPU | 服务、视频、模型可用并回传 `source=video_replay` | 未确认 Atlas 设备 IP/端口和文件，未收到真机结果 | **待验收**，设备条件不足 |
| 标准版真机签收 | HAP 安装后同一告警签收并回查 | 本轮只有源码及接口测试 | **待验收**，缺 HAP/终端证据 |

## 问题与复测

产品缺陷：`vision.py` 原先 POST 后只 GET 一次，若 Atlas 仍为 `running`，立即按异常重试，三次后失败。修复为在独立 `job_wait_s` 截止时间内按 `poll_interval_s` 持续查询；`timeout_s` 仍只约束单次 HTTP。新增 `delayed` 模拟用例，约 2 秒正常运行后完成、重试次数为 0。修改文件：`dashboard/vision.py`、`dashboard/server.py`、`dashboard/zones-atlas.example.json`、`tests/atlas_mock.py`、`tests/vision_integration_smoke.py`。回归命令如下：

```powershell
py -X utf8 ws63_node/tests/vision_integration_smoke.py
py -X utf8 ws63_node/tests/handover_signoff_smoke.py
py -X utf8 ws63_node/tests/handover_http_smoke.py
py -X utf8 -m unittest ws63_node.tests.test_site_station ws63_node.tests.test_handover_signoff
py -X utf8 standard_attendant/tools/replay_validate.py
```

实机部署差异：Jetson 上的旧 `server.py` 没有本轮 `vision.py`；本轮不改动旧运行目录，也不把本地复测标为实机。恢复验收需先核定部署目录和启用方式，再在独立端口、独立 `--vision-db` 和证据目录运行新版服务。

## 一条可追溯样本

历史木板回放：`default/469414747/2`，雷达角格从 42 开始，三组基线/占道测距为 `[2460,1668]`、`[2472,1634]`、`[2488,1644]` mm；AW1 现场回执已确认；同会话恢复事件为 #3。该历史试验**没有 Atlas 视觉任务、关键帧及标准版真机签收**，不能拼接另一试验的视觉结果。

本地模拟视觉样本：`east/42/7`，`job_id=atlas-east-42-7`，结果“物品持续占用”，图片由模拟服务返回并落盘。它与上述历史木板事件不是同一次试验。真正完整样本须待现场新告警、Atlas 视频或摄像头与标准版终端同时就绪后采集。

## 下一轮实机命令与证据

先核对采集入口 `bash ws63_node/run_sle_slam.sh <新会话目录>`（需按现场配置设置 `WS63_CHANGE_WATCH=1`），再在**独立端口和独立数据目录**启动新版网关；确认部署路径后替换以下占位参数：

```bash
python3 ws63_node/dashboard/server.py --host 0.0.0.0 --port 18787 \
  --station-port off --station-watch <实时watch.json> --station-log <独立确认库路径> \
  --atlas-url http://<实际Atlas_IP>:<端口> \
  --vision-db <独立测试目录>/vision.sqlite3 \
  --vision-evidence-dir <独立测试目录>/evidence
```

只读先查 `/api/zones` 的默认区域，再查 `/api/watch?zone=<默认区域>`、`/api/station?zone=<默认区域>`、`/api/vision?zone=<区域>&key=<会话>:<事件>`。纸箱占道和人员经过要分别保存同一 `job_id` 的 Jetson/Atlas 日志、`source`、关键帧与检测框，以及 BOOT、恢复和签收记录。视觉回传耗时应以 Jetson `sent_at` 到 `received_at` 单独计算，记录样本数；本轮没有实机耗时样本。
