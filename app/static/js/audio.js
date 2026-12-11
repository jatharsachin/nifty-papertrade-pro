import { loadPrefs, savePref } from "./api.js";

class AudioAlerts {
  constructor() {
    this.enabled = loadPrefs().audioEnabled !== false;
    this.ctx = null;
  }

  toggle() {
    this.enabled = !this.enabled;
    savePref("audioEnabled", this.enabled);
    return this.enabled;
  }

  _beep(freq, durationMs, type = "sine", delaySec = 0) {
    if (!this.enabled) return;
    try {
      if (!this.ctx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return;
        this.ctx = new AC();
      }
      const now = this.ctx.currentTime + delaySec;
      const osc = this.ctx.createOscillator();
      const gain = this.ctx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, now);
      gain.gain.setValueAtTime(0.08, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + durationMs / 1000);
      osc.connect(gain);
      gain.connect(this.ctx.destination);
      osc.start(now);
      osc.stop(now + durationMs / 1000);
    } catch {}
  }

  playOrderFill() {
    this._beep(660, 90, "sine", 0);
    this._beep(880, 120, "sine", 0.08);
  }

  playSlHit() {
    this._beep(320, 140, "triangle", 0);
    this._beep(240, 180, "triangle", 0.12);
  }

  playTargetHit() {
    this._beep(587, 90, "sine", 0);
    this._beep(784, 90, "sine", 0.09);
    this._beep(1046, 160, "sine", 0.18);
  }

  playKillSwitch() {
    this._beep(220, 200, "sawtooth", 0);
    this._beep(180, 260, "sawtooth", 0.22);
  }
}

export const audioAlerts = new AudioAlerts();
