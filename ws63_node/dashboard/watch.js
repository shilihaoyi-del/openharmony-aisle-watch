"use strict";

const embedded = new URLSearchParams(window.location.search).get("embed") === "1";
if (embedded) document.documentElement.dataset.display = "embedded";

const get = (name) => document.getElementById("watch-" + name);
const update = (name, value) => { get(name).textContent = value; };
const labels = {
  calibrating: "正在建立基线", clear: "通道正常", occupied: "占道", unknown: "可见性不足",
  heartbeat: "心跳", baseline: "基线就绪", intrusion: "占道", restored: "通道恢复",
  blind: "缺测确认"
};
const unavailableLabels = {
  unavailable: "暂无监测数据",
  stopped: "监测已停止",
  awaiting_report: "等待首份报告",
  stale: "实时数据已过期"
};
const number = new Intl.NumberFormat("zh-CN");
const distance = (mm) => mm ? (mm / 1000).toFixed(2) + " m" : "缺测";
const timeLabel = (timestamp) => timestamp ? new Date(timestamp * 1000).toLocaleString("zh-CN") : "—";
let selected = (new URLSearchParams(window.location.search).get("key") || "").replace(":", "/") || null;
let lastEventList = null;
let zone = new URLSearchParams(window.location.search).get("zone") || "";
let zoneSignature = "";

get("zone").onchange = (event) => {
  zone = event.target.value;
  selected = lastEventList = null;
  render(null);
  renderStation(null);
};

function renderZones(data) {
  if (!data.zones.some((item) => item.id === zone)) zone = data.default;
  get("zones").hidden = data.zones.length <= 1;
  const signature = JSON.stringify(data.zones);
  if (signature !== zoneSignature) {
    zoneSignature = signature;
    get("zone").replaceChildren(...data.zones.map((item) => {
      const option = document.createElement("option");
      option.value = item.id;
      const status = labels[item.state] || "暂无实时报告";
      option.textContent = item.name + " · " + status + (item.pending ? " · 待确认" : "");
      return option;
    }));
  }
  get("zone").value = zone;
}

function renderEvents(state) {
  const events = state ? state.events : [];
  const keyFor = (event) => event.session + "/" + event.event_id;
  const signature = events.map((event) => keyFor(event) + ":" + event.site_confirmed + ":" + event.site_pending).join(",");
  get("empty").hidden = events.length > 0;
  if (lastEventList !== signature) {
    lastEventList = signature;
    const list = get("events");
    list.replaceChildren();
    for (const event of events) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.key = keyFor(event);
      let acknowledgement = "";
      if (event.kind === "intrusion") {
        acknowledgement = event.site_confirmed ? "　已确认" : event.site_pending ? "　待确认" : "　未确认";
      }
      button.textContent = labels[event.kind] + "　#" + event.event_id + acknowledgement;
      button.onclick = () => { selected = keyFor(event); renderEvents(state); };
      item.append(button);
      list.append(item);
    }
  }
  if (!events.some((event) => keyFor(event) === selected)) selected = null;
  const event = events.find((entry) => keyFor(entry) === selected) || events[0];
  for (const button of get("events").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(Boolean(event && button.dataset.key === keyFor(event))));
  }
  get("evidence").replaceChildren();
  get("table").hidden = !(event && Array.isArray(event.evidence_mm) && event.evidence_mm.length);
  if (!event) {
    update("detail", "选择一条事件，查看基线和当前测距。");
    renderVision(null, events);
    return;
  }
  const span = event.count ? " · 区段 " + event.count + " 格 · 上传 " + (event.evidence_mm || []).length + " 格" : "";
  const latency = event.capture_age_ms === null ? "" : " · 触发帧到接收 " + event.capture_age_ms + " ms";
  update("detail", labels[event.kind] + " #" + event.event_id + span + latency);
  (event.evidence_mm || []).forEach(([before, after], index) => {
    const angle = ((event.first + index + .5) / 72 - .5) * state.width_deg;
    const row = get("evidence").insertRow();
    row.insertCell().textContent = angle.toFixed(1) + "°";
    row.insertCell().textContent = distance(before);
    row.insertCell().textContent = distance(after);
  });
  renderVision(event, events);
}

