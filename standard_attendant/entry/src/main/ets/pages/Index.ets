import http from '@ohos.net.http';
import util from '@ohos.util';
import { gatewayBaseUrl } from '../common/Config';

interface Zone {
  id: string;
  name: string;
}

interface ZoneList {
  default: string;
  zones: Zone[];
}

interface EventRow {
  kind: string;
  session: number;
  event_id: number;
  state?: string;
  evidence_mm?: number[][];
  first?: number;
  count?: number;
  arrived_at?: number;
  site_confirmed?: boolean;
  site_pending?: boolean;
  recovery_event_id?: number | null;
  handover_eligible?: boolean;
  handover_missing?: string[];
  handover_signed?: boolean;
  handover_signoff?: SignoffRecord | null;
  vision?: VisionRecord | null;
}

interface SignoffRecord {
  zone: string;
  session: number;
  event_id: number;
  signed_at: number;
}

interface VisionResult {
  captured_at?: number;
  conclusion?: string;
  source?: string;
  keyframe_url?: string;
  image_width?: number;
  image_height?: number;
  detections?: Object[];
}

interface VisionRecord {
  job_id?: string;
  status?: string;
  attempts?: number;
  last_error?: string;
  image_url?: string;
  result?: VisionResult | null;
}

interface Watch {
  zone: string;
  monitoring_status: string;
  latest?: EventRow | null;
  events: EventRow[];
}

interface Station {
  zone: string;
  online: boolean;
  received: number;
}

interface WoodboardReplay {
  zone: Zone;
  watch: Watch;
  station: Station;
}

const emptyWatch: Watch = { zone: '', monitoring_status: 'unavailable', latest: null, events: [] };
const emptyStation: Station = { zone: '', online: false, received: 0 };

@Entry
@Component
struct Index {
  @State zones: Zone[] = [];
  @State selectedZone: string = '';
  @State watch: Watch = emptyWatch;
  @State station: Station = emptyStation;
  @State sourceLabel: string = '正在连接 Jetson';
  @State loading: boolean = false;
  @State replay: boolean = false;
  @State signoffBusy: boolean = false;
  @State signoffNotice: string = '';
  private requestVersion: number = 0;
  private timer: number = -1;

  onPageShow(): void {
    if (!this.replay) {
      this.refresh();
    } else if (this.watch.monitoring_status !== 'replay') {
      this.showReplay();
    }
    this.timer = setInterval(() => {
      if (!this.loading && !this.replay) {
        this.refresh();
      }
    }, 1500);
  }

  onPageHide(): void {
    clearInterval(this.timer);
    this.requestVersion += 1;
    this.loading = false;
  }

  async refresh(zoneId: string = this.selectedZone): Promise<void> {
    const version = ++this.requestVersion;
    this.replay = false;
    this.loading = true;
    this.signoffBusy = false;
    try {
      const directory: ZoneList = JSON.parse(await this.getBody('/api/zones')) as ZoneList;
      const target = directory.zones.some((zone: Zone) => zone.id === zoneId) ? zoneId : directory.default;
      if (!directory.zones.some((zone: Zone) => zone.id === target)) {
        throw new Error('网关未返回可用分区');
      }
      const query = '?zone=' + encodeURIComponent(target);
      const bodies = await Promise.all([this.getBody('/api/watch' + query),
        this.getBody('/api/station' + query)]);
      const watch: Watch = JSON.parse(bodies[0]) as Watch;
      const station: Station = JSON.parse(bodies[1]) as Station;
      if (watch?.zone !== target || station?.zone !== target ||
        !Array.isArray(watch.events) || typeof watch.monitoring_status !== 'string') {
        throw new Error('网关分区或接口版本不匹配');
      }
      if (version === this.requestVersion) {
        this.zones = directory.zones;
        this.selectedZone = target;
        this.watch = watch;
        this.station = station;
        this.sourceLabel = watch.monitoring_status === 'live' ? 'Jetson 实时' : 'Jetson · 暂无实时扫描';
        this.signoffNotice = '';
      }
    } catch (_error) {
      if (version === this.requestVersion) {
        this.sourceLabel = '网关读取失败';
        this.watch = emptyWatch;
        this.station = emptyStation;
        this.signoffNotice = '网关读取失败，未更新当前区域记录';
      }
    } finally {
      if (version === this.requestVersion) {
        this.loading = false;
      }
    }
  }

  private async getBody(path: string): Promise<string> {
    const client = http.createHttp();
    try {
      const response = await client.request(gatewayBaseUrl + path, {
        method: http.RequestMethod.GET,
        expectDataType: http.HttpDataType.STRING,
        connectTimeout: 3000,
        readTimeout: 3000
      });
      if (response.responseCode !== 200 || typeof response.result !== 'string') {
        throw new Error('网关未返回事件数据');
      }
      return response.result;
    } finally {
      client.destroy();
    }
  }

