// Pixie – връзка с Brave. Свързва се САМО до 127.0.0.1 (асистентът на този компютър), с ключ от config.js.
// Нищо не се праща в интернет. Командите идват от асистента, отговорите се връщат на него.
importScripts("config.js");

const CFG = self.PIXIE_CFG || { port: 8777, token: "" };
let ws = null;
let backoff = 1000;

function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  let sock;
  try {
    sock = new WebSocket(`ws://127.0.0.1:${CFG.port}/brave?token=${encodeURIComponent(CFG.token)}`);
  } catch (e) {
    retry();
    return;
  }
  ws = sock;
  sock.onopen = () => { backoff = 1000; send({ hello: "brave", version: chrome.runtime.getManifest().version }); };
  sock.onmessage = (ev) => handle(ev.data);
  // затварянето на СТАР сокет не бива да пипа новата връзка
  sock.onclose = () => { if (ws === sock) { ws = null; retry(); } };
  sock.onerror = () => { try { sock.close(); } catch (e) {} };
}

function retry() {
  setTimeout(connect, backoff);
  backoff = Math.min(backoff * 2, 30000);
}

function send(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

// събужда service worker-а, ако браузърът го е приспал, и се свързва пак
chrome.alarms.create("pixie-keepalive", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(() => connect());
chrome.runtime.onStartup.addListener(() => connect());
chrome.runtime.onInstalled.addListener(() => connect());
connect();

async function handle(raw) {
  let msg;
  try { msg = JSON.parse(raw); } catch (e) { return; }
  const { id, cmd, args } = msg;
  if (cmd === "ping") { send({ id, ok: true, result: "pong" }); return; }
  try {
    const fn = COMMANDS[cmd];
    if (!fn) throw new Error("unknown command " + cmd);
    const result = await fn(args || {});
    send({ id, ok: true, result });
  } catch (e) {
    send({ id, ok: false, error: String((e && e.message) || e) });
  }
}

// ------------------------------------------------------------------ помощни

async function activeTab() {
  const [t] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (t) return t;
  const all = await chrome.tabs.query({ active: true });
  return all[0];
}

async function tabOf(args) {
  if (args.id) return await chrome.tabs.get(args.id);
  return await activeTab();
}

function short(t) {
  return { id: t.id, index: t.index, windowId: t.windowId, title: t.title || "", url: t.url || "",
           active: !!t.active, audible: !!t.audible, muted: !!(t.mutedInfo && t.mutedInfo.muted) };
}

function waitLoaded(tabId, timeoutMs = 15000) {
  return new Promise((resolve) => {
    let done = false;
    const finish = () => { if (!done) { done = true; chrome.tabs.onUpdated.removeListener(on); resolve(); } };
    const on = (id, info) => { if (id === tabId && info.status === "complete") finish(); };
    chrome.tabs.onUpdated.addListener(on);
    chrome.tabs.get(tabId).then((t) => { if (t.status === "complete") finish(); }).catch(finish);
    setTimeout(finish, timeoutMs);
  });
}

async function run(tabId, func, args = [], world = "ISOLATED") {
  const [r] = await chrome.scripting.executeScript({ target: { tabId }, func, args, world });
  return r ? r.result : null;
}

async function focus(t) {
  await chrome.tabs.update(t.id, { active: true });
  await chrome.windows.update(t.windowId, { focused: true });
}

// ------------------------------------------------------------------ команди

const COMMANDS = {
  async "tabs.list"() {
    const tabs = await chrome.tabs.query({});
    let focusedWin = null;                       // в кой прозорец работи потребителят (active има по един във всеки)
    try { focusedWin = (await chrome.windows.getLastFocused()).id; } catch (e) {}
    return tabs.map((t) => Object.assign(short(t), { focused: t.windowId === focusedWin }));
  },

  async "tabs.activate"({ id }) {
    const t = await chrome.tabs.get(id);
    await focus(t);
    return short(t);
  },

  async "tabs.close"(args) {
    const t = await tabOf(args);
    await chrome.tabs.remove(t.id);
    return short(t);
  },

  async "tabs.open"({ url, wait = true }) {
    const win = await chrome.windows.getLastFocused().catch(() => null);
    const t = await chrome.tabs.create({ url, active: true, windowId: win ? win.id : undefined });
    if (win) await chrome.windows.update(win.id, { focused: true });
    if (wait) await waitLoaded(t.id);
    return short(await chrome.tabs.get(t.id));
  },

  async "tabs.navigate"(args) {
    const t = await tabOf(args);
    await chrome.tabs.update(t.id, { url: args.url, active: true });
    if (args.wait !== false) await waitLoaded(t.id);
    return short(await chrome.tabs.get(t.id));
  },

  async "tabs.back"(args) { const t = await tabOf(args); await chrome.tabs.goBack(t.id); return true; },
  async "tabs.forward"(args) { const t = await tabOf(args); await chrome.tabs.goForward(t.id); return true; },
  async "tabs.reload"(args) { const t = await tabOf(args); await chrome.tabs.reload(t.id); return true; },

  async "page.html"(args) {
    const t = await tabOf(args);
    const html = await run(t.id, () => document.documentElement.outerHTML.slice(0, 3000000));
    return { id: t.id, title: t.title || "", url: t.url || "", html: html || "" };
  },

  async "page.scroll"(args) {
    const t = await tabOf(args);
    return await run(t.id, (dir) => {
      const js = {
        top: () => window.scrollTo({ top: 0, behavior: "smooth" }),
        bottom: () => window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" }),
        down: () => window.scrollBy({ top: innerHeight * 0.8, behavior: "smooth" }),
        up: () => window.scrollBy({ top: -innerHeight * 0.8, behavior: "smooth" }),
      }[dir];
      if (js) js();
      return true;
    }, [args.dir || "down"]);
  },

  async "google.results"(args) {
    const t = await tabOf(args);
    await waitLoaded(t.id);
    return await run(t.id, () => Array.from(document.querySelectorAll("a"))
      .filter((a) => a.querySelector("h3"))
      .map((a) => ({ href: a.href, title: a.querySelector("h3").innerText })));
  },

  // --- видео (Ютуб и всеки друг <video>) – в MAIN света, за да стигне до плейъра на Ютуб
  async "video.volume"(args) {
    const t = await tabOf(args);
    return await run(t.id, (level) => {
      const p = document.getElementById("movie_player");
      if (p && typeof p.setVolume === "function") {
        if (level !== null && level !== undefined) {
          if (p.unMute) p.unMute();
          p.setVolume(Math.max(0, Math.min(100, level)));
        }
        return Math.round(p.getVolume());
      }
      const v = document.querySelector("video");
      if (!v) return null;
      if (level !== null && level !== undefined) { v.muted = false; v.volume = Math.max(0, Math.min(100, level)) / 100; }
      return Math.round(v.volume * 100);
    }, [args.level === undefined ? null : args.level], "MAIN");
  },

  async "video.control"(args) {
    const t = await tabOf(args);
    return await run(t.id, (action, seconds) => {
      const p = document.getElementById("movie_player");
      const v = document.querySelector("video");
      if (action === "pause") { if (p && p.pauseVideo) p.pauseVideo(); else if (v) v.pause(); }
      else if (action === "play") { if (p && p.playVideo) p.playVideo(); else if (v) v.play(); }
      else if (action === "toggle") { if (v) { v.paused ? v.play() : v.pause(); } }
      else if (action === "next") { if (p && p.nextVideo) p.nextVideo(); else { const b = document.querySelector(".ytp-next-button"); if (b) b.click(); } }
      else if (action === "prev") { if (p && p.previousVideo) p.previousVideo(); else if (v) v.currentTime = 0; }
      else if (action === "seek") { if (v) v.currentTime = Math.max(0, v.currentTime + seconds); }
      else if (action === "mute") { if (p && p.mute) p.mute(); else if (v) v.muted = true; }
      else if (action === "unmute") { if (p && p.unMute) p.unMute(); else if (v) v.muted = false; }
      return v ? { paused: v.paused, time: Math.round(v.currentTime) } : null;
    }, [args.action, args.seconds || 0], "MAIN");
  },

  async "youtube.play_first"(args) {
    const t = await tabOf(args);
    await waitLoaded(t.id);
    return await run(t.id, async () => {
      for (let i = 0; i < 40; i++) {
        const a = document.querySelector("ytd-video-renderer a#video-title, a#video-title");
        if (a) { a.click(); return true; }
        await new Promise((r) => setTimeout(r, 200));
      }
      return false;
    });
  },
};
