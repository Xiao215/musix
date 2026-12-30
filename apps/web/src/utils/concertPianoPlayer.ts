import type { PreviewPlan, PreviewPlanNote, PreviewPlanPedal } from "@musix/music-core";

interface ScheduledNote {
  midi: number;
  onsetSec: number;
  effectiveEndSec: number;
  velocity: number;
}

interface PianoEngineInstance {
  start(ev: { note: number; time: number; duration: number; velocity: number }): void;
  stop(): void;
}

/**
 * Real multi-sampled Concert Grand Piano WebAudio playback engine powered by
 * smplr's SplendidGrandPiano (with warm Concert Hall Reverb + CacheStorage).
 *
 * Uses a rock-solid lookahead scheduler so 100-bar concert pieces play with zero
 * pitch distortion across 0.7x/0.85x/1.0x tempos, true sustain-pedal prolongation,
 * instant seeking, and smooth 60fps playhead updates.
 */
export class ConcertPianoPlayer {
  private ctx: AudioContext | null = null;
  private piano: PianoEngineInstance | null = null;
  private loadingPromise: Promise<boolean> | null = null;
  private engineName = "Splendid Concert Grand";
  private failedToLoad = false;

  private notes: ScheduledNote[] = [];
  private durationSec = 0;
  private playing = false;
  private rate = 1.0;
  private songAnchorSec = 0;
  private ctxAnchorSec = 0;
  private nextNoteIdx = 0;
  private schedulerId: number | null = null;
  private rafId: number | null = null;

  private loopEnabled = false;
  private loopStartSec = 0;
  private loopEndSec = 0;

  private onTimeUpdate?: (sec: number) => void;
  private onEnded?: () => void;

  setCallbacks(cbs: { onTimeUpdate?: (sec: number) => void; onEnded?: () => void }) {
    this.onTimeUpdate = cbs.onTimeUpdate;
    this.onEnded = cbs.onEnded;
  }

  getEngineName(): string {
    return this.engineName;
  }

  isLoaded(): boolean {
    return this.piano !== null;
  }

  hasFailed(): boolean {
    return this.failedToLoad;
  }

  isPlaying(): boolean {
    return this.playing;
  }

  getDuration(): number {
    return this.durationSec;
  }

  async ensureLoaded(): Promise<boolean> {
    if (this.piano) return true;
    if (this.failedToLoad) return false;
    if (this.loadingPromise) return this.loadingPromise;

    this.loadingPromise = (async () => {
      try {
        if (typeof window === "undefined" || typeof AudioContext === "undefined") {
          this.failedToLoad = true;
          return false;
        }
        if (!this.ctx) {
          this.ctx = new AudioContext();
        }
        const smplr = await import("smplr");
        const storage =
          typeof caches !== "undefined" ? new smplr.CacheStorage() : undefined;

        try {
          const grand = new smplr.SplendidGrandPiano(this.ctx, {
            storage,
            decayTime: 0.76,
            volume: 112,
          });
          await grand.load;
          try {
            grand.output.addEffect("reverb", new smplr.Reverb(this.ctx), 0.34);
          } catch {
            // reverb optional if impulse fails
          }
          this.piano = grand as unknown as PianoEngineInstance;
          this.engineName = "Splendid Concert Grand";
          return true;
        } catch {
          // Fallback to MusyngKite Soundfont Acoustic Grand Piano
          const sf = new smplr.Soundfont(this.ctx, {
            instrument: "acoustic_grand_piano",
            kit: "MusyngKite",
            storage,
            volume: 112,
          });
          await sf.load;
          try {
            sf.output.addEffect("reverb", new smplr.Reverb(this.ctx), 0.24);
          } catch {
            // ignore
          }
          this.piano = sf as unknown as PianoEngineInstance;
          this.engineName = "MusyngKite Concert Grand";
          return true;
        }
      } catch {
        this.failedToLoad = true;
        return false;
      } finally {
        this.loadingPromise = null;
      }
    })();

    return this.loadingPromise;
  }

  loadPlan(plan: PreviewPlan | null) {
    this.stopInternal(false);
    if (!plan || !plan.notes || plan.notes.length === 0) {
      this.notes = [];
      this.durationSec = plan?.durationSec ?? 0;
      return;
    }
    this.durationSec = plan.durationSec;
    this.notes = computePedaledNotes(plan.notes, plan.pedals ?? []);
  }

  setLoop(enabled: boolean, startSec: number, endSec: number) {
    this.loopEnabled = enabled && endSec > startSec + 0.05;
    this.loopStartSec = Math.max(0, startSec);
    this.loopEndSec = Math.max(this.loopStartSec + 0.1, endSec);
  }

  setPlaybackRate(nextRate: number) {
    const clamped = Math.max(0.4, Math.min(2.0, nextRate));
    if (Math.abs(clamped - this.rate) < 0.001) return;
    if (this.playing) {
      const cur = this.getCurrentTime();
      this.rate = clamped;
      this.seekAndContinue(cur);
    } else {
      this.rate = clamped;
    }
  }

