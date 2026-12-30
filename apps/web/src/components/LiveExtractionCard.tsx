import { useEffect, useRef } from "react";
import { AlertTriangle, Check, Loader2, Music2, Sparkles, X } from "lucide-react";
import type { LiveExtractionNote, PianoConfidenceInfo } from "../api/client";

export type ExtractionStage =
  | "downloading"
  | "transcribing"
  | "analyzing"
  | "engraving"
  | "saving"
  | "done";

export interface LiveExtractionState {
  stage: ExtractionStage;
  label: string;
  progress: number;
  title: string;
  composer: string;
  platform: string;
  durationSec: number;
  windowEndSec: number;
  totalNotes: number;
  estimatedKey: string | null;
  estimatedBpm: number | null;
  estimatedTimeSignature: string | null;
  measuresDrafted: number | null;
  confidence?: PianoConfidenceInfo | null;
}

interface LiveExtractionCardProps {
  state: LiveExtractionState;
  notesRef: React.MutableRefObject<LiveExtractionNote[]>;
  notesVersion: number;
  onCancel: () => void;
}

const STAGE_ORDER: { id: ExtractionStage; label: string }[] = [
  { id: "downloading", label: "Audio" },
  { id: "transcribing", label: "Listening" },
  { id: "analyzing", label: "Harmony" },
  { id: "engraving", label: "Engraving" },
];

function stageRank(stage: ExtractionStage): number {
  if (stage === "downloading") return 0;
  if (stage === "transcribing") return 1;
  if (stage === "analyzing") return 2;
  if (stage === "engraving" || stage === "saving") return 3;
  return 4;
}