  private async showReplay(): Promise<void> {
    const version = ++this.requestVersion;
    this.replay = true;
    this.loading = false;
    this.sourceLabel = '正在加载木板实测回放';
    this.watch = emptyWatch;
    this.station = emptyStation;
    try {
      const context = this.getUIContext().getHostContext();
      if (!context) {
        throw new Error('无法读取应用资源');
      }
      const bytes = await context.resourceManager.getRawFileContent('woodboard_replay.json');
      const recording: WoodboardReplay = JSON.parse(new util.TextDecoder().decodeToString(bytes)) as WoodboardReplay;
      if (version === this.requestVersion) {
        this.zones = [recording.zone];
        this.selectedZone = recording.zone.id;
        this.watch = recording.watch;
        this.station = recording.station;
        this.sourceLabel = '木板实测回放 · AW1';
        this.signoffNotice = '历史回放只读，不能提交交班签收';
      }
    } catch (_error) {
      if (version === this.requestVersion) {
        this.sourceLabel = '回放文件读取失败';
      }
    }
  }

  intrusion(): EventRow | undefined {
    return this.watch.events.find((event: EventRow) => event.kind === 'intrusion');
  }

  restored(intrusion?: EventRow): EventRow | undefined {
    if (!intrusion || intrusion.recovery_event_id === undefined || intrusion.recovery_event_id === null) {
      return undefined;
    }
    return this.watch.events.find((event: EventRow) => event.kind === 'restored' && event.state === 'clear' &&
      event.session === intrusion.session && event.event_id === intrusion.recovery_event_id);
  }

  handoverMissing(event?: EventRow): string {
    return (event?.handover_missing ?? []).map((item: string) => {
      switch (item) {
        case 'alert': return '原告警';
        case 'measurement': return '有效测距';
        case 'confirmation': return 'ESP32-S3现场确认';
        case 'recovery': return '同会话恢复扫描';
        default: return item;
      }
    }).join('、');
  }

  async submitSignoff(event?: EventRow): Promise<void> {
    if (!event || this.replay || this.signoffBusy || !event.handover_eligible) {
      return;
    }
    const version = ++this.requestVersion;
    const zone = this.selectedZone;
    this.signoffBusy = true;
    this.signoffNotice = '正在写入 Jetson 交班签收';
    try {
      const body = JSON.stringify({ zone: zone, session: event.session, event_id: event.event_id });
      await this.postBody('/api/signoff', body);
      if (version !== this.requestVersion || zone !== this.selectedZone) {
        return;
      }
      this.signoffNotice = '签收已写入，正在重新查询原告警';
      await this.refresh(zone);
      if (this.selectedZone === zone && this.intrusion()?.handover_signed) {
        this.signoffNotice = '值守已签收 · 已从 Jetson 重新查询确认';
      }
    } catch (_error) {
      if (version === this.requestVersion && zone === this.selectedZone) {
        this.signoffNotice = '签收未写入：请先补齐测距、现场确认和恢复记录';
      }
    } finally {
      if (zone === this.selectedZone) {
        this.signoffBusy = false;
      }
    }
  }

  private async postBody(path: string, body: string): Promise<void> {
    const client = http.createHttp();
    try {
      const response = await client.request(gatewayBaseUrl + path, {
        method: http.RequestMethod.POST,
        header: { 'Content-Type': 'application/json' },
        extraData: body,
        expectDataType: http.HttpDataType.STRING,
        connectTimeout: 3000,
        readTimeout: 3000
      });
      if (response.responseCode !== 200 || typeof response.result !== 'string') {
        throw new Error('交班签收未被网关接受');
      }
    } finally {
      client.destroy();
    }
  }

  zoneStatus(): string {
    if (!this.replay && this.watch.monitoring_status !== 'live') {
      switch (this.watch.monitoring_status) {
        case 'awaiting_report': return '等待扫描上报';
        case 'stale': return '实时扫描已过期';
        case 'stopped': return '监测已停止';
        default: return '暂无实时数据';
      }
    }
    switch (this.watch.latest?.state) {
      case 'clear': return '通道正常';
      case 'occupied': return '通道占用';
      case 'calibrating': return '正在建立基线';
      case 'unknown': return '可见性不足';
      default: return '暂无状态';
    }
  }

  receivedAt(event: EventRow): string {
    return event.arrived_at ? new Date(event.arrived_at * 1000).toLocaleString() : '—';
  }

  signedAt(timestamp?: number): string {
    return timestamp ? new Date(timestamp * 1000).toLocaleString() : '—';
  }