  getCurrentTime(): number {
    if (!this.playing || !this.ctx) {
      return this.songAnchorSec;
    }
    // Compensate for WebAudio output/base hardware latency so the visual firefly lands
    // on the exact millisecond the piano note reaches the speakers.
    const rawLatency =
      (typeof this.ctx.outputLatency === "number" ? this.ctx.outputLatency : 0) +
      (typeof this.ctx.baseLatency === "number" ? this.ctx.baseLatency : 0);
    const audioLatencySec = Math.max(0, Math.min(0.16, rawLatency));
    const elapsed = Math.max(0, this.ctx.currentTime - this.ctxAnchorSec - audioLatencySec) * this.rate;
    return Math.min(this.durationSec, this.songAnchorSec + elapsed);
  }

  async play(fromSec?: number): Promise<boolean> {
    const ok = await this.ensureLoaded();
    if (!ok || !this.ctx || !this.piano || this.notes.length === 0) {
      return false;
    }
    if (this.ctx.state === "suspended") {
      await this.ctx.resume();
    }
    const target =
      fromSec !== undefined
        ? Math.max(0, Math.min(this.durationSec, fromSec))
        : this.songAnchorSec >= this.durationSec - 0.08
        ? 0
        : this.songAnchorSec;

    this.stopInternal(false);
    this.playing = true;
    this.seekAndContinue(target);
    this.startLoops();
    return true;
  }

  pause() {
    if (!this.playing) return;
    const cur = this.getCurrentTime();
    this.stopInternal(false);
    this.songAnchorSec = cur;
    this.onTimeUpdate?.(cur);
  }

  seek(targetSec: number) {
    const clamped = Math.max(0, Math.min(this.durationSec, targetSec));
    if (this.playing) {
      this.seekAndContinue(clamped);
    } else {
      this.songAnchorSec = clamped;
    }
    this.onTimeUpdate?.(clamped);
  }

  stop() {
    this.stopInternal(true);
  }

  dispose() {
    this.stopInternal(true);
    try {
      void this.ctx?.close();
    } catch {
      // ignore
    }
    this.ctx = null;
    this.piano = null;
  }

  private seekAndContinue(songSec: number) {
    if (!this.ctx || !this.piano) return;
    try {
      this.piano.stop();
    } catch {
      // ignore
    }
    this.songAnchorSec = songSec;
    this.ctxAnchorSec = this.ctx.currentTime + 0.04;
    // Find first note at or slightly before songSec
    let lo = 0;
    let hi = this.notes.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.notes[mid].onsetSec < songSec - 0.02) lo = mid + 1;
      else hi = mid;
    }
    this.nextNoteIdx = lo;
  }

  private startLoops() {
    const scheduleChunk = () => {
      if (!this.playing || !this.ctx || !this.piano) return;
      const now = this.ctx.currentTime;
      const curSong = this.getCurrentTime();

      if (this.loopEnabled && curSong >= this.loopEndSec) {
        this.seekAndContinue(this.loopStartSec);
        return;
      }

      const lookaheadSongSec = curSong + 0.35 * this.rate;
      const upperCap = this.loopEnabled ? Math.min(lookaheadSongSec, this.loopEndSec) : lookaheadSongSec;

      while (this.nextNoteIdx < this.notes.length) {
        const n = this.notes[this.nextNoteIdx];
        if (n.onsetSec > upperCap) break;
        const deltaSong = n.onsetSec - this.songAnchorSec;
        const whenCtx = this.ctxAnchorSec + deltaSong / this.rate;
        if (whenCtx >= now - 0.05) {
          const endSong = this.loopEnabled
            ? Math.min(n.effectiveEndSec, this.loopEndSec + 0.08)
            : n.effectiveEndSec;
          const durReal = Math.max(0.08, (endSong - n.onsetSec) / this.rate);
          this.piano.start({
            note: n.midi,
            time: Math.max(now, whenCtx),
            duration: durReal,
            velocity: Math.max(18, Math.min(124, Math.round(n.velocity))),
          });
        }
        this.nextNoteIdx += 1;
      }

      if (!this.loopEnabled && curSong >= this.durationSec) {
        this.stopInternal(false);
        this.songAnchorSec = 0;
        this.onTimeUpdate?.(0);
        this.onEnded?.();
      }
    };

    scheduleChunk();
    this.schedulerId = window.setInterval(scheduleChunk, 45);

    const tickUi = () => {
      if (!this.playing) return;
      this.onTimeUpdate?.(this.getCurrentTime());
      this.rafId = window.requestAnimationFrame(tickUi);
    };
    this.rafId = window.requestAnimationFrame(tickUi);
  }

  private stopInternal(resetPos: boolean) {
    this.playing = false;
    if (this.schedulerId !== null) {
      window.clearInterval(this.schedulerId);
      this.schedulerId = null;
    }
    if (this.rafId !== null) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    try {
      this.piano?.stop();
    } catch {
      // ignore
    }
    if (resetPos) {
      this.songAnchorSec = 0;
    }
  }
}

export function computePedaledNotes(
  notes: PreviewPlanNote[],
  pedals: PreviewPlanPedal[]
): ScheduledNote[] {
  const sorted = [...notes].sort((a, b) => a.onsetSec - b.onsetSec || a.midi - b.midi);
  return sorted.map((n) => {
    let effEnd = n.offsetSec;
    for (const p of pedals) {
      if (n.onsetSec <= p.offsetSec && n.offsetSec >= p.onsetSec) {
        if (p.offsetSec > effEnd) effEnd = p.offsetSec;
      }
    }
    return {
      midi: n.midi,
      onsetSec: n.onsetSec,
      effectiveEndSec: Math.max(n.offsetSec, effEnd),
      velocity: n.velocity,
    };
  });
}
