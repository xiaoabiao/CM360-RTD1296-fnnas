#!/usr/bin/env python3
"""CM360 Fan Control Service for fnOS (RTD1296 hardware PWM3)."""

import glob
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("CM360_FAN_PORT", "18360"))
PKGVAR = os.environ.get("TRIM_PKGVAR", "/tmp/cm360-fan-var")
CONFIG_PATH = os.path.join(PKGVAR, "config.json")

PWM_DIR = "/sys/devices/platform/soc/98000000.bus/980070d0.pwm"
PWM_ENABLE = os.path.join(PWM_DIR, "pwm_enable3")
PWM_DUTY = os.path.join(PWM_DIR, "duty_rate3")

DEFAULT_CONFIG = {
    "mode": "auto",          # "auto" | "manual"
    "manual_speed": 50,      # 0..100
    "interval": 10,          # seconds (5..60)
    "standby_speed": 20,     # speed when all disks standby/unavailable
    "curve": [
        {"temp": 30, "speed": 20},
        {"temp": 38, "speed": 40},
        {"temp": 46, "speed": 70},
        {"temp": 55, "speed": 100},
    ],
}

state_lock = threading.Lock()
config = {}
runtime = {
    "current_speed": 50,
    "max_disk_temp": None,
    "disks": [],
    "last_update": 0,
    "pwm_available": False,
    "error": None,
}
stop_event = threading.Event()


def sanitize_curve(points):
    if not isinstance(points, list) or len(points) < 2:
        return list(DEFAULT_CONFIG["curve"])
    cleaned = []
    for p in points:
        if not isinstance(p, dict):
            continue
        try:
            t = int(round(float(p["temp"])))
            s = int(round(float(p["speed"])))
        except (KeyError, ValueError, TypeError):
            continue
        t = max(20, min(75, t))
        s = max(0, min(100, s))
        cleaned.append({"temp": t, "speed": s})
    if len(cleaned) < 2:
        return list(DEFAULT_CONFIG["curve"])
    cleaned.sort(key=lambda x: x["temp"])
    # deduplicate same temp
    dedup = []
    for p in cleaned:
        if dedup and dedup[-1]["temp"] == p["temp"]:
            dedup[-1]["speed"] = p["speed"]
        else:
            dedup.append(p)
    if len(dedup) < 2:
        return list(DEFAULT_CONFIG["curve"])
    return dedup[:10]


def load_config():
    os.makedirs(PKGVAR, exist_ok=True)
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if saved.get("mode") in ("auto", "manual"):
                cfg["mode"] = saved["mode"]
            if "manual_speed" in saved:
                cfg["manual_speed"] = max(0, min(100, int(saved["manual_speed"])))
            if "interval" in saved:
                cfg["interval"] = max(5, min(60, int(saved["interval"])))
            if "standby_speed" in saved:
                cfg["standby_speed"] = max(0, min(100, int(saved["standby_speed"])))
            if "curve" in saved:
                cfg["curve"] = sanitize_curve(saved["curve"])
        except Exception as e:
            print(f"[warn] load_config failed: {e}", file=sys.stderr)
    return cfg


def save_config(cfg):
    os.makedirs(PKGVAR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_PATH)


def set_pwm_speed(speed_pct):
    """Write 0..100% to rtk-pwm duty_rate3 (clamp 100 -> 99 to avoid driver overflow)."""
    speed_pct = max(0, min(100, int(round(speed_pct))))
    hw_val = 99 if speed_pct >= 100 else speed_pct
    if not os.path.exists(PWM_DUTY):
        return False, "PWM sysfs not found"
    try:
        if os.path.exists(PWM_ENABLE):
            with open(PWM_ENABLE, "w") as f:
                f.write("1\n")
        with open(PWM_DUTY, "w") as f:
            f.write(f"{hw_val}\n")
        return True, None
    except Exception as e:
        return False, str(e)


def read_disk_model(dev_name):
    p = f"/sys/block/{dev_name}/device/model"
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except Exception:
        return ""