  build() {
    Column({ space: 12 }) {
      Row() {
        Column({ space: 3 }) {
          Text('工业通道值守').fontSize(24).fontWeight(FontWeight.Bold)
          Text('开源鸿蒙标准版原生端').fontSize(13).fontColor('#64748B')
        }.alignItems(HorizontalAlign.Start).layoutWeight(1)
        Text(this.sourceLabel).fontSize(12).fontColor(this.sourceLabel === 'Jetson 实时' ? '#0F766E' : '#B45309')
      }.width('100%')
      Scroll() {
        Row({ space: 8 }) {
          ForEach(this.zones, (zone: Zone) => {
            Button(zone.name)
              .fontSize(13)
              .backgroundColor(this.selectedZone === zone.id ? '#0F766E' : '#E2E8F0')
              .fontColor(this.selectedZone === zone.id ? '#FFFFFF' : '#334155')
              .enabled(!this.replay)
              .onClick(() => { this.refresh(zone.id); })
          }, (zone: Zone) => zone.id)
          Button(this.loading ? '读取中' : '刷新网关')
            .fontSize(13).backgroundColor('#1E293B').onClick(() => { this.refresh(); })
          Button('木板回放').fontSize(13).backgroundColor('#B45309').onClick(() => { this.showReplay(); })
        }
      }.scrollable(ScrollDirection.Horizontal).width('100%')
      Row({ space: 10 }) {
        this.statusCard('区域状态', this.zoneStatus(), this.watch.latest?.state === 'occupied' &&
          this.watch.monitoring_status === 'live' ? '#B91C1C' : '#0F172A')
        this.statusCard('现场回执', this.intrusion()?.site_confirmed ? '已确认' :
          this.intrusion()?.site_pending ? '待确认' : this.intrusion() ? '未确认' : '暂无告警',
          this.intrusion()?.site_confirmed ? '#0F766E' : '#64748B')
        this.statusCard('恢复记录', this.restored(this.intrusion()) ? '已扫描确认' :
          this.intrusion() ? '暂无匹配恢复' : '暂无告警', this.restored(this.intrusion()) ? '#0F766E' : '#64748B')
        this.statusCard('值守签收', this.intrusion()?.handover_signed ? '已签收' :
          this.intrusion() ? '未签收' : '暂无告警', this.intrusion()?.handover_signed ? '#0F766E' : '#64748B')
      }.width('100%')
      Scroll() {
        Column({ space: 14 }) {
          this.sectionTitle('原告警')
          this.identityCard(this.intrusion())
          this.sectionTitle('基线与占道测距')
          this.measurementTable(this.intrusion())
          this.sectionTitle('Atlas 视觉复核')
          this.visionCard(this.intrusion())
          this.sectionTitle('现场确认与恢复')
          this.timeline(this.intrusion(), this.restored(this.intrusion()))
          this.sectionTitle('交班签收')
          this.handoverCard(this.intrusion())
        }.width('100%').padding({ bottom: 24 })
      }.layoutWeight(1).width('100%')
    }.width('100%').height('100%')
      .padding({ left: 18, right: 18, top: 16, bottom: 8 }).backgroundColor('#F8FAFC')
  }

  @Builder statusCard(title: string, value: string, color: string) {
    Column({ space: 5 }) {
      Text(title).fontSize(12).fontColor('#64748B')
      Text(value).fontSize(15).fontWeight(FontWeight.Bold).fontColor(color)
    }.layoutWeight(1).padding(10).backgroundColor('#FFFFFF').borderRadius(10)
  }

  @Builder sectionTitle(title: string) {
    Text(title).fontSize(17).fontWeight(FontWeight.Bold).fontColor('#0F172A').margin({ top: 5 })
  }

  @Builder identityCard(event?: EventRow) {
    Column({ space: 7 }) {
      if (event) {
        Text(this.watch.zone + ' · 会话 ' + event.session + ' · 事件 ' + event.event_id)
          .fontSize(15).fontWeight(FontWeight.Medium)
        Text('首角格 ' + event.first + '，涉及 ' + event.count + ' 格，网关接收 ' + this.receivedAt(event))
          .fontSize(13).fontColor('#475569')
      } else {
        Text('暂无占道记录').fontSize(13).fontColor('#475569')
      }
    }.width('100%').padding(14).backgroundColor('#FFFFFF').borderRadius(12).alignItems(HorizontalAlign.Start)
  }

