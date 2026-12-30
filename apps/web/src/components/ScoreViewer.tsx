import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { OpenSheetMusicDisplay as OSMDType } from "opensheetmusicdisplay";
import { ArrowDown, ArrowUp, Loader2, Minimize2 } from "lucide-react";
import type { EditionSummary, PreviewMeasureTiming } from "@musix/music-core";
import { sanitizeMusicXmlForDisplay } from "../utils/sanitizeMusicXml";
import {
  buildTimedNoteheads,
  indexEngravedNoteheads,
  remeasureNoteheadCoords,
  renderScoreFxFrame,
  type IndexedNotehead,
} from "../utils/scoreFx";

interface CachedEngraving {
  html: string;
  notes: IndexedNotehead[];
}

// Cache engraved OSMD HTML + notehead coordinates so switching tabs is instant (0ms)
const MAX_SCORE_CACHE = 12;
const scoreRenderCache = new Map<string, CachedEngraving>();

function makeCacheKey(editionId: string, xmlLen: number, zoom: number, width: number): string {
  const widthBucket = Math.round(width / 40) * 40;
  return `${editionId}:${xmlLen}:${Math.round(zoom * 100)}:${widthBucket}`;
}

function putScoreCache(key: string, entry: CachedEngraving) {
  scoreRenderCache.delete(key);
  scoreRenderCache.set(key, entry);
  while (scoreRenderCache.size > MAX_SCORE_CACHE) {
    const oldest = scoreRenderCache.keys().next().value;
    if (oldest) scoreRenderCache.delete(oldest);
  }
}

interface ScoreViewerProps {
  workTitle?: string;
  composer?: string;
  edition: EditionSummary;
  musicXml: string | null;
  loadingXml: boolean;
  zoom: number;
  fullscreen?: boolean;
  onToggleFullscreen?: () => void;
  topBar?: ReactNode;
  playTime?: number;
  isPlaying?: boolean;
  measureTimings?: PreviewMeasureTiming[];
  onSeekTime?: (targetSec: number) => void;
}

