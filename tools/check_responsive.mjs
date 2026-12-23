// Kiểm tra tràn bố cục của các trang chính ở nhiều độ rộng màn hình (NFR10, Phụ lục C).
//
// Cách chạy (cần Node 22+ và Google Chrome; máy chủ phát triển đang chạy):
//   python manage.py runserver
//   node tools/check_responsive.mjs --login lan.pham --password <mật khẩu demo trong README>
// Tùy chọn: --base http://127.0.0.1:8000  --widths 375,768,1366  --out outputs/responsive
//           --chrome "C:\Program Files\Google\Chrome\Application\chrome.exe"
//
// Với mỗi trang và mỗi độ rộng, script đo phần nội dung rộng hơn khung nhìn (tràn trang)
// và liệt kê phần tử vượt ra ngoài thẻ (.card) hoặc ngoài khung nhìn, bỏ qua phần tử nằm trong
// vùng được thiết kế để cuộn ngang (overflow-x: auto/scroll/hidden). Trang có lỗi được chụp ảnh.
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((pairs, value, i, all) => (value.startsWith("--") ? [...pairs, [value.slice(2), all[i + 1]]] : pairs), [])
);
const BASE = (args.base || "http://127.0.0.1:8000").replace(/\/$/, "");
const WIDTHS = (args.widths || "375,768,1366").split(",").map(Number);
const OUT = args.out || "outputs/responsive";
const CHROME = args.chrome || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const PORT = Number(args.port || 9333);
if (!args.login || !args.password) {
  console.error("Thiếu --login hoặc --password.");
  process.exit(2);
}

const CHECK = `(() => {
  const vw = document.documentElement.clientWidth;
  const pageOverflow = document.documentElement.scrollWidth - vw;
  const clipped = (el, stop) => {
    for (let a = el.parentElement; a && a !== stop; a = a.parentElement) {
      const ox = getComputedStyle(a).overflowX;
      if (ox === 'auto' || ox === 'scroll' || ox === 'hidden' || ox === 'clip') return true;
    }
    return false;
  };
  const label = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.classList.length) s += '.' + [...el.classList].slice(0, 3).join('.');
    const t = (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 40);
    return t ? s + ' "' + t + '"' : s;
  };
  const issues = [];
  for (const card of document.querySelectorAll('.card')) {
    const cr = card.getBoundingClientRect();
    if (!cr.width) continue;
    for (const el of card.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height || getComputedStyle(el).position === 'fixed') continue;
      if (r.right > cr.right + 1 && !clipped(el, card)) issues.push({ kind: 'tràn khỏi thẻ', el: label(el), by: Math.round(r.right - cr.right) });
    }
  }
  for (const el of document.body.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(el).position === 'fixed') continue;
    if (r.right > vw + 1 && !clipped(el, document.body)) issues.push({ kind: 'vượt khung nhìn', el: label(el), by: Math.round(r.right - vw) });
  }
  const seen = new Set();
  const unique = issues.filter((i) => !seen.has(i.kind + i.el) && seen.add(i.kind + i.el));
  return { url: location.pathname, vw, pageOverflow, count: unique.length, issues: unique.slice(0, 6) };
})()`;

const profile = fs.mkdtempSync(path.join(os.tmpdir(), "taskflow-responsive-"));
const chrome = spawn(CHROME, [
  "--headless=new", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`,
  "--no-first-run", "--disable-gpu", "--hide-scrollbars", "about:blank",
], { stdio: "ignore" });

let version;
for (let i = 0; i < 50 && !version; i++) {
  try { version = await (await fetch(`http://127.0.0.1:${PORT}/json/version`)).json(); }
  catch { await new Promise((r) => setTimeout(r, 200)); }
}
const ws = new WebSocket(version.webSocketDebuggerUrl);
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
let nextId = 1;
const pending = new Map();
const listeners = [];
ws.onmessage = (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    const { resolve, reject } = pending.get(msg.id);
    pending.delete(msg.id);
    msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result);
  } else if (msg.method) listeners.forEach((fn) => fn(msg));
};
const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
  const id = nextId++;
  pending.set(id, { resolve, reject });
  ws.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
});
const { targetId } = await send("Target.createTarget", { url: "about:blank" });
const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
const page = (method, params) => send(method, params, sessionId);
await page("Page.enable");
const loaded = () => new Promise((resolve) => {
  const fn = (msg) => {
    if (msg.sessionId === sessionId && msg.method === "Page.loadEventFired") {
      listeners.splice(listeners.indexOf(fn), 1);
      resolve();
    }
  };
  listeners.push(fn);
});
const open = async (url) => { const done = loaded(); await page("Page.navigate", { url }); await done; };
const evaluate = async (expression) => (await page("Runtime.evaluate", { expression, returnByValue: true })).result.value;

try {
  await page("Emulation.setDeviceMetricsOverride", { width: 1366, height: 900, deviceScaleFactor: 1, mobile: false });
  await open(`${BASE}/accounts/login/`);
  const submitted = loaded();
  await evaluate(`(() => {
    document.querySelector('input[name=username]').value = ${JSON.stringify(args.login)};
    document.querySelector('input[name=password]').value = ${JSON.stringify(args.password)};
    document.querySelector('form button[type=submit]').click();
  })()`);
  await submitted;
  if ((await evaluate("location.pathname")).startsWith("/accounts/login")) throw new Error("Đăng nhập không thành công.");

  await open(`${BASE}/projects/`);
  const projectUrl = await evaluate(`[...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href')).find(h => /^\\/projects\\/\\d+\\/$/.test(h))`);
  await open(`${BASE}/tasks/`);
  const taskUrl = await evaluate(`[...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href')).find(h => /^\\/tasks\\/\\d+\\/$/.test(h))`);
  const pages = [
    ["Bảng điều khiển", "/"],
    ["Danh sách dự án", "/projects/"],
    ["Bảng Kanban của dự án", `${projectUrl}kanban/`],
    ["Danh sách công việc", "/tasks/"],
    ["Việc của tôi", "/tasks/mine/"],
    ["Chi tiết công việc", taskUrl],
    ["Lịch công việc", "/tasks/calendar/"],
    ["Báo cáo", "/reports/"],
    ["Thông báo", "/notifications/"],
  ];

  fs.mkdirSync(OUT, { recursive: true });
  for (const width of WIDTHS) {
    await page("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: width < 768 });
    for (const [name, url] of pages) {
      await open(BASE + url);
      await new Promise((r) => setTimeout(r, 1500)); // chờ biểu đồ và lịch vẽ xong
      const r = await evaluate(CHECK);
      const verdict = r.pageOverflow > 1 || r.issues.some((i) => i.by > 1) ? "KHÔNG ĐẠT" : "Đạt";
      console.log(`${String(width).padStart(4)} px | ${name.padEnd(22)} | tràn trang ${String(r.pageOverflow).padStart(3)} px | ${verdict}`);
      for (const i of r.issues.filter((i) => i.by > 1).slice(0, 3)) console.log(`         - ${i.kind} ${i.by} px: ${i.el}`);
      if (verdict !== "Đạt") {
        const shot = await page("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
        fs.writeFileSync(path.join(OUT, `${width}px_${url.replace(/\W+/g, "_") || "home"}.png`), Buffer.from(shot.data, "base64"));
      }
    }
  }
} finally {
  await send("Target.closeTarget", { targetId }).catch(() => {});
  ws.close();
  chrome.kill();
}