def read_disk_temps():
    disks = []
    devs = sorted(glob.glob("/dev/sd[a-z]"))
    for dev in devs:
        name = os.path.basename(dev)
        model = read_disk_model(name)
        info = {"device": dev, "name": name, "model": model or name, "temp": None, "status": "unknown"}
        try:
            res = subprocess.run(
                ["/usr/sbin/smartctl", "-A", "-n", "standby", dev],
                capture_output=True,
                text=True,
                timeout=5,
            )
            out = res.stdout or ""
            if "STANDBY" in out.upper() or res.returncode == 2:
                info["status"] = "standby"
            else:
                temp = None
                for line in out.splitlines():
                    # SMART ID 194 or 190
                    m = re.match(r"^\s*(194|190)\s+\S+.*?\s(\d{1,3})(?:\s*\(|$)", line)
                    if m:
                        val = int(m.group(2))
                        if 5 <= val <= 100:
                            temp = val
                            if m.group(1) == "194":
                                break
                    # NVMe / SCSI style fallback
                    m2 = re.search(r"(?:Current Drive Temperature|Temperature):\s*(\d{1,3})\s*C", line, re.I)
                    if m2 and temp is None:
                        val = int(m2.group(1))
                        if 5 <= val <= 100:
                            temp = val
                if temp is not None:
                    info["temp"] = temp
                    info["status"] = "active"
                else:
                    info["status"] = "no_sensor"
        except Exception as e:
            info["status"] = f"error"
        disks.append(info)
    return disks


def eval_curve(temp, curve):
    if temp <= curve[0]["temp"]:
        return curve[0]["speed"]
    if temp >= curve[-1]["temp"]:
        return curve[-1]["speed"]
    for i in range(len(curve) - 1):
        p0, p1 = curve[i], curve[i + 1]
        if p0["temp"] <= temp <= p1["temp"]:
            dt = p1["temp"] - p0["temp"]
            if dt <= 0:
                return p1["speed"]
            ratio = (temp - p0["temp"]) / float(dt)
            return int(round(p0["speed"] + ratio * (p1["speed"] - p0["speed"])))
    return curve[-1]["speed"]


def apply_control_once(refresh_disks=True):
    disks = read_disk_temps() if refresh_disks else None
    with state_lock:
        if disks is not None:
            runtime["disks"] = disks
            active_temps = [d["temp"] for d in disks if d["temp"] is not None]
            runtime["max_disk_temp"] = max(active_temps) if active_temps else None
            runtime["last_update"] = int(time.time())
        cfg = dict(config)
        max_t = runtime["max_disk_temp"]

    if cfg["mode"] == "manual":
        target = cfg["manual_speed"]
    else:
        if max_t is not None:
            target = eval_curve(max_t, cfg["curve"])
        else:
            target = cfg["standby_speed"]

    ok, err = set_pwm_speed(target)
    with state_lock:
        runtime["current_speed"] = target
        runtime["pwm_available"] = ok
        runtime["error"] = err