export function ScoreViewer({
  workTitle,
  composer,
  edition,
  musicXml,
  loadingXml,
  zoom,
  fullscreen = false,
  onToggleFullscreen,
  topBar,
  playTime = 0,
  isPlaying = false,
  measureTimings,
  onSeekTime,
}: ScoreViewerProps) {
  const stageWrapRef = useRef<HTMLDivElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const fxCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const osmdRef = useRef<OSMDType | null>(null);
  const osmdHostRef = useRef<HTMLDivElement | null>(null);
  const loadedXmlRef = useRef<string | null>(null);
  const zoomRef = useRef<number>(zoom);
  const editionIdRef = useRef<string>(edition.id);

  const notesIndexRef = useRef<IndexedNotehead[]>([]);
  const noteElMapRef = useRef<Map<number, Element>>(new Map());
  const litIdsRef = useRef<Set<number>>(new Set());
  const lastAutoScrollYRef = useRef<number | null>(null);
  const latestActiveYRef = useRef<number | null>(null);
  const prevPlayTimeRef = useRef<number>(playTime);
  const prevIsPlayingRef = useRef<boolean>(isPlaying);
  const [renderRev, setRenderRev] = useState(0);
  const [autoFollow, setAutoFollow] = useState(true);
  const [followDirection, setFollowDirection] = useState<"up" | "down">("down");

  zoomRef.current = zoom;
  editionIdRef.current = edition.id;

  const [engraving, setEngraving] = useState(false);
  const [renderError, setRenderError] = useState<string | null>(null);

  const rebuildDomLookup = (el: HTMLDivElement) => {
    const map = new Map<number, Element>();
    el.querySelectorAll("[data-mnh]").forEach((node) => {
      const id = Number(node.getAttribute("data-mnh"));
      if (Number.isFinite(id)) map.set(id, node);
    });
    noteElMapRef.current = map;
    litIdsRef.current.clear();
    remeasureNoteheadCoords(notesIndexRef.current, el, map);
  };

  // Effect 1: Load MusicXML into OSMD (with instant cache hit on tab switch)
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    if (!musicXml) {
      el.innerHTML = "";
      notesIndexRef.current = [];
      noteElMapRef.current.clear();
      litIdsRef.current.clear();
      if (fxCanvasRef.current) fxCanvasRef.current.style.opacity = "0";
      osmdRef.current = null;
      osmdHostRef.current = null;
      loadedXmlRef.current = null;
      setEngraving(false);
      return;
    }

    let cancelled = false;
    setRenderError(null);
    lastAutoScrollYRef.current = null;

    const width = el.clientWidth || 1000;
    const cacheKey = makeCacheKey(edition.id, musicXml.length, zoomRef.current, width);
    const cached = scoreRenderCache.get(cacheKey);
    if (cached) {
      el.innerHTML = cached.html;
      notesIndexRef.current = cached.notes;
      rebuildDomLookup(el);
      osmdRef.current = null;
      osmdHostRef.current = null;
      loadedXmlRef.current = musicXml;
      setEngraving(false);
      setRenderRev((v) => v + 1);
      return;
    }

    setEngraving(true);
    let timerId: number | null = null;
    const rafId = window.requestAnimationFrame(() => {
      timerId = window.setTimeout(async () => {
        if (cancelled) return;
        try {
          const { OpenSheetMusicDisplay } = await import("opensheetmusicdisplay");
          if (cancelled) return;
          if (!osmdRef.current || osmdHostRef.current !== el) {
            el.innerHTML = "";
            osmdRef.current = new OpenSheetMusicDisplay(el, {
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
            const rules = osmdRef.current.EngravingRules;
            rules.PageTopMargin = 4.6;
            rules.PageBottomMargin = 2.8;
            rules.PageLeftMargin = 2.0;
            rules.PageRightMargin = 2.0;
            rules.StaffDistance = 5.6;
            rules.BetweenStaffDistance = 4.8;
            rules.MinimumDistanceBetweenSystems = 7.2;
            rules.SystemLeftMargin = 0;
            rules.RenderPartNames = false;
            rules.RenderPartAbbreviations = false;
            rules.VoiceSpacingMultiplierVexflow = 0.72;
            rules.VoiceSpacingAddendVexflow = 1.6;
            osmdHostRef.current = el;
          }
          await osmdRef.current.load(sanitizeMusicXmlForDisplay(musicXml));
          if (cancelled) return;
          loadedXmlRef.current = musicXml;
          osmdRef.current.zoom = zoomRef.current;
          osmdRef.current.render();

          const notes = indexEngravedNoteheads(osmdRef.current, el);
          notesIndexRef.current = notes;
          rebuildDomLookup(el);

          const finalW = el.clientWidth || width;
          putScoreCache(
            makeCacheKey(edition.id, musicXml.length, zoomRef.current, finalW),
            { html: el.innerHTML, notes }
          );
          setRenderRev((v) => v + 1);
        } catch (err) {
          if (!cancelled) {
            setRenderError(
              err instanceof Error ? err.message : "Unable to engrave MusicXML score."
            );
          }
        } finally {
          if (!cancelled) setEngraving(false);
        }
      }, 24);
    });

    return () => {
      cancelled = true;
      window.cancelAnimationFrame(rafId);
      if (timerId !== null) window.clearTimeout(timerId);
    };
  }, [edition.id, musicXml]);

  // Effect 2: Re-render on zoom change or fullscreen toggle (checking cache first)
  useEffect(() => {
    const el = containerRef.current;
    if (!el || !musicXml || !loadedXmlRef.current) return;

    const width = el.clientWidth || 1000;
    const cacheKey = makeCacheKey(edition.id, musicXml.length, zoom, width);
    const cached = scoreRenderCache.get(cacheKey);
    if (cached) {
      el.innerHTML = cached.html;
      notesIndexRef.current = cached.notes;
      rebuildDomLookup(el);
      setRenderRev((v) => v + 1);
      return;
    }

    let cancelled = false;
    const timer = window.setTimeout(async () => {
      if (cancelled) return;
      try {
        if (!osmdRef.current || osmdHostRef.current !== el) {
          const { OpenSheetMusicDisplay } = await import("opensheetmusicdisplay");
          if (cancelled) return;
          el.innerHTML = "";
          osmdRef.current = new OpenSheetMusicDisplay(el, {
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
          const rules = osmdRef.current.EngravingRules;
          rules.PageTopMargin = 4.6;
          rules.PageBottomMargin = 2.8;
          rules.PageLeftMargin = 2.0;
          rules.PageRightMargin = 2.0;
          rules.StaffDistance = 5.6;
          rules.BetweenStaffDistance = 4.8;
          rules.MinimumDistanceBetweenSystems = 7.2;
          rules.SystemLeftMargin = 0;
          rules.RenderPartNames = false;
          rules.RenderPartAbbreviations = false;
          rules.VoiceSpacingMultiplierVexflow = 0.72;
          rules.VoiceSpacingAddendVexflow = 1.6;
          osmdHostRef.current = el;
          await osmdRef.current.load(sanitizeMusicXmlForDisplay(musicXml));
          if (cancelled) return;
        }
        osmdRef.current.zoom = zoom;
        osmdRef.current.render();
        const notes = indexEngravedNoteheads(osmdRef.current, el);
        notesIndexRef.current = notes;
        rebuildDomLookup(el);
        putScoreCache(
          makeCacheKey(edition.id, musicXml.length, zoom, el.clientWidth || width),
          { html: el.innerHTML, notes }
        );
        setRenderRev((v) => v + 1);
      } catch {
        // ignore transient resize error
      }
    }, fullscreen ? 40 : 16);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [edition.id, musicXml, zoom, fullscreen]);

  // Effect 3: Instant DOM coordinate sync + debounced OSMD reflow on any screen resize
  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let lastWidth = el.clientWidth;
    let lastEngravedWidth = el.clientWidth;
    let lastHeight = el.scrollHeight;
    let debounceTimer: number | null = null;
    let cancelled = false;

    const ro = new ResizeObserver((entries) => {
      const nextWidth = Math.round(entries[0]?.contentRect.width ?? el.clientWidth);
      const nextHeight = el.scrollHeight;
      if (!nextWidth) return;

      // Immediately re-measure live SVG notehead coordinates on ANY width/height shift
      // (keeps canvas glow & firefly pixel-locked even while CSS scales SVG during live dragging!)
      if (Math.abs(nextWidth - lastWidth) >= 2 || Math.abs(nextHeight - lastHeight) >= 2) {
        lastWidth = nextWidth;
        lastHeight = nextHeight;
        if (remeasureNoteheadCoords(notesIndexRef.current, el, noteElMapRef.current)) {
          setRenderRev((v) => v + 1);
        }
      }

      if (Math.abs(nextWidth - lastEngravedWidth) < 28) return;
      if (debounceTimer !== null) window.clearTimeout(debounceTimer);
      debounceTimer = window.setTimeout(async () => {
        if (cancelled) return;
        const xml = loadedXmlRef.current;
        if (!xml) return;
        lastEngravedWidth = el.clientWidth || nextWidth;
        try {
          if (!osmdRef.current || osmdHostRef.current !== el) {
            const { OpenSheetMusicDisplay } = await import("opensheetmusicdisplay");
            if (cancelled) return;
            el.innerHTML = "";
            osmdRef.current = new OpenSheetMusicDisplay(el, {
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
            const rules = osmdRef.current.EngravingRules;
            rules.PageTopMargin = 4.6;
            rules.PageBottomMargin = 2.8;
            rules.PageLeftMargin = 2.0;
            rules.PageRightMargin = 2.0;
            rules.StaffDistance = 5.6;
            rules.BetweenStaffDistance = 4.8;
            rules.MinimumDistanceBetweenSystems = 7.2;
            rules.SystemLeftMargin = 0;
            rules.RenderPartNames = false;
            rules.RenderPartAbbreviations = false;
            rules.VoiceSpacingMultiplierVexflow = 0.72;
            rules.VoiceSpacingAddendVexflow = 1.6;
            osmdHostRef.current = el;
            await osmdRef.current.load(sanitizeMusicXmlForDisplay(xml));
            if (cancelled) return;
          }
          osmdRef.current.zoom = zoomRef.current;
          osmdRef.current.render();
          const notes = indexEngravedNoteheads(osmdRef.current, el);
          notesIndexRef.current = notes;
          rebuildDomLookup(el);
          putScoreCache(
            makeCacheKey(editionIdRef.current, xml.length, zoomRef.current, lastEngravedWidth),
            { html: el.innerHTML, notes }
          );
          setRenderRev((v) => v + 1);
        } catch {
          // ignore transient resize error
        }
      }, 180);
    });
    ro.observe(el);
    return () => {
      cancelled = true;
      if (debounceTimer !== null) window.clearTimeout(debounceTimer);
      ro.disconnect();
    };
  }, []);

  const { timedNotes, handArcs } = useMemo(
    () => buildTimedNoteheads(notesIndexRef.current, measureTimings),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [measureTimings, renderRev]
  );

  const scrollPlayheadIntoView = useCallback(
    (targetY: number, force = false) => {
      const host = containerRef.current;
      if (!host) return;
      if (fullscreen && stageWrapRef.current) {
        const scroller = stageWrapRef.current;
        const scrollerRect = scroller.getBoundingClientRect();
        const hostRect = host.getBoundingClientRect();
        const relY = hostRect.top - scrollerRect.top + targetY;
        const vh = scroller.clientHeight;
        if (force || relY < 110 || relY > vh - 110) {
          scroller.scrollTo({
            top: Math.max(0, scroller.scrollTop + relY - vh * 0.42),
            behavior: "smooth",
          });
        }
        return;
      }
      const hostRect = host.getBoundingClientRect();
      const absY = hostRect.top + targetY;
      const vh = window.innerHeight;
      if (force || absY < 140 || absY > vh - 110) {
        window.scrollTo({
          top: Math.max(0, window.scrollY + absY - vh * 0.42),
          behavior: "smooth",
        });
      }
    },
    [fullscreen]
  );

  // Manual-scroll yield: the instant the user wheels, swipes, or keys to scroll during playback,
  // release auto-follow so they can inspect any page freely without the scroll fighting them.
  useEffect(() => {
    if (!isPlaying) return;
    const yieldAutoFollow = () => {
      setAutoFollow((prev) => (prev ? false : prev));
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (
        e.key === "PageDown" ||
        e.key === "PageUp" ||
        e.key === "ArrowDown" ||
        e.key === "ArrowUp" ||
        e.key === "Home" ||
        e.key === "End"
      ) {
        yieldAutoFollow();
      }
    };
    const scroller = stageWrapRef.current;
    window.addEventListener("wheel", yieldAutoFollow, { passive: true });
    window.addEventListener("touchmove", yieldAutoFollow, { passive: true });
    window.addEventListener("keydown", onKeyDown, { passive: true });
    scroller?.addEventListener("wheel", yieldAutoFollow, { passive: true });
    scroller?.addEventListener("touchmove", yieldAutoFollow, { passive: true });
    return () => {
      window.removeEventListener("wheel", yieldAutoFollow);
      window.removeEventListener("touchmove", yieldAutoFollow);
      window.removeEventListener("keydown", onKeyDown);
      scroller?.removeEventListener("wheel", yieldAutoFollow);
      scroller?.removeEventListener("touchmove", yieldAutoFollow);
    };
  }, [isPlaying]);

  // Re-engage auto-follow cleanly on new playback start, manual seek jump, or sheet switch
  useEffect(() => {
    setAutoFollow(true);
    lastAutoScrollYRef.current = null;
  }, [edition.id]);

  useEffect(() => {
    const startedNow = isPlaying && !prevIsPlayingRef.current;
    const jumped = Math.abs(playTime - prevPlayTimeRef.current) > 0.65;
    prevIsPlayingRef.current = isPlaying;
    prevPlayTimeRef.current = playTime;
    if (startedNow || jumped) {
      setAutoFollow(true);
      lastAutoScrollYRef.current = null;
    }
  }, [isPlaying, playTime]);

  const currentMeasureNum = useMemo<number | null>(() => {
    if (!measureTimings?.length) return null;
    const hit = measureTimings.find(
      (m) => playTime >= m.startSec - 0.05 && playTime < m.endSec
    );
    return hit?.measure ?? null;
  }, [measureTimings, playTime]);

  // Effect 4: 60fps Firefly & Embers animation + respectful Auto-Follow scrolling
  useEffect(() => {
    const canvas = fxCanvasRef.current;
    const host = containerRef.current;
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
    if (activeY !== null) {
      latestActiveYRef.current = activeY;
    }

    if (isPlaying && activeY !== null) {
      if (autoFollow) {
        // Bucket by ~160px (full grand-staff system height) so RH/LH hand alternation never jitters scroll
        const systemBucket = Math.round(activeY / 160) * 160;
        if (lastAutoScrollYRef.current !== systemBucket) {
          lastAutoScrollYRef.current = systemBucket;
          scrollPlayheadIntoView(activeY, false);
        }
      } else {
        const hostRect = host.getBoundingClientRect();
        const refTop = fullscreen && stageWrapRef.current
          ? stageWrapRef.current.getBoundingClientRect().top
          : 0;
        const relY = hostRect.top - refTop + activeY;
        const vh = fullscreen && stageWrapRef.current
          ? stageWrapRef.current.clientHeight
          : window.innerHeight;
        const nextDir: "up" | "down" = relY < vh * 0.5 ? "up" : "down";
        setFollowDirection((prev) => (prev === nextDir ? prev : nextDir));
      }
    }
  }, [playTime, isPlaying, timedNotes, handArcs, autoFollow, fullscreen, scrollPlayheadIntoView]);

  useEffect(() => {
    return () => {
      try {
        osmdRef.current?.clear();
      } catch {
        // ignore
      }
      osmdRef.current = null;
      osmdHostRef.current = null;
      loadedXmlRef.current = null;
    };
  }, []);

  const handleCanvasClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!onSeekTime || !timedNotes.length) return;
    const target = e.target as Element | null;
    const noteNode = target?.closest?.("[data-mnh]");
    if (!noteNode) return;
    const id = Number(noteNode.getAttribute("data-mnh"));
    const timed = timedNotes.find((n) => n.id === id);
    if (!timed) return;
    setAutoFollow(true);
    lastAutoScrollYRef.current = null;
    onSeekTime(timed.startSec);
  };

  const handleResumeFollow = () => {
    setAutoFollow(true);
    lastAutoScrollYRef.current = null;
    if (latestActiveYRef.current !== null) {
      scrollPlayheadIntoView(latestActiveYRef.current, true);
    }
  };

  const showSpinner = loadingXml || engraving;

  return (
    <section
      className={`score-sheet-frame ${fullscreen ? "fullscreen" : ""}`}
      aria-label="Sheet Music Engraving"
    >
      {fullscreen && (
        <div className="score-fullscreen-header">
          <div style={{ minWidth: 0 }}>
            <div style={{ fontFamily: '"Baskerville", "Times New Roman", Georgia, serif', fontSize: 19, fontWeight: 600, lineHeight: 1.2 }}>
              {workTitle || edition.label}
            </div>
            <div className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 2 }}>
              {composer ? `${composer} · ` : ""}{edition.keySignature} · {edition.timeSignature} · {edition.measureCount} bars
            </div>
          </div>
          {onToggleFullscreen && (
            <button
              type="button"
              className="btn btn-sm"
              onClick={onToggleFullscreen}
              title="Exit Full Screen (Esc or F)"
            >
              <Minimize2 size={14} />
              Exit Full Screen
            </button>
          )}
        </div>
      )}

      {topBar}

      <div ref={stageWrapRef} className={`osmd-stage-wrap ${fullscreen ? "fullscreen-scroll" : ""}`}>
        {workTitle && !renderError && (
          <header className="sheet-paper-title-block" aria-label="Sheet Music Title">
            <h3 className="sheet-paper-title">{workTitle}</h3>
            {composer && (
              <div className="sheet-paper-meta-row" style={{ justifyContent: "flex-end" }}>
                <div className="sheet-paper-credits">
                  {composer.split(" · ").map((line, i) => (
                    <span
                      key={i}
                      className={i === 0 ? "sheet-paper-composer" : "sheet-paper-arranger"}
                    >
                      {line}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </header>
        )}
        <div
          className="osmd-canvas-stage"
          style={{ display: renderError ? "none" : "block" }}
          onClick={handleCanvasClick}
        >
          <div
            ref={containerRef}
            className="osmd-canvas"
            style={{ opacity: showSpinner ? 0.35 : 1 }}
          />
          <canvas ref={fxCanvasRef} className="score-fx-canvas" aria-hidden="true" />
        </div>
        {showSpinner && (
          <div className="osmd-overlay-state">
            <Loader2 size={16} className="spin" />
            <span>Engraving sheet music...</span>
          </div>
        )}
        {!showSpinner && renderError && (
          <div className="empty-state" style={{ color: "var(--tone-bad)" }}>
            {renderError}
          </div>
        )}
      </div>

      {isPlaying && !autoFollow && (
        <button
          type="button"
          className="score-follow-pill"
          onClick={handleResumeFollow}
          title="Jump back to the playing measure and resume auto-scroll"
        >
          {followDirection === "up" ? <ArrowUp size={13} /> : <ArrowDown size={13} />}
          <span>{currentMeasureNum ? `Follow m.${currentMeasureNum}` : "Follow playhead"}</span>
        </button>
      )}
    </section>
  );
}
