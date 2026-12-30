import { useEffect, useRef, useState } from "react";
import { Loader2, Maximize2, Minimize2, Pause, Play, ZoomIn, ZoomOut } from "lucide-react";

function formatClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${String(rem).padStart(2, "0")}`;
}

interface ScorePlaybackBarProps {
  isPlaying: boolean;
  audioLoading: boolean;
  playTime: number;
  totalDurationSec: number;
  playingMeasure: number | null;
  playbackRate: number;
  onTogglePlay: () => void;
  onCommitSeek: (targetSec: number) => void;
  onChangeRate: (rate: number) => void;
  // Optional A/B source toggle (shown ONLY on Practice page when a recorded take exists)
  showTakeToggle?: boolean;
  isTakeAudioActive?: boolean;
  onSwitchAudioSource?: (mode: "take" | "reference") => void;
  // Zoom & Full Screen controls integrated cleanly on the right
  zoom: number;
  onAdjustZoom: (delta: number) => void;
  fullscreen?: boolean;
  onToggleFullscreen?: () => void;
}

export function ScorePlaybackBar({
  isPlaying,
  audioLoading,
  playTime,
  totalDurationSec,
  playingMeasure,
  playbackRate,
  onTogglePlay,
  onCommitSeek,
  onChangeRate,
  showTakeToggle = false,
  isTakeAudioActive = false,
  onSwitchAudioSource,
  zoom,
  onAdjustZoom,
  fullscreen = false,
  onToggleFullscreen,
}: ScorePlaybackBarProps) {
  const [dragging, setDragging] = useState(false);
  const [dragValue, setDragValue] = useState(playTime);
  const trackRef = useRef<HTMLDivElement | null>(null);
  const dragValRef = useRef(playTime);

  useEffect(() => {
    if (!dragging) {
      setDragValue(playTime);
      dragValRef.current = playTime;
    }
  }, [playTime, dragging]);

  const maxDur = Math.max(0.1, totalDurationSec || 0.1);
  const shownTime = Math.min(maxDur, Math.max(0, dragging ? dragValue : playTime));
  const progressPct = Math.min(100, Math.max(0, (shownTime / maxDur) * 100));

  const timeFromClientX = (clientX: number): number => {
    const el = trackRef.current;
    if (!el) return shownTime;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return shownTime;
    const frac = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
    return frac * maxDur;
  };

  return (
    <div className="score-top-bar" role="region" aria-label="Sheet playback and view controls">
      <div className="score-top-bar-left">
        <button
          type="button"
          className="play-circle-btn"
          onClick={onTogglePlay}
          disabled={audioLoading}
          aria-label={isPlaying ? "Pause playback" : "Play piano"}
          title={isPlaying ? "Pause (Space)" : "Play (Space)"}
        >
          {audioLoading ? (
            <Loader2 size={15} className="spin" />
          ) : isPlaying ? (
            <Pause size={15} />
          ) : (
            <Play size={15} style={{ marginLeft: 1 }} />
          )}
        </button>

        {showTakeToggle && onSwitchAudioSource && (
          <div className="ab-audio-toggle" role="group" aria-label="Audio source">
            <button
              type="button"
              aria-pressed={isTakeAudioActive}
              className={`ab-audio-btn ${isTakeAudioActive ? "active" : ""}`}
              onClick={() => onSwitchAudioSource("take")}
            >
              My Take
            </button>
            <button
              type="button"
              aria-pressed={!isTakeAudioActive}
              className={`ab-audio-btn ${!isTakeAudioActive ? "active" : ""}`}
              onClick={() => onSwitchAudioSource("reference")}
            >
              Piano
            </button>
          </div>
        )}

        <span className="mono score-clock">{formatClock(shownTime)}</span>

        {/* Zero-drift custom pointer scrubber: fill and thumb share the exact same percentage */}
        <div
          ref={trackRef}
          className={`clean-scrubber-wrap ${dragging ? "dragging" : ""}`}
          role="slider"
          tabIndex={0}
          aria-label="Seek playback position"
          aria-valuemin={0}
          aria-valuemax={Math.round(maxDur)}
          aria-valuenow={Math.round(shownTime)}
          aria-valuetext={`${formatClock(shownTime)} of ${formatClock(totalDurationSec)}`}
          onPointerDown={(e) => {
            e.preventDefault();
            e.currentTarget.setPointerCapture(e.pointerId);
            const next = timeFromClientX(e.clientX);
            setDragging(true);
            setDragValue(next);
            dragValRef.current = next;
          }}
          onPointerMove={(e) => {
            if (!dragging) return;
            const next = timeFromClientX(e.clientX);
            setDragValue(next);
            dragValRef.current = next;
          }}
          onPointerUp={(e) => {
            if (!dragging) return;
            if (e.currentTarget.hasPointerCapture(e.pointerId)) {
              e.currentTarget.releasePointerCapture(e.pointerId);
            }
            setDragging(false);
            onCommitSeek(dragValRef.current);
          }}
          onPointerCancel={() => {
            if (!dragging) return;
            setDragging(false);
            onCommitSeek(dragValRef.current);
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowLeft") {
              e.preventDefault();
              onCommitSeek(Math.max(0, shownTime - 2));
            } else if (e.key === "ArrowRight") {
              e.preventDefault();
              onCommitSeek(Math.min(maxDur, shownTime + 2));
            } else if (e.key === "Home") {
              e.preventDefault();
              onCommitSeek(0);
            } else if (e.key === "End") {
              e.preventDefault();
              onCommitSeek(maxDur);
            }
          }}
        >
          <div className="clean-scrubber-track" aria-hidden="true">
            <div className="clean-scrubber-fill" style={{ width: `${progressPct}%` }} />
          </div>
          <div
            className="clean-scrubber-thumb"
            aria-hidden="true"
            style={{ left: `${progressPct}%` }}
          />
        </div>

        <span className="mono score-clock muted">{formatClock(totalDurationSec)}</span>

        {playingMeasure !== null && (
          <span className="mono score-measure-tag">m.{playingMeasure}</span>
        )}
      </div>

      <div className="score-top-bar-right">
        <div className="speed-pill-group" role="group" aria-label="Playback speed">
          {[0.7, 0.85, 1.0].map((rate) => (
            <button
              key={rate}
              type="button"
              className={`speed-pill-btn mono ${playbackRate === rate ? "active" : ""}`}
              onClick={() => onChangeRate(rate)}
            >
              {rate === 1.0 ? "1x" : `${rate}x`}
            </button>
          ))}
        </div>

        <div className="score-top-divider" aria-hidden="true" />

        <div className="zoom-inline-group">
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            style={{ width: 28, height: 28 }}
            onClick={() => onAdjustZoom(-0.1)}
            aria-label="Zoom out"
            title="Zoom out"
          >
            <ZoomOut size={14} />
          </button>
          <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-secondary)", minWidth: 34, textAlign: "center" }}>
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            style={{ width: 28, height: 28 }}
            onClick={() => onAdjustZoom(0.1)}
            aria-label="Zoom in"
            title="Zoom in"
          >
            <ZoomIn size={14} />
          </button>
        </div>

        {onToggleFullscreen && (
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            style={{ width: 28, height: 28 }}
            onClick={onToggleFullscreen}
            aria-label={fullscreen ? "Exit full screen" : "Full screen sheet"}
            title={fullscreen ? "Exit full screen (Esc / F)" : "Full screen (F)"}
          >
            {fullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </button>
        )}
      </div>
    </div>
  );
}