def control_loop():
    while not stop_event.is_set():
        try:
            apply_control_once(refresh_disks=True)
        except Exception as e:
            print(f"[error] control_loop: {e}", file=sys.stderr)
        with state_lock:
            interval = config.get("interval", 10)
        stop_event.wait(interval)


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>CM360 风扇调速</title>
<style>
  :root {
    --bg: #0f172a;
    --card: #1e293b;
    --card-border: #334155;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --accent-2: #22c55e;
    --warn: #f59e0b;
    --danger: #ef4444;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg);
    color: var(--text);
    min-height: 100vh;
    padding: 20px;
  }
  .container { max-width: 960px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
  header {
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px;
  }
  .title { display: flex; align-items: center; gap: 10px; font-size: 22px; font-weight: 700; }
  .badge {
    font-size: 12px; padding: 3px 10px; border-radius: 999px;
    background: rgba(56, 189, 248, 0.15); color: var(--accent); border: 1px solid rgba(56, 189, 248, 0.3);
  }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; }
  .card {
    background: var(--card); border: 1px solid var(--card-border);
    border-radius: 14px; padding: 18px;
  }
  .card-title { font-size: 13px; color: var(--muted); margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; }
  .big-val { font-size: 36px; font-weight: 700; letter-spacing: -0.5px; display: flex; align-items: baseline; gap: 6px; }
  .unit { font-size: 15px; color: var(--muted); font-weight: 500; }
  .fan-icon {
    width: 34px; height: 34px; display: inline-block; vertical-align: middle;
    animation: spin 2s linear infinite;
  }
  @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }

  .mode-tabs { display: flex; gap: 10px; }
  .tab-btn {
    flex: 1; padding: 12px 16px; border-radius: 10px; border: 1px solid var(--card-border);
    background: #0f172a; color: var(--muted); font-size: 15px; font-weight: 600; cursor: pointer;
    transition: all 0.2s;
  }
  .tab-btn.active {
    background: rgba(56, 189, 248, 0.18); color: var(--accent); border-color: var(--accent);
  }

  .slider-wrap { display: flex; flex-direction: column; gap: 14px; padding: 8px 0; }
  input[type="range"] {
    width: 100%; height: 8px; border-radius: 999px; background: #334155; outline: none;
    accent-color: var(--accent); cursor: pointer;
  }
  .presets { display: flex; gap: 10px; flex-wrap: wrap; }
  .btn {
    padding: 8px 14px; border-radius: 8px; border: 1px solid var(--card-border);
    background: #0f172a; color: var(--text); font-size: 13px; cursor: pointer; transition: all 0.15s;
  }
  .btn:hover { border-color: var(--accent); color: var(--accent); }
  .btn-primary {
    background: var(--accent); color: #0f172a; border-color: var(--accent); font-weight: 600;
  }
  .btn-primary:hover { opacity: 0.9; color: #0f172a; }

  .disk-list { display: flex; flex-direction: column; gap: 8px; }
  .disk-item {
    display: flex; align-items: center; justify-content: space-between;
    padding: 10px 12px; border-radius: 10px; background: #0f172a; border: 1px solid #1e293b;
  }
  .disk-name { font-weight: 600; font-size: 14px; }
  .disk-model { font-size: 12px; color: var(--muted); }
  .temp-pill {
    font-weight: 700; font-size: 14px; padding: 4px 10px; border-radius: 8px;
    background: rgba(34, 197, 94, 0.15); color: var(--accent-2);
  }
  .temp-pill.warm { background: rgba(245, 158, 11, 0.18); color: var(--warn); }
  .temp-pill.hot { background: rgba(239, 68, 68, 0.18); color: var(--danger); }
  .temp-pill.standby { background: rgba(148, 163, 184, 0.15); color: var(--muted); }

  .curve-box { position: relative; width: 100%; user-select: none; touch-action: none; }
  canvas {
    width: 100%; height: 300px; display: block;
    background: #0b1220; border-radius: 12px; border: 1px solid var(--card-border);
    cursor: crosshair;
  }
  .curve-toolbar {
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap;
    gap: 10px; margin-top: 12px;
  }
  .hint { font-size: 12px; color: var(--muted); }
  .row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .num-input {
    width: 72px; padding: 6px 8px; border-radius: 8px; border: 1px solid var(--card-border);
    background: #0f172a; color: var(--text); font-size: 13px;
  }
  .toast {
    position: fixed; bottom: 20px; right: 20px; padding: 10px 16px; border-radius: 10px;
    background: #22c55e; color: #052e16; font-weight: 600; font-size: 13px;
    opacity: 0; pointer-events: none; transition: opacity 0.25s;
  }
  .toast.show { opacity: 1; }
  .hidden { display: none !important; }
</style>
</head>
<body>
<div class="container">
  <header>
    <div class="title">
      <svg class="fan-icon" id="fanIcon" viewBox="0 0 24 24" fill="none" stroke="#38bdf8" stroke-width="1.8">
        <circle cx="12" cy="12" r="2.2" fill="#38bdf8"/>
        <path d="M12 9.8C12 6.5 14.5 3.5 17 4.5c2 0.8 1.2 4.5-2.8 5.8"/>
        <path d="M14.2 12c3.3 0 6.3 2.5 5.3 5-0.8 2-4.5 1.2-5.8-2.8"/>
        <path d="M12 14.2c0 3.3-2.5 6.3-5 5.3-2-0.8-1.2-4.5 2.8-5.8"/>
        <path d="M9.8 12c-3.3 0-6.3-2.5-5.3-5 0.8-2 4.5-1.2 5.8 2.8"/>
      </svg>
      <span>CM360 风扇调速</span>
      <span class="badge">RTD1296 PWM3</span>
    </div>
    <button class="btn" onclick="refreshStatus()">刷新状态</button>
  </header>

  <div class="grid">
    <div class="card">
      <div class="card-title"><span>当前风扇转速</span><span id="modeBadge">自动</span></div>
      <div class="big-val"><span id="curSpeed">--</span><span class="unit">%</span></div>
    </div>
    <div class="card">
      <div class="card-title"><span>硬盘最高温度</span><span>SMART 监控</span></div>
      <div class="big-val"><span id="maxTemp">--</span><span class="unit">°C</span></div>
    </div>
    <div class="card">
      <div class="card-title"><span>硬盘状态</span><span id="diskCount">0 块</span></div>
      <div class="disk-list" id="diskList"><div class="hint">正在读取硬盘温度...</div></div>
    </div>
  </div>

  <div class="card">
    <div class="card-title"><span>运行模式</span></div>
    <div class="mode-tabs">
      <button class="tab-btn" id="btnAuto" onclick="setMode('auto')">自动温控（按硬盘温度曲线）</button>
      <button class="tab-btn" id="btnManual" onclick="setMode('manual')">手动调速（固定转速）</button>
    </div>
  </div>

  <div class="card hidden" id="manualCard">
    <div class="card-title"><span>手动转速设定</span><span id="manualValText">50%</span></div>
    <div class="slider-wrap">
      <input type="range" id="manualSlider" min="0" max="100" value="50" oninput="onManualInput(this.value)" onchange="saveAll()" />
      <div class="presets">
        <button class="btn" onclick="setManual(0)">停转 (0%)</button>
        <button class="btn" onclick="setManual(20)">静音 (20%)</button>
        <button class="btn" onclick="setManual(50)">均衡 (50%)</button>
        <button class="btn" onclick="setManual(75)">强冷 (75%)</button>
        <button class="btn" onclick="setManual(100)">全速 (100%)</button>
      </div>
    </div>
  </div>

  <div class="card" id="autoCard">
    <div class="card-title">
      <span>温度 - 转速曲线（拖拽圆点调节，双击空白添加点，右键圆点删除点）</span>
    </div>
    <div class="curve-box">
      <canvas id="curveCanvas"></canvas>
    </div>
    <div class="curve-toolbar">
      <div class="row">
        <span class="hint">采样间隔(秒):</span>
        <input class="num-input" type="number" id="intervalInput" min="5" max="60" value="10" onchange="saveAll()" />
        <span class="hint">休眠时转速(%):</span>
        <input class="num-input" type="number" id="standbyInput" min="0" max="100" value="20" onchange="saveAll()" />
      </div>
      <div class="row">
        <button class="btn" onclick="resetCurve()">恢复默认曲线</button>
        <button class="btn btn-primary" onclick="saveAll()">保存并应用</button>
      </div>
    </div>
  </div>
</div>

<div class="toast" id="toast">已保存并生效</div>

<script>
const MIN_T = 20, MAX_T = 70;
const PAD = { l: 48, r: 22, t: 20, b: 36 };

let cfg = {
  mode: "auto",
  manual_speed: 50,
  interval: 10,
  standby_speed: 20,
  curve: [
    { temp: 30, speed: 20 },
    { temp: 38, speed: 40 },
    { temp: 46, speed: 70 },
    { temp: 55, speed: 100 }
  ]
};
let state = { current_speed: 50, max_disk_temp: null, disks: [] };
let dragIdx = -1;

const canvas = document.getElementById("curveCanvas");
const ctx = canvas.getContext("2d");

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 1800);
}

