// Reconnecting WebSocket client. Authenticates with the first message and
// replays missed incident events (?since=<seq>) after a reconnect.

import { token } from "./auth.js";

export function connect(path, { onEvent, onStatus, since } = {}) {
  let socket = null;
  let closed = false;
  let attempt = 0;
  let lastSeq = since ?? null;
  let ping = null;

  const open = () => {
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const url = new URL(`${proto}://${window.location.host}${path}`);
    if (lastSeq !== null) url.searchParams.set("since", lastSeq);
    socket = new WebSocket(url);
    onStatus?.("connecting");
    socket.onopen = () => {
      socket.send(JSON.stringify({ token: token() }));
      attempt = 0;
      ping = setInterval(() => socket.readyState === 1 && socket.send("ping"), 25000);
    };
    socket.onmessage = (msg) => {
      let data;
      try { data = JSON.parse(msg.data); } catch { return; }
      if (data.type === "hello") onStatus?.("live");
      else if (data.type === "error") onStatus?.("error");
      else if (data.type === "event") {
        if (data.seq != null) lastSeq = Math.max(lastSeq ?? 0, data.seq);
        onEvent?.(data);
      }
    };
    socket.onclose = () => {
      clearInterval(ping);
      onStatus?.("offline");
      if (closed) return;
      attempt += 1;
      setTimeout(open, Math.min(1000 * 2 ** attempt, 15000));
    };
  };
  open();
  return { close: () => { closed = true; socket?.close(); } };
}