  @Builder measurementTable(event?: EventRow) {
    Column({ space: 5 }) {
      Row() {
        Text('角格').layoutWeight(1)
        Text('基线 mm').layoutWeight(1)
        Text('占道 mm').layoutWeight(1)
        Text('缩短 mm').layoutWeight(1)
      }
      ForEach(event?.evidence_mm ?? [], (pair: number[], index: number) => {
        Row() {
          Text(String((event?.first ?? 0) + index)).layoutWeight(1)
          Text(String(pair[0])).layoutWeight(1)
          Text(String(pair[1])).layoutWeight(1)
          Text(String(pair[0] - pair[1])).layoutWeight(1).fontColor('#B91C1C')
        }.padding({ top: 4, bottom: 4 })
      }, (_pair: number[], index: number) => String(index))
    }.width('100%').padding(14).backgroundColor('#FFFFFF').borderRadius(12)
  }

  @Builder timeline(event?: EventRow, recovery?: EventRow) {
    Column({ space: 8 }) {
      Text(event?.site_confirmed ? 'ESP32-S3 现场回执已记入原告警 #' + event.event_id :
        event ? '原告警暂无现场确认' : '暂无现场回执').fontSize(13)
      Text(recovery ? '恢复事件 #' + recovery.event_id + ' · 网关接收 ' + this.receivedAt(recovery) :
        '暂无匹配的恢复记录').fontSize(13)
      Text((this.replay ? '记录中的现场终端' : '现场终端') +
        (this.station.online ? '在线' : '离线') + ' · 已收 ' + this.station.received + ' 帧')
        .fontSize(13).fontColor('#475569')
    }.width('100%').padding(14).backgroundColor('#FFFFFF').borderRadius(12).alignItems(HorizontalAlign.Start)
  }

  @Builder visionCard(event?: EventRow) {
    Column({ space: 8 }) {
      if (!event || !event.vision || event.vision.status === 'not_triggered') {
        Text('尚未触发视觉复核：仅服务启动后的真实占道事件会创建 Atlas 任务')
          .fontSize(13).fontColor('#64748B')
      } else {
        Text('任务 ' + (event.vision.job_id ?? '—') + ' · ' + (event.vision.status ?? '—'))
          .fontSize(14).fontWeight(FontWeight.Bold)
          .fontColor(event.vision.status === 'completed' ? '#0F766E' : '#B45309')
        if (event.vision.result) {
          Text('视觉结论：' + (event.vision.result.conclusion ?? '—')).fontSize(13)
          Text('检测框：' + String(event.vision.result.detections?.length ?? 0) +
            ' · 来源：' + (event.vision.result.source ?? '—'))
            .fontSize(12).fontColor('#475569')
          if (event.vision.image_url) {
            Image(gatewayBaseUrl + event.vision.image_url)
              .width('100%').height(180).objectFit(ImageFit.Contain)
              .borderRadius(8).backgroundColor('#F1F5F9')
              .alt('关键帧图像加载失败')
          } else {
            Text('关键帧：暂无归档图像').fontSize(12).fontColor('#B45309')
          }
        } else if (event.vision.last_error) {
          Text('复核失败：' + event.vision.last_error).fontSize(13).fontColor('#B91C1C')
        } else {
          Text('视觉复核中，雷达告警、现场确认和恢复流程继续可用')
            .fontSize(13).fontColor('#475569')
        }
      }
    }.width('100%').padding(14).backgroundColor('#FFFFFF').borderRadius(12).alignItems(HorizontalAlign.Start)
  }

  @Builder handoverCard(event?: EventRow) {
    Column({ space: 8 }) {
      if (!event) {
        Text('暂无原告警，不能签收').fontSize(13).fontColor('#64748B')
      } else if (this.replay) {
        Text('历史回放只读：仅展示记录，不向 Jetson 提交签收').fontSize(13).fontColor('#B45309')
      } else if (event.handover_signed) {
        Text('值守已签收 · ' + this.signedAt(event.handover_signoff?.signed_at))
          .fontSize(14).fontWeight(FontWeight.Bold).fontColor('#0F766E')
        Text('签收记录已由 Jetson 持久化，可重启后按区域、会话号和事件号查询').fontSize(13).fontColor('#475569')
      } else if (event.handover_eligible) {
        Text('测距、现场确认和同会话恢复均已齐全').fontSize(13).fontColor('#0F766E')
        Button(this.signoffBusy ? '提交中' : '交班签收')
          .enabled(!this.signoffBusy).backgroundColor('#0F766E').fontColor('#FFFFFF')
          .onClick(() => { this.submitSignoff(event); })
      } else {
        Text('暂不可签收，缺少：' + this.handoverMissing(event)).fontSize(13).fontColor('#B91C1C')
        Text('网关只在证据齐全时接受签收，避免把未确认或未恢复的告警交给下一班').fontSize(13).fontColor('#475569')
      }
      if (this.signoffNotice.length > 0) {
        Text(this.signoffNotice).fontSize(12).fontColor('#64748B')
      }
    }.width('100%').padding(14).backgroundColor('#FFFFFF').borderRadius(12).alignItems(HorizontalAlign.Start)
  }
}
