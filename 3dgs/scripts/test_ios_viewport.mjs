// Offline layout regression. No platform login, upload, or reconstruction.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFile, mkdtemp } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { dirname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../apps/mobile/dist");
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const profile = await mkdtemp(join(tmpdir(), "splat-ios-viewport-"));
const server = createServer(async (request, response) => {
  try {
    const pathname = new URL(request.url, "http://localhost").pathname;
    const file = resolve(root, `.${pathname === "/" ? "/index.html" : pathname}`);
    assert(file.startsWith(root + sep));
    response.setHeader("Content-Type", file.endsWith(".js") ? "text/javascript" : file.endsWith(".css") ? "text/css" : "text/html");
    response.end(await readFile(file));
  } catch { response.writeHead(404).end(); }
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const chrome = spawn(process.env.CHROME || "/usr/bin/google-chrome", [
  "--headless=new", "--disable-gpu", "--no-proxy-server", "--disable-background-networking",
  "--disable-component-update", "--no-first-run", "--no-default-browser-check",
  "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank",
], { stdio: "ignore" });
let socket;
let sequence = 0;
const pending = new Map();
const command = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++sequence;
  pending.set(id, { resolve, reject });
  socket.send(JSON.stringify({ id, method, params }));
});
async function evaluate(expression) {
  const result = await command("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  assert(!result.exceptionDetails, result.exceptionDetails?.text);
  return result.result.value;
}
try {
  let port;
  for (let attempt = 0; attempt < 100; attempt++) {
    try { port = (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0]; break; }
    catch { await delay(50); }
  }
  assert(port, "Chrome did not start");
  const pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket = new WebSocket(pages.find(page => page.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    const promise = pending.get(message.id);
    if (!promise) return;
    pending.delete(message.id);
    if (message.error) promise.reject(new Error(message.error.message)); else promise.resolve(message.result);
  };
  await command("Page.enable");
  await command("Runtime.enable");
  const sessionKey = "splat-capture-platform-session-v2";
  const session = { platformBaseUrl: "https://neux-omnidata.neuvision.cn/api", username: "3dgs_admin", token: "layout-only", platformApiMode: "platform", customerId: 9 };
  const reports = [];
  for (const authenticated of [false, true]) {
    const { identifier } = await command("Page.addScriptToEvaluateOnNewDocument", { source: `
      localStorage.clear();
      if (${authenticated}) localStorage.setItem(${JSON.stringify(sessionKey)}, ${JSON.stringify(JSON.stringify(session))});
      window.webkit = { messageHandlers: { bridge: {} } };
      window.Capacitor = { PluginHeaders: [
        { name: "CapacitorHttp", methods: [{ name: "request", rtype: "promise" }] },
        { name: "GuidedCapture", methods: [{ name: "startCapture", rtype: "promise" }] }
      ], nativePromise: async () => ({ status: 200, data: [] }) };
      window.fetch = async () => new Response("[]", { headers: { "Content-Type": "application/json" } });
    ` });
    for (const [width, height] of [[320, 568], [375, 667], [390, 844], [428, 926], [844, 390]]) {
      await command("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 3, mobile: true });
      await command("Page.navigate", { url: `http://127.0.0.1:${server.address().port}/` });
      const selector = authenticated ? ".app-shell" : ".login-form";
      for (let n = 0; n < 100 && !await evaluate(`!!document.querySelector('${selector}')`); n++) await delay(50);
      assert(await evaluate(`!!document.querySelector('${selector}')`), `Missing ${selector}`);
      const layout = await evaluate(`(() => {
        const selectors = ${JSON.stringify(authenticated ? [".app-shell", ".topbar", ".topbar > div", ".topbar button", ".capture-hero", ".capture-actions", ".capture-guide", ".action-button", ".bottom-nav"] : [".login-card", ".login-form", ".login-form input", ".login-form button"])};
        return { width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
          scale: visualViewport.scale, rects: selectors.flatMap(selector => [...document.querySelectorAll(selector)].map(el => {
            const r = el.getBoundingClientRect(); return { selector, left: r.left, right: r.right, bottom: r.bottom };
          })) };
      })()`);
      assert.equal(layout.width, width);
      assert(layout.scrollWidth <= width + 1, `Page overflows: ${JSON.stringify({ authenticated, width, layout })}`);
      for (const rect of layout.rects) {
        assert(rect.left >= -1 && rect.right <= width + 1, `Off-screen content: ${JSON.stringify({ authenticated, width, rect })}`);
      }
      if (authenticated) {
        assert(await evaluate("!!document.querySelector('.capture-guide details')"), "The actual App must mount the revised instructions");
        assert.equal(await evaluate("document.querySelector('.capture-guide details').open"), false);
        await evaluate("document.querySelector('.capture-guide summary').click()");
        assert.equal(await evaluate("document.querySelector('.capture-guide details').open"), true);
        const guideText = await evaluate("document.querySelector('.capture-guide').innerText");
        for (const text of ["On the chest.", "About to Down45°", "Near the knee.", "About to the top.45°", "Multi-room connection."])
          assert(guideText.includes(text), "Missing revised visible instruction: " + text);
        assert(!guideText.includes("The waist.") && !guideText.includes("Three phases"));
        assert(await evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "Expanded guide must not overflow");
        await evaluate("document.querySelector('.capture-guide summary').click()");
        assert.equal(await evaluate("document.querySelector('.capture-guide details').open"), false);
        const nav = layout.rects.find(rect => rect.selector === ".bottom-nav");
        assert(Math.abs(nav.bottom - height) <= 1, "Navigation must stay inside the viewport");
      } else {
        assert(await evaluate("parseFloat(getComputedStyle(document.querySelector('input')).fontSize) >= 16"), "iOS focus must not auto-zoom small login fields");
      }
      reports.push({ authenticated, width, height, ...layout });
    }
    await command("Page.removeScriptToEvaluateOnNewDocument", { identifier });
  }
  console.log(JSON.stringify({ result: "PASS", browser: "Chromium iOS bridge mock (not a real WebKit/device check)", cases: reports.length, reports }));
} finally {
  socket?.close();
  chrome.kill();
  server.close();
}