function resizeCanvas() {
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  canvas.width = Math.max(300, Math.floor(rect.width * dpr));
  canvas.height = Math.floor(300 * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  drawCurve();
}

function tToX(t, w) { return PAD.l + ((t - MIN_T) / (MAX_T - MIN_T)) * (w - PAD.l - PAD.r); }
function sToY(s, h) { return h - PAD.b - (s / 100) * (h - PAD.t - PAD.b); }
function xToT(x, w) { return Math.round(MIN_T + ((x - PAD.l) / (w - PAD.l - PAD.r)) * (MAX_T - MIN_T)); }
function yToS(y, h) { return Math.round(((h - PAD.b - y) / (h - PAD.t - PAD.b)) * 100); }

function evalCurve(t) {
  const c = cfg.curve;
  if (t <= c[0].temp) return c[0].speed;
  if (t >= c[c.length - 1].temp) return c[c.length - 1].speed;
  for (let i = 0; i < c.length - 1; i++) {
    if (t >= c[i].temp && t <= c[i + 1].temp) {
      const r = (t - c[i].temp) / (c[i + 1].temp - c[i].temp || 1);
      return Math.round(c[i].speed + r * (c[i + 1].speed - c[i].speed));
    }
  }
  return c[c.length - 1].speed;
}

function drawCurve() {
  const w = canvas.getBoundingClientRect().width;
  const h = 300;
  ctx.clearRect(0, 0, w, h);

  // Grid
  ctx.strokeStyle = "#1e293b";
  ctx.lineWidth = 1;
  ctx.font = "11px sans-serif";
  ctx.fillStyle = "#94a3b8";

  for (let s = 0; s <= 100; s += 20) {
    const y = sToY(s, h);
    ctx.beginPath(); ctx.moveTo(PAD.l, y); ctx.lineTo(w - PAD.r, y); ctx.stroke();
    ctx.fillText(s + "%", 8, y + 4);
  }
  for (let t = MIN_T; t <= MAX_T; t += 10) {
    const x = tToX(t, w);
    ctx.beginPath(); ctx.moveTo(x, PAD.t); ctx.lineTo(x, h - PAD.b); ctx.stroke();
    ctx.fillText(t + "°C", x - 12, h - 12);
  }

  const pts = cfg.curve;
  if (!pts.length) return;

  // Area fill
  ctx.beginPath();
  ctx.moveTo(tToX(MIN_T, w), sToY(pts[0].speed, h));
  pts.forEach(p => ctx.lineTo(tToX(p.temp, w), sToY(p.speed, h)));
  ctx.lineTo(tToX(MAX_T, w), sToY(pts[pts.length - 1].speed, h));
  ctx.lineTo(tToX(MAX_T, w), sToY(0, h));
  ctx.lineTo(tToX(MIN_T, w), sToY(0, h));
  ctx.closePath();
  const grad = ctx.createLinearGradient(0, PAD.t, 0, h - PAD.b);
  grad.addColorStop(0, "rgba(56, 189, 248, 0.32)");
  grad.addColorStop(1, "rgba(56, 189, 248, 0.02)");
  ctx.fillStyle = grad;
  ctx.fill();

  // Curve line
  ctx.beginPath();
  ctx.moveTo(tToX(MIN_T, w), sToY(pts[0].speed, h));
  pts.forEach(p => ctx.lineTo(tToX(p.temp, w), sToY(p.speed, h)));
  ctx.lineTo(tToX(MAX_T, w), sToY(pts[pts.length - 1].speed, h));
  ctx.strokeStyle = "#38bdf8";
  ctx.lineWidth = 2.5;
  ctx.stroke();

  // Live temperature marker
  if (state.max_disk_temp !== null && state.max_disk_temp !== undefined) {
    const ct = Math.max(MIN_T, Math.min(MAX_T, state.max_disk_temp));
    const cs = evalCurve(ct);
    const cx = tToX(ct, w), cy = sToY(cs, h);
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(239, 68, 68, 0.7)";
    ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(cx, PAD.t); ctx.lineTo(cx, h - PAD.b); ctx.stroke();
    ctx.setLineDash([]);
    ctx.beginPath(); ctx.arc(cx, cy, 5, 0, Math.PI * 2);
    ctx.fillStyle = "#ef4444"; ctx.fill();
  }

  // Control points
  pts.forEach((p, idx) => {
    const x = tToX(p.temp, w), y = sToY(p.speed, h);
    ctx.beginPath();
    ctx.arc(x, y, dragIdx === idx ? 9 : 7, 0, Math.PI * 2);
    ctx.fillStyle = dragIdx === idx ? "#f59e0b" : "#38bdf8";
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#0f172a";
    ctx.stroke();

    ctx.fillStyle = "#e2e8f0";
    ctx.font = "11px sans-serif";
    ctx.fillText(`${p.temp}°C / ${p.speed}%`, x - 26, y - 12);
  });
}

function getPos(e) {
  const rect = canvas.getBoundingClientRect();
  const clientX = e.touches ? e.touches[0].clientX : e.clientX;
  const clientY = e.touches ? e.touches[0].clientY : e.clientY;
  return { x: clientX - rect.left, y: clientY - rect.top, w: rect.width, h: 300 };
}

function findPoint(x, y, w, h) {
  for (let i = 0; i < cfg.curve.length; i++) {
    const px = tToX(cfg.curve[i].temp, w), py = sToY(cfg.curve[i].speed, h);
    if (Math.hypot(px - x, py - y) <= 14) return i;
  }
  return -1;
}

function startDrag(e) {
  const { x, y, w, h } = getPos(e);
  dragIdx = findPoint(x, y, w, h);
  if (dragIdx >= 0) { e.preventDefault(); drawCurve(); }
}

function moveDrag(e) {
  if (dragIdx < 0) return;
  e.preventDefault();
  const { x, y, w, h } = getPos(e);
  let t = Math.max(MIN_T, Math.min(MAX_T, xToT(x, w)));
  let s = Math.max(0, Math.min(100, yToS(y, h)));
  if (dragIdx > 0) t = Math.max(cfg.curve[dragIdx - 1].temp + 1, t);
  if (dragIdx < cfg.curve.length - 1) t = Math.min(cfg.curve[dragIdx + 1].temp - 1, t);
  cfg.curve[dragIdx] = { temp: t, speed: s };
  drawCurve();
}

function endDrag() {
  if (dragIdx >= 0) {
    dragIdx = -1;
    drawCurve();
    saveAll();
  }
}

canvas.addEventListener("mousedown", startDrag);
window.addEventListener("mousemove", moveDrag);
window.addEventListener("mouseup", endDrag);
canvas.addEventListener("touchstart", startDrag, { passive: false });
window.addEventListener("touchmove", moveDrag, { passive: false });
window.addEventListener("touchend", endDrag);

canvas.addEventListener("dblclick", (e) => {
  if (cfg.curve.length >= 10) return;
  const { x, y, w, h } = getPos(e);
  const t = Math.max(MIN_T, Math.min(MAX_T, xToT(x, w)));
  const s = Math.max(0, Math.min(100, yToS(y, h)));
  if (cfg.curve.some(p => p.temp === t)) return;
  cfg.curve.push({ temp: t, speed: s });
  cfg.curve.sort((a, b) => a.temp - b.temp);
  drawCurve();
  saveAll();
});

canvas.addEventListener("contextmenu", (e) => {
  e.preventDefault();
  if (cfg.curve.length <= 2) return;
  const { x, y, w, h } = getPos(e);
  const idx = findPoint(x, y, w, h);
  if (idx >= 0) {
    cfg.curve.splice(idx, 1);
    drawCurve();
    saveAll();
  }
});

function renderUI() {
  document.getElementById("curSpeed").textContent = state.current_speed ?? "--";
  document.getElementById("maxTemp").textContent = state.max_disk_temp !== null ? state.max_disk_temp : "--";
  document.getElementById("modeBadge").textContent = cfg.mode === "auto" ? "自动温控" : "手动模式";

  const spd = state.current_speed || 0;
  const icon = document.getElementById("fanIcon");
  icon.style.animationDuration = spd > 0 ? Math.max(0.25, 3.0 - (spd / 100) * 2.7) + "s" : "0s";

  document.getElementById("btnAuto").classList.toggle("active", cfg.mode === "auto");
  document.getElementById("btnManual").classList.toggle("active", cfg.mode === "manual");
  document.getElementById("autoCard").classList.toggle("hidden", cfg.mode !== "auto");
  document.getElementById("manualCard").classList.toggle("hidden", cfg.mode !== "manual");

  document.getElementById("manualSlider").value = cfg.manual_speed;
  document.getElementById("manualValText").textContent = cfg.manual_speed + "%";
  document.getElementById("intervalInput").value = cfg.interval;
  document.getElementById("standbyInput").value = cfg.standby_speed;

  const list = document.getElementById("diskList");
  const disks = state.disks || [];
  document.getElementById("diskCount").textContent = disks.length + " 块";
  if (!disks.length) {
    list.innerHTML = '<div class="hint">未检测到 SATA 硬盘</div>';
  } else {
    list.innerHTML = disks.map(d => {
      let cls = "temp-pill", txt = "--";
      if (d.status === "standby") { cls += " standby"; txt = "休眠"; }
      else if (d.temp !== null) {
        txt = d.temp + "°C";
        if (d.temp >= 50) cls += " hot";
        else if (d.temp >= 42) cls += " warm";
      } else { cls += " standby"; txt = "无数据"; }
      return `<div class="disk-item">
        <div><div class="disk-name">${d.name}</div><div class="disk-model">${d.model}</div></div>
        <span class="${cls}">${txt}</span>
      </div>`;
    }).join("");
  }
  drawCurve();
}

function setMode(m) {
  cfg.mode = m;
  renderUI();
  resizeCanvas();
  saveAll();
}

function onManualInput(v) {
  cfg.manual_speed = parseInt(v, 10);
  document.getElementById("manualValText").textContent = cfg.manual_speed + "%";
}

function setManual(v) {
  cfg.manual_speed = v;
  renderUI();
  saveAll();
}

function resetCurve() {
  cfg.curve = [
    { temp: 30, speed: 20 },
    { temp: 38, speed: 40 },
    { temp: 46, speed: 70 },
    { temp: 55, speed: 100 }
  ];
  drawCurve();
  saveAll();
}

async function saveAll() {
  cfg.interval = parseInt(document.getElementById("intervalInput").value, 10) || 10;
  cfg.standby_speed = parseInt(document.getElementById("standbyInput").value, 10) || 20;
  try {
    const r = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cfg)
    });
    const data = await r.json();
    if (data.config) cfg = data.config;
    if (data.status) state = data.status;
    renderUI();
    showToast("已保存并生效");
  } catch (e) {
    showToast("保存失败");
  }
}