function formatDuration(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return "";
  const s = Math.round(sec);
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${rem.toString().padStart(2, "0")}`;
}

/**
 * Live Atelier Conservatory piano-roll card rendered inline beneath the Import URL bar.
 * Displays real-time metadata, stage progression, and chunk-by-chunk RH (amber) / LH (sapphire)
 * notes streaming left-to-right across the piece timeline as TransKun decodes the audio.
 */
export function LiveExtractionCard({
  state,
  notesRef,
  notesVersion,
  onCancel,
}: LiveExtractionCardProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const animScanRef = useRef<number>(0);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let rafId = 0;
    const draw = (now: number) => {
      const rect = canvas.getBoundingClientRect();
      const cssW = Math.max(240, rect.width || 640);
      const cssH = Math.max(108, rect.height || 132);
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const targetW = Math.round(cssW * dpr);
      const targetH = Math.round(cssH * dpr);
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, cssW, cssH);

      // Warm archival paper backdrop
      ctx.fillStyle = "#FCFBF8";
      ctx.fillRect(0, 0, cssW, cssH);

      const padLeft = 30;
      const padRight = 10;
      const padTop = 10;
      const padBottom = 10;
      const plotW = Math.max(40, cssW - padLeft - padRight);
      const plotH = Math.max(40, cssH - padTop - padBottom);

      const minMidi = 33; // A1
      const maxMidi = 100; // E7
      const midiToY = (m: number) => {
        const clamped = Math.max(minMidi, Math.min(maxMidi, m));
        const norm = (clamped - minMidi) / (maxMidi - minMidi);
        return padTop + (1 - norm) * plotH;
      };

      // Subtle octave reference lines (C2..C7) with middle-C emphasis
      const octaves = [
        { midi: 36, label: "C2" },
        { midi: 48, label: "C3" },
        { midi: 60, label: "C4" },
        { midi: 72, label: "C5" },
        { midi: 84, label: "C6" },
        { midi: 96, label: "C7" },
      ];
      ctx.font = "500 9.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textBaseline = "middle";
      for (const oct of octaves) {
        const y = Math.round(midiToY(oct.midi)) + 0.5;
        ctx.strokeStyle = oct.midi === 60 ? "rgba(180, 83, 9, 0.22)" : "rgba(28, 25, 23, 0.065)";
        ctx.lineWidth = oct.midi === 60 ? 1 : 0.8;
        ctx.beginPath();
        ctx.moveTo(padLeft, y);
        ctx.lineTo(cssW - padRight, y);
        ctx.stroke();

        ctx.fillStyle = oct.midi === 60 ? "rgba(180, 83, 9, 0.72)" : "rgba(120, 113, 108, 0.72)";
        ctx.fillText(oct.label, 6, y);
      }

      const dur = Math.max(1, state.durationSec || 60);
      const targetScanRatio =
        state.stage === "done" || state.stage === "engraving" || state.stage === "saving"
          ? 1
          : state.stage === "analyzing"
            ? 1
            : state.durationSec > 0
              ? Math.max(0, Math.min(1, state.windowEndSec / dur))
              : 0;

      // Smoothly glide scanhead towards the latest decoded chunk boundary
      animScanRef.current += (targetScanRatio - animScanRef.current) * 0.16;
      if (Math.abs(targetScanRatio - animScanRef.current) < 0.002) {
        animScanRef.current = targetScanRatio;
      }
      const scanX = padLeft + animScanRef.current * plotW;

      // Soft warm veil across the decoded region
      if (animScanRef.current > 0.002) {
        const grad = ctx.createLinearGradient(padLeft, 0, scanX, 0);
        grad.addColorStop(0, "rgba(245, 158, 11, 0.02)");
        grad.addColorStop(0.85, "rgba(245, 158, 11, 0.045)");
        grad.addColorStop(1, "rgba(217, 119, 6, 0.11)");
        ctx.fillStyle = grad;
        ctx.fillRect(padLeft, padTop, Math.max(0, scanX - padLeft), plotH);
      }

      // Draw every live transcribed note bar (amber-gold RH >= C4, sapphire LH < C4)
      const notes = notesRef.current;
      let hasFreshGlow = false;
      const barH = Math.max(2.6, Math.min(4.2, plotH / 34));

      for (let i = 0; i < notes.length; i++) {
        const n = notes[i];
        const x = padLeft + (n.onsetSec / dur) * plotW;
        if (x > cssW - padRight) continue;
        const w = Math.max(2.4, Math.min(44, (n.durSec / dur) * plotW));
        const y = midiToY(n.midi) - barH / 2;
        const isRh = n.midi >= 60;
        const ageMs = now - n.arrivedAtMs;
        const fresh = ageMs < 550 ? Math.max(0, 1 - ageMs / 550) : 0;
        if (fresh > 0) hasFreshGlow = true;

        const velAlpha = 0.56 + Math.min(1, Math.max(0, (n.velocity - 24) / 88)) * 0.38;
        if (fresh > 0.05) {
          ctx.fillStyle = isRh
            ? `rgba(245, 158, 11, ${(fresh * 0.35).toFixed(3)})`
            : `rgba(14, 165, 233, ${(fresh * 0.35).toFixed(3)})`;
          ctx.beginPath();
          ctx.roundRect(x - 1.5, y - 1.5, w + 3, barH + 3, 2.5);
          ctx.fill();
        }

        ctx.fillStyle = isRh
          ? `rgba(217, 119, 6, ${Math.min(1, velAlpha + fresh * 0.2).toFixed(3)})`
          : `rgba(2, 132, 199, ${Math.min(1, velAlpha + fresh * 0.2).toFixed(3)})`;
        ctx.beginPath();
        ctx.roundRect(x, y, w, barH, 1.5);
        ctx.fill();
      }

      // Waiting shimmer wave while yt-dlp fetches audio (before chunk 1 arrives)
      if (notes.length === 0 && state.stage === "downloading") {
        const waveX = padLeft + (((now * 0.00045) % 1) * plotW);
        const shimmer = ctx.createLinearGradient(waveX - 70, 0, waveX + 70, 0);
        shimmer.addColorStop(0, "rgba(180, 83, 9, 0)");
        shimmer.addColorStop(0.5, "rgba(180, 83, 9, 0.14)");
        shimmer.addColorStop(1, "rgba(180, 83, 9, 0)");
        ctx.fillStyle = shimmer;
        ctx.fillRect(padLeft, padTop, plotW, plotH);
        hasFreshGlow = true;
      }

      // Glowing brass scanhead during active transcription
      if (state.stage === "transcribing" && animScanRef.current > 0.002 && animScanRef.current < 0.999) {
        ctx.strokeStyle = "rgba(180, 83, 9, 0.85)";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(scanX, padTop);
        ctx.lineTo(scanX, padTop + plotH);
        ctx.stroke();

        ctx.fillStyle = "#B45309";
        ctx.beginPath();
        ctx.arc(scanX, padTop + 1, 3, 0, Math.PI * 2);
        ctx.fill();
      }

      const needsMoreFrames =
        hasFreshGlow ||
        state.stage === "downloading" ||
        Math.abs(targetScanRatio - animScanRef.current) > 0.002;
      if (needsMoreFrames) {
        rafId = window.requestAnimationFrame(draw);
      }
    };

    rafId = window.requestAnimationFrame(draw);
    return () => window.cancelAnimationFrame(rafId);
  }, [state.stage, state.durationSec, state.windowEndSec, notesRef, notesVersion]);

  const pct = Math.max(0, Math.min(100, Math.round(state.progress * 100)));
  const currentRank = stageRank(state.stage);
  const durLabel = formatDuration(state.durationSec);
  const posLabel =
    state.stage === "transcribing" && state.durationSec > 0 && state.windowEndSec > 0
      ? `${formatDuration(state.windowEndSec)} / ${durLabel}`
      : durLabel;

  return (
    <section
      className="live-extract-card"
      aria-live="polite"
      aria-label="Live sheet music extraction progress"
    >
      <div className="live-extract-header">
        <div className="live-extract-title-group">
          <span className="live-extract-badge" aria-hidden="true">
            {state.stage === "done" ? (
              <Check size={13} />
            ) : (
              <Loader2 size={13} className="spin" />
            )}
          </span>
          <div className="live-extract-titles">
            <div className="live-extract-title-row">
              <strong className="live-extract-title">
                {state.title || "Extracting piano performance"}
              </strong>
              {state.platform && (
                <span className="live-extract-platform">{state.platform}</span>
              )}
              {posLabel && <span className="live-extract-time">{posLabel}</span>}
            </div>
            <div className="live-extract-sub">
              {state.composer ? `${state.composer} · ` : ""}
              <span>{state.label}</span>
            </div>
          </div>
        </div>

        <div className="live-extract-actions">
          <span className="live-extract-pct">{pct}%</span>
          {state.stage !== "done" && (
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              aria-label="Cancel extraction"
              title="Cancel extraction"
              onClick={onCancel}
            >
              <X size={14} />
            </button>
          )}
        </div>
      </div>

      <div className="live-extract-progress-track" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="live-extract-progress-fill" style={{ width: `${pct}%` }} />
      </div>

      <div className="live-extract-stages">
        {STAGE_ORDER.map((st, idx) => {
          const isDone = currentRank > idx;
          const isActive = currentRank === idx;
          return (
            <div
              key={st.id}
              className={`live-extract-step ${isDone ? "done" : isActive ? "active" : ""}`}
            >
              <span className="live-extract-step-dot" aria-hidden="true">
                {isDone ? <Check size={9} /> : null}
              </span>
              <span>{st.label}</span>
            </div>
          );
        })}

        <div className="live-extract-legend" aria-hidden="true">
          <span className="legend-dot rh" />
          <span>RH</span>
          <span className="legend-dot lh" />
          <span>LH</span>
        </div>
      </div>

      <div className="live-extract-roll-wrap">
        <canvas ref={canvasRef} className="live-extract-canvas" />
        {state.totalNotes === 0 && state.stage === "downloading" && (
          <div className="live-extract-canvas-hint">
            <Music2 size={13} aria-hidden="true" />
            <span>Downloading audio stream to begin real-time note transcription...</span>
          </div>
        )}
      </div>

      <div className="live-extract-footer">
        <div className="live-extract-pills">
          {state.totalNotes > 0 && (
            <span className="live-extract-pill">
              <Sparkles size={11} aria-hidden="true" />
              {state.totalNotes.toLocaleString()} notes decoded
            </span>
          )}
          {state.estimatedKey && <span className="live-extract-pill">{state.estimatedKey}</span>}
          {state.estimatedTimeSignature && (
            <span className="live-extract-pill">{state.estimatedTimeSignature}</span>
          )}
          {state.estimatedBpm && (
            <span className="live-extract-pill">{state.estimatedBpm} BPM</span>
          )}
          {state.measuresDrafted && (
            <span className="live-extract-pill">{state.measuresDrafted} bars</span>
          )}
          {state.confidence && state.confidence.level === "medium" && (
            <span className="live-extract-pill warn" title={state.confidence.summary}>
              <AlertTriangle size={11} aria-hidden="true" />
              Mixed audio · {Math.round(state.confidence.score)}% solo-piano confidence
            </span>
          )}
        </div>
      </div>
    </section>
  );
}
