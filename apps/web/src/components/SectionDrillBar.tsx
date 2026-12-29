import { useEffect, useRef, useState } from "react";
import { Repeat, Target, Volume2, VolumeX } from "lucide-react";
import type { MeasureBreakdown } from "@musix/music-core";

interface SectionDrillBarProps {
  measureBreakdown: MeasureBreakdown[];
  weakestSection: {
    startMeasure: number;
    endMeasure: number;
    averageScore: number;
  } | null;
  defaultBpm: number;
  timeSignature?: string;
  metronomeVolume: number;
  loopEnabled: boolean;
  loopStartMeasure: number;
  loopEndMeasure: number;
  onChangeLoop: (enabled: boolean, startM: number, endM: number, autoPlay?: boolean) => void;
}

function parseBeatsPerBar(timeSignature?: string): number {
  const num = Number((timeSignature || "4/4").split("/")[0]);
  if (Number.isFinite(num) && num >= 2 && num <= 12) return Math.round(num);
  return 4;
}

export function SectionDrillBar({
  measureBreakdown,
  weakestSection,
  defaultBpm,
  timeSignature,
  metronomeVolume,
  loopEnabled,
  loopStartMeasure,
  loopEndMeasure,
  onChangeLoop,
}: SectionDrillBarProps) {
  const initialBpm = Math.max(40, Math.min(220, Math.round(defaultBpm * 0.8)));
  const [metroActive, setMetroActive] = useState(false);
  const [metroBpm, setMetroBpm] = useState(initialBpm);
  const [bpmText, setBpmText] = useState(String(initialBpm));

  const audioCtxRef = useRef<AudioContext | null>(null);
  const schedulerRef = useRef<number | null>(null);
  const nextNoteTimeRef = useRef<number>(0);
  const beatRef = useRef<number>(0);
  const bpmRef = useRef<number>(metroBpm);
  const volRef = useRef<number>(metronomeVolume);
  const beatsPerBarRef = useRef<number>(parseBeatsPerBar(timeSignature));

  bpmRef.current = metroBpm;
  volRef.current = metronomeVolume;
  beatsPerBarRef.current = parseBeatsPerBar(timeSignature);

  useEffect(() => {
    const next = Math.max(40, Math.min(220, Math.round(defaultBpm * 0.8)));
    setMetroBpm(next);
    setBpmText(String(next));
  }, [defaultBpm]);

  // WebAudio lookahead scheduler for rock-solid metronome timing without restarts on BPM tweaks
  useEffect(() => {
    if (!metroActive) {
      if (schedulerRef.current !== null) {
        window.clearInterval(schedulerRef.current);
        schedulerRef.current = null;
      }
      return;
    }

    if (!audioCtxRef.current) {
      audioCtxRef.current = new AudioContext();
    }
    const ctx = audioCtxRef.current;
    if (ctx.state === "suspended") {
      void ctx.resume();
    }

    beatRef.current = 0;
    nextNoteTimeRef.current = ctx.currentTime + 0.04;

    const scheduleClick = (time: number, accent: boolean) => {
      const vol = volRef.current;
      if (vol <= 0) return;
      try {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "triangle";
        osc.frequency.value = accent ? 1120 : 780;
        const peak = Math.min(0.8, vol * (accent ? 0.5 : 0.32));
        gain.gain.setValueAtTime(peak, time);
        gain.gain.exponentialRampToValueAtTime(0.0008, time + 0.045);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(time);
        osc.stop(time + 0.05);
      } catch {
        // ignore audio context errors
      }
    };

    schedulerRef.current = window.setInterval(() => {
      const lookaheadSec = 0.12;
      while (nextNoteTimeRef.current < ctx.currentTime + lookaheadSec) {
        scheduleClick(nextNoteTimeRef.current, beatRef.current === 0);
        const secPerBeat = 60.0 / Math.max(40, Math.min(220, bpmRef.current));
        nextNoteTimeRef.current += secPerBeat;
        beatRef.current = (beatRef.current + 1) % beatsPerBarRef.current;
      }
    }, 30);

    return () => {
      if (schedulerRef.current !== null) {
        window.clearInterval(schedulerRef.current);
        schedulerRef.current = null;
      }
    };
  }, [metroActive]);

  useEffect(() => {
    return () => {
      if (schedulerRef.current !== null) window.clearInterval(schedulerRef.current);
      void audioCtxRef.current?.close();
    };
  }, []);

  const commitBpm = () => {
    const parsed = Number(bpmText);
    const clamped = Number.isFinite(parsed)
      ? Math.max(40, Math.min(220, Math.round(parsed)))
      : metroBpm;
    setMetroBpm(clamped);
    setBpmText(String(clamped));
  };

  const measures = measureBreakdown.map((m) => m.measure);

  return (
    <div className="drill-bar" aria-label="Section Drill Loop and Metronome">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
        <button
          type="button"
          className={`btn btn-sm ${loopEnabled ? "btn-primary" : ""}`}
          onClick={() => onChangeLoop(!loopEnabled, loopStartMeasure, loopEndMeasure, !loopEnabled)}
          disabled={measures.length === 0}
        >
          <Repeat size={13} />
          {loopEnabled ? `Looping m.${loopStartMeasure}–${loopEndMeasure}` : "Section Loop"}
        </button>

        {measures.length > 0 && (
          <div style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12 }}>
            <label htmlFor="loop-start-m" style={{ color: "var(--ink-muted)" }}>
              From
            </label>
            <select
              id="loop-start-m"
              className="select mono"
              style={{ width: "auto", padding: "4px 7px", fontSize: 12 }}
              value={loopStartMeasure}
              onChange={(e) => {
                const nextStart = Number(e.target.value);
                onChangeLoop(loopEnabled, nextStart, Math.max(nextStart, loopEndMeasure));
              }}
            >
              {measures.map((m) => (
                <option key={m} value={m}>
                  m.{m}
                </option>
              ))}
            </select>
            <label htmlFor="loop-end-m" style={{ color: "var(--ink-muted)" }}>
              to
            </label>
            <select
              id="loop-end-m"
              className="select mono"
              style={{ width: "auto", padding: "4px 7px", fontSize: 12 }}
              value={loopEndMeasure}
              onChange={(e) => {
                const nextEnd = Number(e.target.value);
                onChangeLoop(loopEnabled, Math.min(loopStartMeasure, nextEnd), nextEnd);
              }}
            >
              {measures.map((m) => (
                <option key={m} value={m} disabled={m < loopStartMeasure}>
                  m.{m}
                </option>
              ))}
            </select>
          </div>
        )}

        {weakestSection && measures.length > 0 && (
          <button
            type="button"
            className="toggle-chip active"
            onClick={() =>
              onChangeLoop(true, weakestSection.startMeasure, weakestSection.endMeasure, true)
            }
          >
            <Target size={12} />
            Drill Weakest (m.{weakestSection.startMeasure}–{weakestSection.endMeasure})
          </button>
        )}
      </div>

      <div style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
        <button
          type="button"
          className={`btn btn-sm ${metroActive ? "btn-primary" : ""}`}
          onClick={() => setMetroActive((v) => !v)}
          aria-label={metroActive ? "Stop metronome" : "Start metronome"}
        >
          {metroActive ? <Volume2 size={13} /> : <VolumeX size={13} />}
          Metronome
        </button>
        <input
          type="text"
          inputMode="numeric"
          className="input mono"
          style={{ width: 64, padding: "4px 7px", fontSize: 12 }}
          value={bpmText}
          aria-label="Metronome BPM"
          onChange={(e) => setBpmText(e.target.value.replace(/[^\d]/g, ""))}
          onBlur={commitBpm}
          onKeyDown={(e) => {
            if (e.key === "Enter") commitBpm();
          }}
        />
        <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
          BPM · {timeSignature || "4/4"}
        </span>
      </div>
    </div>
  );
}
