import { useEffect, useRef, useState } from "react";
import type { OpenSheetMusicDisplay as OSMDType } from "opensheetmusicdisplay";
import {
  AlertTriangle,
  CheckCircle2,
  Layers,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  scoreTone,
  type EditionSummary,
  type MeasureBreakdown,
} from "@musix/music-core";

interface ScoreViewerProps {
  edition: EditionSummary;
  musicXml: string | null;
  loadingXml: boolean;
  defaultZoom?: number;
  measureBreakdown: MeasureBreakdown[];
  selectedMeasure: number | null;
  onSelectMeasure: (measure: number, startSec?: number) => void;
  showHeatmap: boolean;
  onToggleHeatmap: () => void;
  onToggleOverlay?: (overlayId: string, visible: boolean) => void;
  onOverlayItemStatus?: (
    overlayId: string,
    itemId: string,
    status: "accepted" | "rejected"
  ) => void;
}

export function ScoreViewer({
  edition,
  musicXml,
  loadingXml,
  defaultZoom = 0.9,
  measureBreakdown,
  selectedMeasure,
  onSelectMeasure,
  showHeatmap,
  onToggleHeatmap,
  onToggleOverlay,
  onOverlayItemStatus,
}: ScoreViewerProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const osmdRef = useRef<OSMDType | null>(null);
  const loadedXmlRef = useRef<string | null>(null);
  const [zoom, setZoom] = useState(defaultZoom);
  const [renderError, setRenderError] = useState<string | null>(null);
  const [showQaPanel, setShowQaPanel] = useState(false);
  const [expandedOverlays, setExpandedOverlays] = useState<Record<string, boolean>>({});

  // Respect settings defaultZoom updates cleanly
  useEffect(() => {
    setZoom(defaultZoom);
  }, [defaultZoom]);

  // Effect 1: Dynamically import OSMD and parse XML ONLY when musicXml changes
  useEffect(() => {
    const el = containerRef.current;
    if (!el || !musicXml) return;

    let cancelled = false;
    setRenderError(null);

    const loadAndRender = async () => {
      try {
        const { OpenSheetMusicDisplay } = await import("opensheetmusicdisplay");
        if (cancelled) return;
        if (!osmdRef.current) {
          el.innerHTML = "";
          osmdRef.current = new OpenSheetMusicDisplay(el, {
            autoResize: true,
            backend: "svg",
            drawTitle: false,
            drawSubtitle: false,
            drawComposer: false,
            drawCredits: false,
            drawPartNames: false,
            drawingParameters: "compacttight",
          });
        }
        await osmdRef.current.load(musicXml);
        if (cancelled) return;
        loadedXmlRef.current = musicXml;
        osmdRef.current.zoom = zoom;
        osmdRef.current.render();
      } catch (err) {
        if (!cancelled) {
          setRenderError(
            err instanceof Error ? err.message : "Unable to engrave MusicXML score."
          );
        }
      }
    };

    void loadAndRender();

    return () => {
      cancelled = true;
    };
  }, [musicXml]);

  // Effect 2: Instant re-render on zoom change without re-parsing MusicXML
  useEffect(() => {
    const osmd = osmdRef.current;
    if (!osmd || !loadedXmlRef.current) return;
    try {
      osmd.zoom = zoom;
      osmd.render();
    } catch {
      // ignore transient resize error
    }
  }, [zoom]);

  // Cleanup OSMD on unmount
  useEffect(() => {
    return () => {
      try {
        osmdRef.current?.clear();
      } catch {
        // ignore
      }
      osmdRef.current = null;
      loadedXmlRef.current = null;
    };
  }, []);

  const adjustZoom = (delta: number) => {
    setZoom((prev) => Math.max(0.55, Math.min(1.5, Math.round((prev + delta) * 100) / 100)));
  };

  return (
    <section className="score-sheet-frame" aria-label="Sheet Music Engraving">
      <div className="score-toolbar">
        <div className="score-toolbar-group">
          <button
            type="button"
            className={`toggle-chip ${showHeatmap ? "active" : ""}`}
            onClick={onToggleHeatmap}
          >
            <Layers size={13} />
            Measure Heatmap
          </button>

          <button
            type="button"
            className={`toggle-chip ${showQaPanel ? "active" : ""}`}
            onClick={() => setShowQaPanel((v) => !v)}
          >
            {edition.qaIssues.length > 0 ? (
              <AlertTriangle size={13} />
            ) : (
              <CheckCircle2 size={13} />
            )}
            Score QA {Math.round(edition.qaScore)}
          </button>

          {edition.overlays.map((ov) => (
            <button
              key={ov.id}
              type="button"
              className={`toggle-chip ${ov.visible ? "active" : ""}`}
              onClick={() => onToggleOverlay?.(ov.id, !ov.visible)}
            >
              <Layers size={13} />
              {ov.name}
            </button>
          ))}
        </div>

        <div className="score-toolbar-group">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => adjustZoom(-0.1)}
            aria-label="Zoom out score"
          >
            <ZoomOut size={14} />
          </button>
          <span className="mono" style={{ fontSize: 12, color: "var(--ink-secondary)" }}>
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => adjustZoom(0.1)}
            aria-label="Zoom in score"
          >
            <ZoomIn size={14} />
          </button>
        </div>
      </div>

      {showQaPanel && (
        <div
          style={{
            padding: "10px 16px",
            borderBottom: "1px solid var(--border-hairline)",
            background: "var(--bg-canvas)",
            display: "flex",
            flexDirection: "column",
            gap: 6,
          }}
        >
          <div style={{ fontSize: 12, fontWeight: 600 }}>
            Static Music-Theory QA ({edition.qaIssues.length} notes)
          </div>
          {edition.qaIssues.length === 0 ? (
            <div style={{ fontSize: 12, color: "var(--tone-good)" }}>
              Clean engraving: measure durations, piano range, dynamics, and pedal markings verified.
            </div>
          ) : (
            edition.qaIssues.map((iss) => (
              <div
                key={iss.id}
                style={{ fontSize: 12, color: "var(--ink-secondary)", display: "flex", gap: 8 }}
              >
                <span className="mono" style={{ fontWeight: 600 }}>
                  m.{iss.measure}
                </span>
                <span>
                  {iss.message}
                  {iss.suggestion ? ` — ${iss.suggestion}` : ""}
                </span>
              </div>
            ))
          )}
        </div>
      )}

      {loadingXml ? (
        <div className="empty-state">Engraving vector sheet music...</div>
      ) : renderError ? (
        <div className="empty-state" style={{ color: "var(--tone-bad)" }}>
          {renderError}
        </div>
      ) : (
        <div ref={containerRef} className="osmd-canvas" />
      )}

      {edition.overlays.some((ov) => ov.visible && ov.items.length > 0) && (
        <div className="overlay-strip" aria-label="Active Sheet Overlays">
          {edition.overlays
            .filter((ov) => ov.visible && ov.items.length > 0)
            .map((ov) => {
              const isExpanded = expandedOverlays[ov.id] ?? false;
              const visibleItems = isExpanded ? ov.items : ov.items.slice(0, 16);
              return (
                <div key={ov.id} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                    }}
                  >
                    <span className="section-label">
                      {ov.name} ({ov.items.length}) · {ov.source}
                    </span>
                    {ov.items.length > 16 && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() =>
                          setExpandedOverlays((prev) => ({ ...prev, [ov.id]: !isExpanded }))
                        }
                      >
                        {isExpanded ? "Show fewer" : `Show all (+${ov.items.length - 16})`}
                      </button>
                    )}
                  </div>
                  <div className="overlay-pill-row">
                    {visibleItems.map((item) => {
                      const bar = measureBreakdown.find((mb) => mb.measure === item.measure);
                      return (
                        <div
                          key={item.id}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 6,
                            padding: "4px 8px",
                            borderRadius: 6,
                            border: "1px solid var(--border-hairline)",
                            background:
                              item.status === "accepted"
                                ? "var(--tone-good-bg)"
                                : item.status === "rejected"
                                ? "var(--bg-subtle)"
                                : "var(--bg-surface)",
                            opacity: item.status === "rejected" ? 0.55 : 1,
                            fontSize: 12,
                          }}
                        >
                          <button
                            type="button"
                            style={{
                              border: "none",
                              background: "transparent",
                              padding: 0,
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 5,
                            }}
                            onClick={() => onSelectMeasure(item.measure, bar?.startSec)}
                            title={item.detail || item.label}
                          >
                            <span className="mono" style={{ fontWeight: 600 }}>
                              m.{item.measure}
                            </span>
                            <span>{item.label}</span>
                          </button>
                          {item.status === "proposed" && onOverlayItemStatus && (
                            <>
                              <button
                                type="button"
                                className="btn btn-sm"
                                style={{ padding: "2px 6px", fontSize: 11 }}
                                onClick={() => onOverlayItemStatus(ov.id, item.id, "accepted")}
                              >
                                Accept
                              </button>
                              <button
                                type="button"
                                className="btn btn-ghost btn-sm"
                                style={{ padding: "2px 6px", fontSize: 11 }}
                                onClick={() => onOverlayItemStatus(ov.id, item.id, "rejected")}
                              >
                                Ignore
                              </button>
                            </>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })}
        </div>
      )}

      {showHeatmap && measureBreakdown.length > 0 && (
        <div className="heatmap-strip">
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
            }}
          >
            <span className="section-label">Bar-by-Bar Performance Map (click to seek)</span>
            {selectedMeasure !== null && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => onSelectMeasure(selectedMeasure)}
              >
                Clear m.{selectedMeasure} filter
              </button>
            )}
          </div>
          <div className="heatmap-grid">
            {measureBreakdown.map((m) => {
              const tone = scoreTone(m.overallScore);
              const isSelected = selectedMeasure === m.measure;
              return (
                <button
                  key={m.measure}
                  type="button"
                  className={`measure-cell tone-${tone} ${isSelected ? "selected" : ""}`}
                  onClick={() => onSelectMeasure(m.measure, m.startSec)}
                  title={`Measure ${m.measure}: ${m.overallScore}/100 · ${m.measuredBpm} BPM${
                    m.pedalBlurDetected ? " · Pedal blur detected" : ""
                  }`}
                >
                  <span className="measure-cell-num">m.{m.measure}</span>
                  <span className="measure-cell-score">{Math.round(m.overallScore)}</span>
                  <span className="measure-cell-meta">
                    {m.pedalBlurDetected
                      ? "Blur"
                      : m.expectedDynamic
                      ? m.expectedDynamic
                      : `${Math.round(m.measuredBpm)} bpm`}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
