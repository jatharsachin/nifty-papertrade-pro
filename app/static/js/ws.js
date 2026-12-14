import {apiFetch} from "./api.js";
export class MarketWebSocket {
  constructor(onSnapshot, onStatusChange) {
    this.onSnapshot = onSnapshot;
    this.onStatusChange = onStatusChange;
    this.ws = null;
    this.reconnectAttempts = 0;
    this._latestSnapshot = null;
    this._renderScheduled = false;
    this._lastRenderTs = 0;
    this._throttleMs = 105;
  }

  async connect() {
    let session;
    try {
      session = await apiFetch("/api/auth/socket", {method:"POST"});
    } catch {
      setTimeout(() => this.connect(), 5000);
      return;
    }
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = (session.origin || proto+"//"+location.host)+"/ws/market";
    this.ws = new WebSocket(url);

    let heartbeat;
    this.ws.onopen = () => {
      this.ws.send(session.ticket);
      heartbeat = setInterval(() => { if (this.ws.readyState === 1) this.ws.send("ping"); }, 20000);
      this.reconnectAttempts = 0;
      this.onStatusChange?.(true);
    };

    this.ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "market_snapshot" && msg.data) {
          if (msg.data.history) {
            this._latestSnapshot = null;
            this.onSnapshot(msg.data);
            return;
          }
          this._latestSnapshot = msg.data;
          this._scheduleRender();
        }
      } catch {
        // Ignore malformed messages
      }
    };

    this.ws.onclose = (evt) => {
      clearInterval(heartbeat);
      this._latestSnapshot = null;
      this.onStatusChange?.(false);
      if (evt.code === 1008) {
        window.location.href = "/login";
        return;
      }
      this.reconnectAttempts += 1;
      const delay = Math.min(15000, 1000 * Math.pow(1.5, Math.min(this.reconnectAttempts, 6)));
      setTimeout(() => this.connect(), delay);
    };

    this.ws.onerror = () => {
      this.ws?.close();
    };
  }

  _scheduleRender() {
    if (this._renderScheduled) return;
    this._renderScheduled = true;
    const now = performance.now();
    const wait = Math.max(0, this._throttleMs - (now - this._lastRenderTs));
    setTimeout(() => {
      requestAnimationFrame(() => {
        this._renderScheduled = false;
        this._lastRenderTs = performance.now();
        if (this._latestSnapshot) {
          this.onSnapshot(this._latestSnapshot);
        }
      });
    }, wait);
  }
}