async function refreshStatus() {
  try {
    const r = await fetch("/api/status");
    const data = await r.json();
    if (data.config) cfg = data.config;
    if (data.status) state = data.status;
    renderUI();
  } catch (e) {}
}

window.addEventListener("resize", resizeCanvas);
refreshStatus().then(() => resizeCanvas());
setInterval(refreshStatus, 5000);
</script>
</body>
</html>
"""


class FanHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = INDEX_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/status":
            with state_lock:
                resp = {"config": dict(config), "status": dict(runtime)}
            self._send_json(resp)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path == "/api/config":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                with state_lock:
                    if data.get("mode") in ("auto", "manual"):
                        config["mode"] = data["mode"]
                    if "manual_speed" in data:
                        config["manual_speed"] = max(0, min(100, int(data["manual_speed"])))
                    if "interval" in data:
                        config["interval"] = max(5, min(60, int(data["interval"])))
                    if "standby_speed" in data:
                        config["standby_speed"] = max(0, min(100, int(data["standby_speed"])))
                    if "curve" in data:
                        config["curve"] = sanitize_curve(data["curve"])
                    save_config(config)
                apply_control_once(refresh_disks=False)
                with state_lock:
                    resp = {"ok": True, "config": dict(config), "status": dict(runtime)}
                self._send_json(resp)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, code=400)
        else:
            self.send_error(404)


def main():
    global config
    config = load_config()
    apply_control_once(refresh_disks=True)

    t = threading.Thread(target=control_loop, daemon=True)
    t.start()

    server = ThreadingHTTPServer(("0.0.0.0", PORT), FanHandler)

    def handle_sig(signum, frame):
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    print(f"[cm360-fan] listening on 0.0.0.0:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