function renderVision(event, events) {
  let vision = null;
  let assocLabel = "";
  let assocLink = "";
  if (event) {
    if (event.kind === "intrusion") {
      vision = event.vision;
    } else if (event.kind === "restored") {
      // 同区域、同会话中，intrusion.recovery_event_id 指向本 restored 事件
      const intrusion = (events || []).find((entry) => entry.kind === "intrusion" &&
        entry.session === event.session && entry.recovery_event_id === event.event_id);
      if (intrusion) {
        vision = intrusion.vision;
        assocLabel = "关联占道 #" + intrusion.event_id + " 的现场视觉证据";
        assocLink = "/watch?zone=" + encodeURIComponent(zone) + "&key=" + intrusion.session + ":" + intrusion.event_id;
      }
    }
  }
  const assoc = get("vision-assoc");
  if (assocLabel) {
    assoc.textContent = assocLabel;
    assoc.hidden = false;
  } else {
    assoc.hidden = true;
  }
  const link = get("vision-link");
  if (assocLink) {
    link.href = assocLink;
    link.hidden = false;
  } else {
    link.removeAttribute("href");
    link.hidden = true;
  }
  const status = vision && vision.status || "not_triggered";
  const labels = {not_triggered: "未触发", queued: "排队中", submitted: "已提交", running: "推理中",
    completed: "已完成", failed: "失败", disabled: "未配置"};
  update("vision-status", labels[status] || status);
  get("vision-status").dataset.tone = status === "completed" ? "live" : status === "failed" ? "error" : "";
  update("vision-job", vision && vision.job_id || "—");
  const result = vision && vision.result;
  update("vision-captured", result && result.captured_at ? timeLabel(result.captured_at) : "—");
  update("vision-detections", result && Array.isArray(result.detections) ? String(result.detections.length) : "—");
  let summary;
  if (event && event.kind === "restored" && !vision) {
    summary = "当前记录中未找到关联占道事件。";
  } else if (!vision || status === "not_triggered") {
    summary = "仅真实 intrusion 事件触发，心跳、基线、恢复和历史回放不会创建任务。";
  } else if (status === "completed") {
    summary = (result.conclusion || "Atlas 已返回视觉结论") +
      (result.source ? " · 来源 " + result.source : "");
  } else if (status === "failed") {
    summary = "Atlas 复核失败：" + (vision.last_error || "请查看任务日志");
  } else if (status === "disabled") {
    summary = "未配置 Atlas 地址，雷达与现场确认流程仍可用。";
  } else {
    summary = "视觉复核中，原雷达事件和 ESP32 回执继续可用。";
  }
  update("vision-summary", summary);
  const image = get("vision-image");
  if (result && vision.image_url) {
    image.src = vision.image_url + "?job=" + encodeURIComponent(vision.job_id);
    image.hidden = false;
  } else {
    image.removeAttribute("src");
    image.hidden = true;
  }
}

function render(data, failed = false) {
  const latest = data && data.latest;
  const live = Boolean(latest && data.monitoring_status === "live" && !failed);
  const state = live ? latest.state : "";
  const status = failed ? "界面连接中断" : live ? labels[state] :
    unavailableLabels[data && data.monitoring_status] || "暂无监测数据";
  update("state", status);
  get("state").dataset.state = state;
  update("link", live ? "SLE 在线" : "无实时报告");
  const stationOnline = data && data.site_station_online;
  const awaitingConfirmation = live && data.events.some((event) => event.site_pending);
  update("station", !stationOnline ? "现场确认终端离线" :
    awaitingConfirmation ? "现场确认终端在线 · 按下 BOOT 确认占道" : "现场确认终端在线");
  get("link").dataset.tone = live ? "live" : "";
  const waiting = data && data.stage === "sender" ? "正在等待感知端握手。" :
    "正在等待接收端通过星闪回传心跳。";
  update("reason", live ? ({
    calibrating: "保持通道原状，等待稳定的测距基线。",
    occupied: data.detect_range_m ?
      "已确认 " + data.detect_range_m + " 米内有物体，本次占道持续记录至通道恢复。" :
      "已确认通道内出现持续的近距变化。",
    clear: "未检测到持续的近距变化。",
    unknown: "能够观测的基线不足，等待重新确认。"
  })[state] : data && data.error ? data.error :
    data && data.running ? waiting : embedded ? "显示上次监测记录。" : "静态监测适用于固定机架。");
  update("baseline", latest ? latest.valid_baseline + " / " + latest.roi_count : "—");
  update("observed", latest && latest.fresh ? latest.observed + " / " + latest.valid_baseline : "—");
  update("scans", latest ? number.format(latest.scans) : "—");
  update("bytes", latest ? number.format(data.received_bytes) + " B" : "—");
  update("full", latest && latest.scans ? number.format(data.same_rate_full_bytes) + " B" : "—");
  update("frames", latest ? data.received_reports + " / " + data.missing_reports : "—");
  update("last", latest ? "最近报告 · " + labels[latest.kind] + " · 序号 " + latest.seq : "");
  renderEvents(data);
}

async function refresh() {
  const load = async (url) => {
    const response = await fetch(url, {cache: "no-store"});
    if (!response.ok) throw new Error("request failed");
    return response.json();
  };
  try {
    renderZones(await load("/api/zones"));
  } catch {
    // Keep the last available region and retry on the next refresh.
  }
  const requested = zone;
  const query = requested ? "?zone=" + encodeURIComponent(requested) : "";
  const [watch, station] = await Promise.allSettled([load("/api/watch" + query), load("/api/station" + query)]);
  if (requested === zone) {
    render(watch.value, watch.status === "rejected");
    renderStation(station.value);
  }
  setTimeout(refresh, 750);
}

function renderStation(station) {
  update("usb-status", !station ? "页面接收中断" : station.online ? "正在接收" : "终端离线");
  get("usb-status").dataset.tone = station && station.online ? "live" : "";
  update("usb-port", station && station.port || "—");
  update("usb-total", station ? number.format(station.received) : "—");
  const ack = station && station.last_ack;
  update("usb-ack", ack ? "事件 #" + ack.event_id + (ack.accepted ? " · 已确认" : " · 未匹配") : "等待确认报文");
  const frames = station ? station.frames : [];
  get("usb-empty").hidden = frames.length > 0;
  const entries = frames.map((frame) => {
    const row = document.createElement("li");
    const sequence = document.createElement("span");
    const message = document.createElement("code");
    sequence.textContent = "#" + frame.number;
    message.textContent = frame.line;
    row.append(sequence, message);
    return row;
  });
  get("usb-frames").replaceChildren(...entries);
}

refresh();
