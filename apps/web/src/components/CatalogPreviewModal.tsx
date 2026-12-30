import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { BookOpen, Check, Loader2, Pause, Play, Plus, X } from "lucide-react";
import type { OpenCatalogItem, PreviewPlan, WorkWithEditions } from "@musix/music-core";
import { fetchCatalogPreview, type CatalogPreviewResponse } from "../api/client";
import { ConcertPianoPlayer } from "../utils/concertPianoPlayer";
import { sanitizeMusicXmlForDisplay } from "../utils/sanitizeMusicXml";
import {
  buildTimedNoteheads,
  indexEngravedNoteheads,
  renderScoreFxFrame,
  type IndexedNotehead,
} from "../utils/scoreFx";

function formatClock(sec: number): string {
  const safe = Math.max(0, Math.floor(sec));
  const m = Math.floor(safe / 60);
  const s = safe % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

interface CatalogPreviewModalProps {
  item: OpenCatalogItem;
  existingWork: WorkWithEditions | null;
  importing: boolean;
  onImport: (item: OpenCatalogItem) => Promise<void>;
  onOpenExisting: (work: WorkWithEditions) => void;
  onClose: () => void;
}

export function CatalogPreviewModal({
  item,
  existingWork,
  importing,
  onImport,
  onOpenExisting,
  onClose,
}: CatalogPreviewModalProps) {
  const [preview, setPreview] = useState<CatalogPreviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [renderingSvg, setRenderingSvg] = useState(false);

  // Live OSMD stage + bouncing comet canvas refs
  const osmdHostRef = useRef<HTMLDivElement | null>(null);
  const fxCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const scrollBodyRef = useRef<HTMLDivElement | null>(null);
  const notesIndexRef = useRef<IndexedNotehead[]>([]);
  const noteElMapRef = useRef<Map<number, Element>>(new Map());
  const litIdsRef = useRef<Set<number>>(new Set());
  const lastScrollBucketRef = useRef<number | null>(null);
  const userScrolledRef = useRef(false);
  const [renderRev, setRenderRev] = useState(0);

  // Concert Grand Piano audio preview
  const playerRef = useRef<ConcertPianoPlayer | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [audioLoading, setAudioLoading] = useState(false);
  const [playTime, setPlayTime] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [dragSec, setDragSec] = useState(0);
  const [audioError, setAudioError] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    const player = new ConcertPianoPlayer();
    player.setCallbacks({
      onTimeUpdate: (sec) => setPlayTime(sec),
      onEnded: () => {
        setIsPlaying(false);
        setPlayTime(0);
      },
    });
    playerRef.current = player;
    return () => {
      player.dispose();
      playerRef.current = null;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setPreview(null);
    setPlayTime(0);
    setIsPlaying(false);
    setAudioError(null);
    lastScrollBucketRef.current = null;
    userScrolledRef.current = false;

    fetchCatalogPreview(item.id)
      .then((res) => {
        if (cancelled) return;
        setPreview(res);
        if (playerRef.current) {
          const plan: PreviewPlan = {
            editionId: res.catalogId,
            hands: "both",
            applyOverlays: false,
            durationSec: res.durationSec,
            keySignature: res.keySignature,
            timeSignature: res.timeSignature,
            tempoBpm: res.tempoBpm,
            usedOverlayPedals: 0,
            usedOverlayDynamics: 0,
            usedOverlayTempos: 0,
            measureTimings: res.measureTimings ?? [],
            notes: res.notes,
            pedals: res.pedals,
          };
          playerRef.current.loadPlan(plan);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Could not load preview.");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
      playerRef.current?.stop();
    };
  }, [item.id]);

  // Render full multi-page score directly into the live modal canvas & index noteheads for comet animation
  useEffect(() => {
    const host = osmdHostRef.current;
    if (!preview?.musicXml || !host) return;

    let cancelled = false;
    setRenderingSvg(true);
    notesIndexRef.current = [];
    noteElMapRef.current.clear();
    litIdsRef.current.clear();

    const renderScore = async () => {
      try {
        const { OpenSheetMusicDisplay } = await import("opensheetmusicdisplay");
        if (cancelled) return;

        host.innerHTML = "";
        const osmd = new OpenSheetMusicDisplay(host, {
          autoResize: false,
          backend: "svg",
          drawTitle: false,
          drawSubtitle: false,
          drawComposer: false,
          drawCredits: false,
          drawPartNames: false,
          drawMeasureNumbersOnlyAtSystemStart: true,
          drawingParameters: "compacttight",
        });
        const rules = osmd.EngravingRules;
        rules.PageTopMargin = 3.2;
        rules.PageBottomMargin = 2.4;
        rules.PageLeftMargin = 2.0;
        rules.PageRightMargin = 2.0;
        rules.StaffDistance = 5.2;
        rules.BetweenStaffDistance = 4.4;
        rules.MinimumDistanceBetweenSystems = 6.0;
        rules.RenderPartNames = false;
        rules.RenderPartAbbreviations = false;
        rules.VoiceSpacingMultiplierVexflow = 0.72;

        await osmd.load(sanitizeMusicXmlForDisplay(preview.musicXml));
        if (cancelled) return;
        osmd.zoom = 0.74;
        osmd.render();

        const notes = indexEngravedNoteheads(osmd, host);
        notesIndexRef.current = notes;
        const elMap = new Map<number, Element>();
        host.querySelectorAll("[data-mnh]").forEach((node) => {
          const id = Number(node.getAttribute("data-mnh"));
          if (Number.isFinite(id)) elMap.set(id, node);
        });
        noteElMapRef.current = elMap;
        if (!cancelled) setRenderRev((v) => v + 1);
      } catch {
        // ignore OSMD preview edge case
      } finally {
        if (!cancelled) setRenderingSvg(false);
      }
    };

    void renderScore();
    return () => {
      cancelled = true;
    };
  }, [item.id, preview?.musicXml]);

  const { timedNotes, handArcs } = useMemo(
    () => buildTimedNoteheads(notesIndexRef.current, preview?.measureTimings),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [preview?.measureTimings, renderRev]
  );

  // 60fps bouncing parabolic comet arcs + glowing notehead orbs inside preview modal too
  useEffect(() => {
    const canvas = fxCanvasRef.current;
    const host = osmdHostRef.current;
    if (!canvas || !host) return;

    const { nextLit, activeY } = renderScoreFxFrame({
      canvas,
      host,
      elMap: noteElMapRef.current,
      prevLit: litIdsRef.current,
      timedNotes,
      handArcs,
      playTime,
      isPlaying,
    });
    litIdsRef.current = nextLit;

    if (isPlaying && activeY !== null && scrollBodyRef.current && !userScrolledRef.current) {
      const bucket = Math.round(activeY / 140) * 140;
      if (lastScrollBucketRef.current !== bucket) {
        lastScrollBucketRef.current = bucket;
        const body = scrollBodyRef.current;
        const bodyRect = body.getBoundingClientRect();
        const hostRect = host.getBoundingClientRect();
        const relY = hostRect.top - bodyRect.top + activeY;
        if (relY < 80 || relY > body.clientHeight - 80) {
          body.scrollTo({
            top: Math.max(0, body.scrollTop + relY - body.clientHeight * 0.42),
            behavior: "smooth",
          });
        }
      }
    }
  }, [playTime, isPlaying, timedNotes, handArcs]);

  const durationSec = preview?.durationSec ?? 0;
  const shownTime = dragging ? dragSec : playTime;
  const maxVal = Math.max(durationSec, 1);
  const pct = Math.min(100, Math.max(0, (shownTime / maxVal) * 100));

  const handleTogglePlay = async () => {
    const player = playerRef.current;
    if (!player || !preview?.notes.length) return;
    setAudioError(null);
    if (isPlaying || player.isPlaying()) {
      player.pause();
      setIsPlaying(false);
      setAudioLoading(false);
      return;
    }
    if (!player.isLoaded()) setAudioLoading(true);
    const ok = await player.play(playTime);
    setAudioLoading(false);
    if (ok) {
      userScrolledRef.current = false;
      lastScrollBucketRef.current = null;
      setIsPlaying(true);
    } else {
      setAudioError("Could not start piano preview.");
    }
  };

  const previewTrackRef = useRef<HTMLDivElement | null>(null);
  const dragSecRef = useRef(0);

  const timeFromPreviewX = (clientX: number): number => {
    const el = previewTrackRef.current;
    if (!el) return shownTime;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return shownTime;
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width)) * maxVal;
  };

  const commitDrag = () => {
    if (!dragging) return;
    setDragging(false);
    userScrolledRef.current = false;
    lastScrollBucketRef.current = null;
    setPlayTime(dragSecRef.current);
    playerRef.current?.seek(dragSecRef.current);
  };

  const handleStageClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const target = e.target as Element | null;
    const node = target?.closest?.("[data-mnh]");
    if (!node) return;
    const id = Number(node.getAttribute("data-mnh"));
    const timed = timedNotes.find((n) => n.id === id);
    if (!timed) return;
    userScrolledRef.current = false;
    setPlayTime(timed.startSec);
    playerRef.current?.seek(timed.startSec);
  };

  return createPortal(
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="catalog-preview-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-card catalog-preview-modal">
        <div className="modal-header" style={{ padding: "14px 18px" }}>
          <div style={{ minWidth: 0 }}>
            <h2
              id="catalog-preview-title"
              style={{
                margin: 0,
                fontFamily: "var(--font-serif)",
                fontSize: 21,
                fontWeight: 600,
                lineHeight: 1.2,
                color: "var(--ink-primary)",
              }}
            >
              {item.title}
            </h2>
            <div style={{ fontSize: 12.5, color: "var(--ink-secondary)", marginTop: 2 }}>
              {item.composer}
              <span className="mono" style={{ color: "var(--ink-muted)", marginLeft: 8, fontSize: 11.5 }}>
                {preview?.keySignature ?? item.keySignature} · {preview?.timeSignature ?? item.timeSignature}
                {preview?.measureCount ? ` · ${preview.measureCount} bars` : ""}
              </span>
            </div>
          </div>

          <div style={{ display: "inline-flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
            {existingWork ? (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => {
                  onClose();
                  onOpenExisting(existingWork);
                }}
              >
                <BookOpen size={13} />
                Open
              </button>
            ) : (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={importing}
                onClick={() => void onImport(item)}
              >
                {importing ? <Loader2 size={13} className="spin" /> : <Plus size={13} />}
                Add
              </button>
            )}
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              aria-label="Close preview"
              onClick={onClose}
            >
              <X size={16} />
            </button>
          </div>
        </div>

        {/* Compact Concert Grand Audio Preview Strip */}
        {!loading && !error && preview && preview.notes.length > 0 && (
          <div className="catalog-preview-player">
            <button
              type="button"
              className="play-circle-btn"
              onClick={() => void handleTogglePlay()}
              disabled={audioLoading}
              aria-label={isPlaying ? "Pause preview" : "Play piano preview"}
            >
              {audioLoading ? (
                <Loader2 size={14} className="spin" />
              ) : isPlaying ? (
                <Pause size={14} />
              ) : (
                <Play size={14} style={{ marginLeft: 1 }} />
              )}
            </button>

            <span className="mono score-clock">{formatClock(shownTime)}</span>

            <div
              ref={previewTrackRef}
              className={`clean-scrubber-wrap ${dragging ? "dragging" : ""}`}
              style={{ flex: 1 }}
              role="slider"
              tabIndex={0}
              aria-label="Preview playback position"
              aria-valuemin={0}
              aria-valuemax={Math.round(maxVal)}
              aria-valuenow={Math.round(shownTime)}
              onPointerDown={(e) => {
                e.preventDefault();
                e.currentTarget.setPointerCapture(e.pointerId);
                const v = timeFromPreviewX(e.clientX);
                setDragging(true);
                setDragSec(v);
                dragSecRef.current = v;
              }}
              onPointerMove={(e) => {
                if (!dragging) return;
                const v = timeFromPreviewX(e.clientX);
                setDragSec(v);
                dragSecRef.current = v;
              }}
              onPointerUp={(e) => {
                if (e.currentTarget.hasPointerCapture(e.pointerId)) {
                  e.currentTarget.releasePointerCapture(e.pointerId);
                }
                commitDrag();
              }}
              onPointerCancel={commitDrag}
            >
              <div className="clean-scrubber-track" aria-hidden="true">
                <div className="clean-scrubber-fill" style={{ width: `${pct}%` }} />
              </div>
              <div
                className="clean-scrubber-thumb"
                aria-hidden="true"
                style={{ left: `${pct}%` }}
              />
            </div>

            <span className="mono score-clock muted">{formatClock(durationSec)}</span>

            {existingWork && (
              <span
                className="catalog-added-check"
                title="In your library"
                aria-label="In your library"
              >
                <Check size={14} strokeWidth={2.5} />
              </span>
            )}
          </div>
        )}

        {audioError && (
          <div style={{ padding: "6px 18px", fontSize: 12, color: "var(--tone-bad)" }}>
            {audioError}
          </div>
        )}

        <div
          ref={scrollBodyRef}
          className="catalog-preview-body"
          onWheel={() => {
            if (isPlaying) userScrolledRef.current = true;
          }}
          onTouchMove={() => {
            if (isPlaying) userScrolledRef.current = true;
          }}
        >
          {loading ? (
            <div className="empty-state" style={{ padding: "56px 20px" }}>
              <Loader2 size={20} className="spin" />
              <p style={{ margin: 0, fontSize: 13 }}>Loading preview...</p>
            </div>
          ) : error ? (
            <div className="empty-state" style={{ padding: "48px 20px" }}>
              <p style={{ margin: 0, color: "var(--tone-bad)", fontSize: 13 }}>{error}</p>
            </div>
          ) : (
            <div className="catalog-preview-paper">
              <div className="sheet-paper-title-block" style={{ padding: "4px 8px 6px" }}>
                <div className="sheet-paper-title" style={{ fontSize: 23 }}>
                  {item.title}
                </div>
                <div className="sheet-paper-meta-row" style={{ justifyContent: "flex-end" }}>
                  <div className="sheet-paper-composer" style={{ fontSize: 13.5 }}>
                    {item.composer}
                  </div>
                </div>
              </div>
              <div className="osmd-canvas-stage" onClick={handleStageClick}>
                <div
                  ref={osmdHostRef}
                  className="osmd-canvas"
                  style={{ opacity: renderingSvg ? 0.35 : 1 }}
                />
                <canvas ref={fxCanvasRef} className="score-fx-canvas" aria-hidden="true" />
              </div>
              {renderingSvg && (
                <div className="empty-state" style={{ padding: "24px 0" }}>
                  <Loader2 size={18} className="spin" />
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>,
    document.body
  );
}
