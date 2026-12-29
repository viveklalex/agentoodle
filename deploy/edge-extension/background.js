// Minimal MV3 relay connecting an existing Edge/Chrome profile to a local Agentoodle WebSocket.
// Uses chrome.tabs + chrome.debugger on loopback only (127.0.0.1).
const DEFAULT_RELAY_URL = "ws://127.0.0.1:9223";
let socket = null;
let reconnectTimer = null;

async function getRelayUrl() {
  try {
    const data = await chrome.storage.local.get("relayUrl");
    return data.relayUrl || DEFAULT_RELAY_URL;
  } catch {
    return DEFAULT_RELAY_URL;
  }
}

async function handleCommand(msg) {
  const { id, cmd, params = {} } = msg;
  try {
    if (cmd === "list_tabs") {
      const tabs = await chrome.tabs.query({});
      return { id, ok: true, result: tabs.map((t) => ({ id: t.id, url: t.url, title: t.title, active: t.active })) };
    }
    if (cmd === "navigate") {
      const url = String(params.url || "");
      if (!url) throw new Error("Missing url");
      if (params.tabId) {
        const tab = await chrome.tabs.update(params.tabId, { url, active: true });
        return { id, ok: true, result: { id: tab.id, url: tab.url, title: tab.title } };
      }
      const tab = await chrome.tabs.create({ url, active: true });
      return { id, ok: true, result: { id: tab.id, url: tab.url, title: tab.title } };
    }
    if (cmd === "cdp") {
      const tabId = params.tabId;
      const method = params.method;
      const cdpParams = params.params || {};
      if (!tabId || !method) throw new Error("Missing tabId or method");
      try {
        await chrome.debugger.attach({ tabId }, "1.3");
      } catch (e) {
        if (!String(e?.message || e).includes("Already attached")) throw e;
      }
      const res = await chrome.debugger.sendCommand({ tabId }, method, cdpParams);
      return { id, ok: true, result: res };
    }
    return { id, ok: false, error: `Unknown command: ${cmd}` };
  } catch (err) {
    return { id, ok: false, error: String(err?.message || err) };
  }
}

async function connect() {
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const url = await getRelayUrl();
  try {
    socket = new WebSocket(url);
  } catch {
    scheduleReconnect();
    return;
  }
  socket.onmessage = async (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    const reply = await handleCommand(msg);
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify(reply));
    }
  };
  socket.onclose = () => scheduleReconnect();
  socket.onerror = () => {
    try { socket.close(); } catch {}
  };
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, 2000);
}

chrome.runtime.onInstalled.addListener(() => connect());
chrome.runtime.onStartup.addListener(() => connect());
connect();
