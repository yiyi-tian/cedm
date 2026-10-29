"use strict";
const titles = ["RPS → 客户端", "RPS → 设备管理服务", "设备管理服务 → RPS"];
const panels = document.querySelector("#panels");
const selections = [new Set(), new Set(), new Set()];
const initialized = [false, false, false];
const colors = new Map();
let colorSequence = 0;
let snapshot = { series: [] },
  paused = false,
  frozen = null;
const ns = "http://www.w3.org/2000/svg";
function svg(tag, attributes, text) {
  const element = document.createElementNS(ns, tag);
  for (const [name, value] of Object.entries(attributes))
    element.setAttribute(name, value);
  if (text !== undefined) element.textContent = text;
  return element;
}
function color(id) {
  if (!colors.has(id))
    colors.set(id, `hsl(${(colorSequence++ * 137.508) % 360} 66% 40%)`);
  return colors.get(id);
}
function label(s) {
  return `${s.local_ip}:${s.local_port} → ${s.remote_ip}:${s.remote_port} · ${s.epoch.slice(0, 6)} / ${s.connection_id}`;
}
function render() {
  panels.replaceChildren();
  const alive = new Set(snapshot.series.map((s) => s.id));
  for (const id of colors.keys()) if (!alive.has(id)) colors.delete(id);
  selections.forEach((set) => {
    for (const id of set) if (!alive.has(id)) set.delete(id);
  });
  const allTimes = snapshot.series.flatMap((s) =>
    s.points.map(
      (p) =>
        Math.min(
          p.end_unix_ns,
          p.start_unix_ns + (p.coverage_end_ns - p.start_ns),
        ) / 1e6,
    ),
  );
  const latest = snapshot.time_unix_ns
    ? snapshot.time_unix_ns / 1e6
    : allTimes.length
      ? allTimes.reduce((a, b) => Math.max(a, b), 0)
      : Date.now();
  const end = paused ? frozen : latest;
  const start = end - Number(document.querySelector("#range").value) * 1000;
  const query = document.querySelector("#filter").value.toLowerCase();
  titles.forEach((title, direction) => {
    const rows = snapshot.series
      .filter((s) => s.direction === direction)
      .sort((a, b) => b.first_ns - a.first_ns);
    if (!initialized[direction] && rows.length) {
      rows.slice(0, 10).forEach((s) => selections[direction].add(s.id));
      initialized[direction] = true;
    }
    const visible = rows.filter((s) => label(s).toLowerCase().includes(query));
    const chosen = visible.filter((s) => selections[direction].has(s.id));
    const panel = document.createElement("section");
    panel.className = "panel";
    const heading = document.createElement("h2");
    heading.textContent = title;
    panel.append(heading);
    const sub = document.createElement("p");
    sub.className = "subtitle";
    sub.textContent = `已观察 ${rows.length} 条连接 · 当前显示 ${chosen.length} 条 · 纵轴：重传事件次数（次） · 窗口：${[...new Set(rows.map((s) => s.window_seconds))].join(" / ") || 5} 秒`;
    panel.append(sub);
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "尚未观察到重传连接";
      panel.append(empty);
    } else {
      const chart = svg("svg", {
        viewBox: "0 0 1100 280",
        class: "plot",
        role: "img",
        "aria-label": title + " TCP 重传次数",
      });
      const maxCount = chosen.reduce(
        (max, s) =>
          s.points.reduce(
            (m, p) =>
              p.end_unix_ns / 1e6 >= start && p.start_unix_ns / 1e6 <= end
                ? Math.max(m, p.count)
                : m,
            max,
          ),
        1,
      );
      const top = Math.ceil(maxCount);
      const x = (t) => 65 + ((t - start) / (end - start)) * 1010,
        y = (n) => 235 - (n / top) * 195;
      const ticks = [
        ...new Set([
          0,
          Math.ceil(top / 4),
          Math.ceil(top / 2),
          Math.ceil((top * 3) / 4),
          top,
        ]),
      ];
      ticks.forEach((n) => {
        chart.append(
          svg("line", {
            x1: 65,
            y1: y(n),
            x2: 1075,
            y2: y(n),
            stroke: "#e7edf3",
          }),
        );
        chart.append(
          svg(
            "text",
            {
              x: 55,
              y: y(n) + 4,
              "text-anchor": "end",
              fill: "#617388",
              "font-size": 12,
            },
            n,
          ),
        );
      });
      for (let i = 0; i <= 4; i++) {
        const t = start + ((end - start) * i) / 4;
        chart.append(
          svg(
            "text",
            {
              x: x(t),
              y: 260,
              "text-anchor": "middle",
              fill: "#617388",
              "font-size": 12,
            },
            new Date(t).toLocaleTimeString(),
          ),
        );
      }
      chosen.forEach((s) => {
        let previous = null;
        s.points.forEach((p) => {
          const t =
            (p.complete
              ? p.end_unix_ns
              : p.start_unix_ns + (p.coverage_end_ns - p.start_ns)) / 1e6;
          if (t < start || t > end || !p.valid) {
            previous = null;
            return;
          }
          if (previous && p.index === previous.index + 1)
            chart.append(
              svg("line", {
                x1: previous.x,
                y1: previous.y,
                x2: x(t),
                y2: y(p.count),
                stroke: color(s.id),
                "stroke-width": 2,
                "stroke-dasharray": p.complete ? "" : "5 4",
              }),
            );
          const point = svg("circle", {
            cx: x(t),
            cy: y(p.count),
            r: 4,
            fill: p.complete ? color(s.id) : "white",
            stroke: color(s.id),
            "stroke-width": 2,
          });
          point.append(
            svg(
              "title",
              {},
              `${label(s)}\n${new Date(p.start_unix_ns / 1e6).toLocaleTimeString()}–${new Date(p.end_unix_ns / 1e6).toLocaleTimeString()}\n${p.count} 次 · ${p.complete ? "窗口已结束" : "窗口进行中"}\n覆盖 ${((p.coverage_end_ns - p.coverage_start_ns) / 1e9).toFixed(2)} 秒`,
            ),
          );
          chart.append(point);
          previous = { index: p.index, x: x(t), y: y(p.count) };
        });
      });
      panel.append(chart);
    }
    const legend = document.createElement("div");
    legend.className = "legend";
    visible.forEach((s) => {
      const item = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.checked = selections[direction].has(s.id);
      check.onchange = () => {
        check.checked
          ? selections[direction].add(s.id)
          : selections[direction].delete(s.id);
        render();
      };
      item.append(check);
      const swatch = document.createElement("span");
      swatch.className = "swatch";
      swatch.style.background = color(s.id);
      item.append(swatch);
      item.append(
        document.createTextNode(
          label(s) +
            (s.valid
              ? ""
              : ` · 数据不完整：已接收至少 ${s.points.reduce((n, p) => n + p.count, 0)} 次（不连线）`),
        ),
      );
      legend.append(item);
    });
    panel.append(legend);
    panels.append(panel);
  });
}
document.querySelector("#pause").onclick = () => {
  paused = !paused;
  const times = snapshot.series.flatMap((s) =>
    s.points.map(
      (p) => (p.start_unix_ns + p.coverage_end_ns - p.start_ns) / 1e6,
    ),
  );
  frozen = snapshot.time_unix_ns
    ? snapshot.time_unix_ns / 1e6
    : times.length
      ? times.reduce((a, b) => Math.max(a, b), 0)
      : Date.now();
  document.querySelector("#pause").textContent = paused
    ? "恢复自动滚动"
    : "暂停自动滚动";
  render();
};
for (const id of ["range", "filter"])
  document.querySelector("#" + id).oninput = render;
async function refresh() {
  try {
    const response = await fetch("/api/snapshot");
    if (!response.ok) throw Error(response.status);
    snapshot = await response.json();
    const status = document.querySelector("#status");
    status.textContent = snapshot.status;
    status.className = !snapshot.connected || snapshot.stale ? "warning" : "";
    render();
  } catch (error) {
    document.querySelector("#status").textContent =
      "展示接口不可用：" + error.message;
  } finally {
    setTimeout(refresh, 1000);
  }
}
refresh();
