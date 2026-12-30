import type { OpenSheetMusicDisplay as OSMDType } from "opensheetmusicdisplay";
import type { PreviewMeasureTiming } from "@musix/music-core";

export interface IndexedNotehead {
  id: number;
  measureIndex: number; // 0-based sequential measure index in OSMD GraphicSheet.MeasureList
  measure: number;
  systemId?: number | null;
  relStart: number; // 0..1 inside measure
  relEnd: number; // 0..1.25 inside measure
  cx: number; // exact notehead center X relative to stage
  cy: number; // exact notehead center Y relative to stage
  staffIdx: number; // 0 = RH, 1 = LH
  isGrace: boolean;
}

export interface TimedNotehead extends IndexedNotehead {
  startSec: number;
  endSec: number;
}

export interface HandOnsetPoint {
  timeSec: number;
  x: number;
  y: number;
  systemId?: number | null;
}

interface EmberParticle {
  x: number;
  y: number;
  vx: number;
  vy: number;
  age: number;
  life: number;
  size: number;
  isRh: boolean;
}

interface CanvasFxState {
  embers: EmberParticle[];
  triggeredIds: Set<number>;
  lastPlayTime: number;
  seekAnchorSec: number;
  lastFrameMs: number;
}

// Per-canvas lightweight particle state so ScoreViewer and CatalogPreviewModal each run smoothly
const fxStateMap = new WeakMap<HTMLCanvasElement, CanvasFxState>();

function getFxState(canvas: HTMLCanvasElement): CanvasFxState {
  let st = fxStateMap.get(canvas);
  if (!st) {
    st = {
      embers: [],
      triggeredIds: new Set(),
      lastPlayTime: -1,
      seekAnchorSec: -1,
      lastFrameMs: performance.now(),
    };
    fxStateMap.set(canvas, st);
  }
  return st;
}

interface FireflyPalette {
  rgb: [number, number, number];
  coreHex: string;
}

// Option 2 ("Firefly & Embers / 流萤火星") palette calibrated for crisp legibility on warm sheet paper
const RH_FIREFLY: FireflyPalette = {
  rgb: [245, 158, 11], // warm amber-gold firefly (melody)
  coreHex: "#d97706",
};

const LH_FIREFLY: FireflyPalette = {
  rgb: [14, 165, 233], // moonlit sky-sapphire firefly (accompaniment)
  coreHex: "#0284c7",
};

function rgba(rgb: [number, number, number], a: number): string {
  return `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${Math.max(0, Math.min(1, a)).toFixed(3)})`;
}

/**
 * Extract exact SVG center coordinates (cx, cy) for every engraved NOTEHEAD (never stems!)
 * from OSMD's GraphicSheet, stamping `data-mnh` on each notehead SVG element so only
 * noteheads illuminate while preserving exact solid vs. hollow notehead shapes.
 */
export function indexEngravedNoteheads(
  osmd: OSMDType,
  containerEl: HTMLDivElement
): IndexedNotehead[] {
  const notes: IndexedNotehead[] = [];
  const containerRect = containerEl.getBoundingClientRect();
  if (containerRect.width <= 0) return notes;

  try {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const measureList: any[][] = (osmd as any)?.GraphicSheet?.MeasureList ?? [];
    let seq = 0;

    for (let mIdx = 0; mIdx < measureList.length; mIdx++) {
      const staffMeasures = measureList[mIdx];
      if (!Array.isArray(staffMeasures)) continue;

      let mDurWhole = 0;
      let isImplicitPickup = false;
      for (const gm of staffMeasures) {
        const sm = gm?.parentSourceMeasure;
        const d = sm?.Duration?.RealValue;
        if (typeof d === "number" && d > 0) {
          mDurWhole = Math.max(mDurWhole, d);
        }
        if (sm?.ImplicitMeasure || gm?.MeasureNumber === 0) {
          isImplicitPickup = true;
        }
      }

      // Compute actual note span across all staves in this measure so pickup/anacrusis bars
      // (whose TimeSignature duration is full-bar while actual audio span is partial) map 0..1 accurately!
      let actualBarSpan = 0;
      for (const gm of staffMeasures) {
        if (!gm) continue;
        const staffEntries = Array.isArray(gm.staffEntries) ? gm.staffEntries : [];
        for (const se of staffEntries) {
          const rel = Number(se?.relInMeasureTimestamp?.RealValue ?? 0);
          for (const gve of se?.graphicalVoiceEntries ?? []) {
            for (const gn of gve?.notes ?? []) {
              const len = Number(gn?.sourceNote?.Length?.RealValue ?? 0);
              actualBarSpan = Math.max(actualBarSpan, rel + Math.max(0, len));
            }
          }
        }
      }
      const isPickupSpan =
        (mIdx === 0 || isImplicitPickup) &&
        actualBarSpan > 0.05 &&
        (mDurWhole <= 0 || actualBarSpan < mDurWhole * 0.92);
      const sharedBarDenom = Math.max(
        0.125,
        isPickupSpan ? actualBarSpan : mDurWhole || actualBarSpan || 1.0
      );

      for (let staffIdx = 0; staffIdx < staffMeasures.length; staffIdx++) {
        const gm = staffMeasures[staffIdx];
        if (!gm) continue;
        const mNum =
          typeof gm.MeasureNumber === "number" && gm.MeasureNumber >= 0
            ? gm.MeasureNumber
            : mIdx + 1;
        const rawSysId = gm?.parentMusicSystem?.Id ?? gm?.ParentMusicSystem?.Id;
        const systemId = typeof rawSysId === "number" ? rawSysId : null;

        const staffEntries = Array.isArray(gm.staffEntries) ? gm.staffEntries : [];
        const barDenom = sharedBarDenom;

        for (const se of staffEntries) {
          const relWhole = Number(se?.relInMeasureTimestamp?.RealValue ?? 0);
          const relStart = Math.max(0, Math.min(0.995, relWhole / barDenom));
          const gves = Array.isArray(se?.graphicalVoiceEntries) ? se.graphicalVoiceEntries : [];

          for (const gve of gves) {
            const gNotes = Array.isArray(gve?.notes) ? gve.notes : [];
            for (const gn of gNotes) {
              if (!gn || gn?.sourceNote?.isRest?.()) continue;

              const headEls: Element[] =
                typeof gn.getNoteheadSVGs === "function"
                  ? (gn.getNoteheadSVGs() ?? []).filter(Boolean)
                  : [];

              const targets: Element[] =
                headEls.length > 0
                  ? headEls
                  : ([gn?.getSVGGElement?.() || gn?.getVFNoteSVG?.()].filter(Boolean) as Element[]);

              const isGrace =
                Boolean(gn?.sourceNote?.isGrace) ||
                Number(gn?.sourceNote?.Length?.RealValue ?? 0.125) <= 0;
              const durWhole = isGrace
                ? 0.03
                : Math.max(0.03, Number(gn?.sourceNote?.Length?.RealValue ?? 0.125));
              const relEnd = Math.min(1.15, relStart + durWhole / barDenom);

              for (const el of targets) {
                if (el.hasAttribute("data-mnh")) continue;
                if (typeof el.getBoundingClientRect !== "function") continue;
                const rect = el.getBoundingClientRect();
                if (rect.width <= 0 && rect.height <= 0) continue;

                seq += 1;
                el.setAttribute("data-mnh", String(seq));
                el.setAttribute("data-mhand", staffIdx === 0 ? "rh" : "lh");

                notes.push({
                  id: seq,
                  measureIndex: mIdx,
                  measure: mNum,
                  systemId,
                  relStart,
                  relEnd,
                  cx: rect.left - containerRect.left + containerEl.scrollLeft + rect.width * 0.5,
                  cy: rect.top - containerRect.top + containerEl.scrollTop + rect.height * 0.5,
                  staffIdx,
                  isGrace,
                });
              }
            }
          }
        }
      }
    }
  } catch {
    // Visual enhancement only; never break engraving
  }

  notes.sort(
    (a, b) =>
      a.measureIndex - b.measureIndex ||
      a.relStart - b.relStart ||
      (a.isGrace === b.isGrace ? 0 : a.isGrace ? -1 : 1) ||
      a.cx - b.cx
  );
  return notes;
}

/**
 * Instantly re-measure live (cx, cy) notehead centers from the current DOM SVG geometry.
 * Keeps the canvas halo & firefly 100% pixel-locked during live window resizes, CSS SVG scaling,
 * fullscreen centering, or cache restores without waiting for a full OSMD re-engrave.
 */
export function remeasureNoteheadCoords(
  notes: IndexedNotehead[],
  containerEl: HTMLDivElement,
  elMap: Map<number, Element>
): boolean {
  if (notes.length === 0) return false;
  const containerRect = containerEl.getBoundingClientRect();
  if (containerRect.width <= 0 || containerRect.height <= 0) return false;
  const scrollL = containerEl.scrollLeft || 0;
  const scrollT = containerEl.scrollTop || 0;
  let updated = false;
  for (const n of notes) {
    const el = elMap.get(n.id);
    if (!el || typeof el.getBoundingClientRect !== "function") continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 && rect.height <= 0) continue;
    const nextCx = rect.left - containerRect.left + scrollL + rect.width * 0.5;
    const nextCy = rect.top - containerRect.top + scrollT + rect.height * 0.5;
    if (Math.abs(nextCx - n.cx) > 0.4 || Math.abs(nextCy - n.cy) > 0.4) {
      n.cx = nextCx;
      n.cy = nextCy;
      updated = true;
    }
  }
  return updated;
}

export function buildTimedNoteheads(
  indexed: IndexedNotehead[],
  measureTimings: PreviewMeasureTiming[] | undefined
): {
  timedNotes: TimedNotehead[];
  handArcs: { rh: HandOnsetPoint[]; lh: HandOnsetPoint[] };
  timingByMeasure: Map<number, PreviewMeasureTiming>;
} {
  const timings = measureTimings ?? [];
  const timingByMeasure = new Map<number, PreviewMeasureTiming>();
  for (const mt of timings) {
    timingByMeasure.set(mt.measure, mt);
  }

  // OSMD auto-numbers pickup/anacrusis measures as MeasureNumber=0 even when MusicXML/music21
  // numbers them starting at measure=1 (e.g. Chopin Nocturne Op. 9 No. 1). Whenever measureTimings
  // is a contiguous timeline from the opening bar, match 1-to-1 by sequential measureIndex so
  // pickup numbering differences can never shift the animation by +1 full measure!
  const useSequentialIndex =
    timings.length > 0 && timings[0].measure <= 1;

  const timedNotes: TimedNotehead[] = [];
  for (const n of indexed) {
    const mt =
      useSequentialIndex && n.measureIndex >= 0 && n.measureIndex < timings.length
        ? timings[n.measureIndex]
        : timingByMeasure.get(n.measure);
    if (!mt) continue;
    const span = Math.max(0.1, mt.endSec - mt.startSec);
    let startSec = mt.startSec + n.relStart * span;
    let endSec = Math.max(startSec + 0.14, mt.startSec + n.relEnd * span);
    if (n.isGrace) {
      startSec = Math.max(0.02, startSec - 0.072);
      endSec = startSec + 0.095;
    }
    timedNotes.push({ ...n, startSec, endSec });
  }
  timedNotes.sort((a, b) => a.startSec - b.startSec || a.cx - b.cx);

  const buildHand = (staffIdx: number): HandOnsetPoint[] => {
    const pts: HandOnsetPoint[] = [];
    for (const n of timedNotes) {
      if (n.staffIdx !== staffIdx) continue;
      const prev = pts[pts.length - 1];
      if (prev && Math.abs(prev.timeSec - n.startSec) < 0.025) {
        if (staffIdx === 0 ? n.cy < prev.y : n.cy > prev.y) {
          prev.x = n.cx;
          prev.y = n.cy;
          prev.systemId = n.systemId ?? prev.systemId;
        }
      } else {
        pts.push({ timeSec: n.startSec, x: n.cx, y: n.cy, systemId: n.systemId ?? null });
      }
    }
    return pts;
  };

  return {
    timedNotes,
    handArcs: { rh: buildHand(0), lh: buildHand(1) },
    timingByMeasure,
  };
}

const LINE_EXIT_END = 0.34;
const LINE_ENTER_START = 0.66;

function isSameSystemLine(a: HandOnsetPoint, b: HandOnsetPoint): boolean {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  if (
    typeof a.systemId === "number" &&
    typeof b.systemId === "number"
  ) {
    return a.systemId === b.systemId && dx > -48;
  }
  return Math.abs(dy) < 95 && dx > -24;
}

function evalFireflyArc(
  a: HandOnsetPoint,
  b: HandOnsetPoint,
  u: number
): { x: number; y: number; alpha: number } | null {
  const dx = b.x - a.x;
  const dy = b.y - a.y;

  if (isSameSystemLine(a, b)) {
    const dist = Math.hypot(dx, dy);
    const dt = b.timeSec - a.timeSec;
    const height = Math.max(15, Math.min(48, dist * 0.38 + Math.min(dt, 1.3) * 6));
    return {
      x: a.x + dx * u,
      y: a.y + dy * u - 4 * height * u * (1 - u),
      alpha: 1,
    };
  }

  // Cross-line transition: gracefully lift & dissolve off the end of the current system,
  // stay dark through the middle gap, then materialize smoothly descending onto the next system.
  if (u <= LINE_EXIT_END) {
    const t = Math.max(0, Math.min(1, u / LINE_EXIT_END));
    const ease = 1 - (1 - t) * (1 - t);
    return {
      x: a.x + 26 * ease,
      y: a.y - 22 * Math.sin(t * Math.PI * 0.65),
      alpha: Math.max(0, Math.pow(1 - t, 1.25)),
    };
  }
  if (u >= LINE_ENTER_START) {
    const t = Math.max(0, Math.min(1, (u - LINE_ENTER_START) / (1 - LINE_ENTER_START)));
    const ease = t * t;
    return {
      x: b.x - 26 * (1 - ease),
      y: b.y - 22 * Math.sin((1 - t) * Math.PI * 0.65),
      alpha: Math.min(1, Math.pow(t, 0.85)),
    };
  }
  return null;
}

export function sampleFireflyRibbon(
  a: HandOnsetPoint,
  b: HandOnsetPoint,
  u: number,
  span: number
): {
  headY: number;
  points: Array<{ x: number; y: number; alpha: number; frac: number }>;
} {
  const head = evalFireflyArc(a, b, u);
  if (!head) {
    return { headY: u < 0.5 ? a.y : b.y, points: [] };
  }

  const sameLine = isSameSystemLine(a, b);
  const rawTail = Math.min(0.65, Math.max(0.35, 0.25 / Math.max(0.18, span)));

  // Clamp startU strictly within the active phase so an arriving ribbon on the next line
  // NEVER samples points from the departing tail on the previous line!
  let startU: number;
  if (sameLine) {
    startU = Math.max(0, u - rawTail);
  } else if (u <= LINE_EXIT_END) {
    startU = Math.max(0, u - Math.min(rawTail * 0.55, LINE_EXIT_END * 0.75));
  } else {
    startU = Math.max(LINE_ENTER_START, u - Math.min(rawTail * 0.55, (1 - LINE_ENTER_START) * 0.75));
  }

  if (u - startU < 0.008) {
    return { headY: head.y, points: [] };
  }

  const steps = 18;
  const points: Array<{ x: number; y: number; alpha: number; frac: number }> = [];
  for (let i = 0; i <= steps; i++) {
    const frac = i / steps;
    const sampleU = startU + (u - startU) * frac;
    const p = evalFireflyArc(a, b, sampleU);
    if (p) {
      points.push({ x: p.x, y: p.y, alpha: p.alpha, frac });
    }
  }
  return { headY: head.y, points };
}

/**
 * Draw a silky continuous tapered firefly ribbon (zero beaded segments!) tipped by a tiny
 * glowing pinpoint firefly star (solid 2.2px core, never a white-centered hollow donut!).
 */
function drawFireflyRibbon(
  ctx: CanvasRenderingContext2D,
  pts: Array<{ x: number; y: number; alpha: number; frac: number }>,
  palette: FireflyPalette
) {
  if (pts.length < 2) return;
  // Safety guard: never bridge a huge discontinuity across separate staff systems
  for (let i = 1; i < pts.length; i++) {
    if (Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y) > 120) {
      return;
    }
  }
  const head = pts[pts.length - 1];
  const tail = pts[0];

  const leftSide: Array<[number, number]> = [];
  const rightSide: Array<[number, number]> = [];
  const maxHalfWidth = 1.65;

  for (let i = 0; i < pts.length; i++) {
    const prev = pts[Math.max(0, i - 1)];
    const next = pts[Math.min(pts.length - 1, i + 1)];
    const tx = next.x - prev.x;
    const ty = next.y - prev.y;
    const len = Math.hypot(tx, ty) || 1;
    const nx = -ty / len;
    const ny = tx / len;
    const hw = maxHalfWidth * Math.pow(pts[i].frac, 1.5);
    leftSide.push([pts[i].x + nx * hw, pts[i].y + ny * hw]);
    rightSide.push([pts[i].x - nx * hw, pts[i].y - ny * hw]);
  }

  ctx.save();
  const grad = ctx.createLinearGradient(tail.x, tail.y, head.x, head.y);
  grad.addColorStop(0, rgba(palette.rgb, 0));
  grad.addColorStop(0.55, rgba(palette.rgb, 0.34 * head.alpha));
  grad.addColorStop(1, rgba(palette.rgb, 0.85 * head.alpha));

  ctx.beginPath();
  ctx.moveTo(leftSide[0][0], leftSide[0][1]);
  for (let i = 1; i < leftSide.length; i++) {
    ctx.lineTo(leftSide[i][0], leftSide[i][1]);
  }
  for (let i = rightSide.length - 1; i >= 0; i--) {
    ctx.lineTo(rightSide[i][0], rightSide[i][1]);
  }
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  // Warm soft firefly aura
  const aura = ctx.createRadialGradient(head.x, head.y, 0, head.x, head.y, 12);
  aura.addColorStop(0, rgba(palette.rgb, 0.85 * head.alpha));
  aura.addColorStop(0.38, rgba(palette.rgb, 0.30 * head.alpha));
  aura.addColorStop(1, rgba(palette.rgb, 0));
  ctx.fillStyle = aura;
  ctx.beginPath();
  ctx.arc(head.x, head.y, 12, 0, Math.PI * 2);
  ctx.fill();

  // Tiny solid pinpoint firefly spark (2.2px — unmistakably a firefly, never a notehead!)
  ctx.globalAlpha = head.alpha;
  ctx.fillStyle = palette.coreHex;
  ctx.beginPath();
  ctx.arc(head.x, head.y, 2.2, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

function drawHandFirefly(
  ctx: CanvasRenderingContext2D,
  pts: HandOnsetPoint[],
  playTime: number,
  palette: FireflyPalette,
  bandTop: number,
  bandBottom: number
): number | null {
  if (pts.length === 0) return null;

  let lo = 0;
  let hi = pts.length - 1;
  let idx = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (pts[mid].timeSec <= playTime) {
      idx = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }

  if (idx < 0) return pts[0].y;
  const a = pts[idx];
  const b = pts[idx + 1];
  if (!b) return a.y;

  const span = Math.max(0.04, b.timeSec - a.timeSec);
  const u = Math.max(0, Math.min(1, (playTime - a.timeSec) / span));
  const dist = Math.hypot(b.x - a.x, b.y - a.y);
  if (dist < 10) return a.y;

  const { headY, points: ribbonPts } = sampleFireflyRibbon(a, b, u, span);
  if (headY < bandTop - 80 || headY > bandBottom + 80) return headY;
  if (ribbonPts.length >= 2) {
    drawFireflyRibbon(ctx, ribbonPts, palette);
  }
  return headY;
}

function spawnEmbers(state: CanvasFxState, note: TimedNotehead) {
  const isRh = note.staffIdx === 0;
  const count = isRh ? 7 : 4;
  // Cap active particles so dense Liszt/Chopin runs stay silky 60fps
  if (state.embers.length > 220) {
    state.embers.splice(0, count);
  }
  for (let i = 0; i < count; i++) {
    const ang = -Math.PI * 0.5 + (Math.random() - 0.5) * 1.55;
    const spd = 14 + Math.random() * 26;
    state.embers.push({
      x: note.cx + (Math.random() - 0.5) * 6,
      y: note.cy + (Math.random() - 0.5) * 4,
      vx: Math.cos(ang) * spd * 0.68,
      vy: Math.sin(ang) * spd - 9,
      age: 0,
      life: 0.72 + Math.random() * 0.56,
      size: 1.15 + Math.random() * 1.65,
      isRh,
    });
  }
}

/**
 * Determine which noteheads should be illuminated and/or carry a fading radial bloom at `playTime`.
 * Strictly excludes already-finished notes ending at or before `playTime` from notehead illumination,
 * and suppresses pre-seek afterglow tails so jumping to a clicked note lights only the exact chord there.
 */
export function computeActiveNoteGlows(
  timedNotes: TimedNotehead[],
  playTime: number,
  isPlaying: boolean,
  seekAnchorSec: number
): {
  glowingNotes: Array<{ note: TimedNotehead; alpha: number }>;
  litIds: Set<number>;
  focusY: number | null;
} {
  const glowTailSec = 0.45;
  const glowingNotes: Array<{ note: TimedNotehead; alpha: number }> = [];
  const litIds = new Set<number>();
  let focusY: number | null = null;

  for (const n of timedNotes) {
    if (n.startSec > playTime + 0.015) break;
    const strikeAge = playTime - n.startSec;
    const noteDur = Math.max(0.01, n.endSec - n.startSec);
    // Stop illumination just before the boundary so a note ending at barline t never overlaps the new beat at t
    const effEndSec = n.startSec + Math.max(0.008, noteDur - Math.min(0.005, noteDur * 0.15));
    const ageFromEnd = playTime - effEndSec;

    if (ageFromEnd <= 0) {
      // Currently sounding note
      const alpha = strikeAge < 0 ? Math.max(0, 1 + strikeAge / 0.015) : 1.0;
      if (alpha > 0.03) {
        glowingNotes.push({ note: n, alpha });
        if (strikeAge >= -0.012) {
          litIds.add(n.id);
          if (focusY === null) focusY = n.cy;
        }
      }
    } else if (isPlaying && ageFromEnd <= glowTailSec && n.endSec > seekAnchorSec + 0.01) {
      // Smooth post-release afterglow ONLY for notes that actually finished after the last seek
      const alpha = Math.max(0, 1 - ageFromEnd / glowTailSec);
      if (alpha > 0.03) {
        glowingNotes.push({ note: n, alpha });
      }
    }
  }

  return { glowingNotes, litIds, focusY };
}

/**
 * Render one 60fps frame of Option 2: Firefly & Embers (流萤火星).
 * Golden (RH) & sapphire (LH) fireflies leap note-to-note in graceful parabolas;
 * struck noteheads illuminate softly and release rising glowing embers that curl upward and dissolve.
 */
export function renderScoreFxFrame(params: {
  canvas: HTMLCanvasElement;
  host: HTMLDivElement;
  elMap: Map<number, Element>;
  prevLit: Set<number>;
  timedNotes: TimedNotehead[];
  handArcs: { rh: HandOnsetPoint[]; lh: HandOnsetPoint[] };
  playTime: number;
  isPlaying: boolean;
}): { nextLit: Set<number>; activeY: number | null } {
  const { canvas, host, elMap, prevLit, timedNotes, handArcs, playTime, isPlaying } = params;
  const state = getFxState(canvas);

  const nowMs = performance.now();
  const dt = Math.min(0.05, Math.max(0.001, (nowMs - state.lastFrameMs) / 1000));
  state.lastFrameMs = nowMs;

  const showFx = isPlaying || playTime > 0.05;
  const stageW = host.clientWidth;
  const stageH = host.scrollHeight || host.clientHeight;
  if (!showFx || timedNotes.length === 0 || stageW <= 0 || stageH <= 0) {
    for (const id of prevLit) {
      elMap.get(id)?.classList.remove("score-notehead-lit");
    }
    state.embers.length = 0;
    state.triggeredIds.clear();
    state.lastPlayTime = playTime;
    state.seekAnchorSec = playTime;
    canvas.style.opacity = "0";
    return { nextLit: new Set(), activeY: null };
  }

  // Detect seek jump (backward, large forward jump, or paused scrub) and anchor glow suppression cleanly
  const isSeekJump =
    state.lastPlayTime < 0 ||
    playTime < state.lastPlayTime - 0.05 ||
    playTime - state.lastPlayTime > 0.6;
  if (isSeekJump) {
    state.triggeredIds.clear();
    state.embers.length = 0;
    state.seekAnchorSec = playTime;
  } else if (!isPlaying) {
    state.seekAnchorSec = playTime;
  }
  const prevPlay = state.lastPlayTime;
  state.lastPlayTime = playTime;

  // Emit rising embers on the exact moment each note strikes during continuous playback
  if (isPlaying && !isSeekJump) {
    for (const n of timedNotes) {
      if (n.startSec > playTime + 0.02) break;
      const strikeAge = playTime - n.startSec;
      if (
        strikeAge >= 0 &&
        strikeAge < 0.25 &&
        !state.triggeredIds.has(n.id) &&
        (prevPlay < 0 || n.startSec >= prevPlay - 0.05)
      ) {
        state.triggeredIds.add(n.id);
        spawnEmbers(state, n);
      }
    }
  }

  const { glowingNotes, litIds: nextLit, focusY: initialFocusY } = computeActiveNoteGlows(
    timedNotes,
    playTime,
    isPlaying,
    state.seekAnchorSec
  );
  let focusY = initialFocusY;

  // Update ember physics (gentle upward drift + sinusoidal breeze curl + smooth 消逝 fade)
  if (isPlaying || state.embers.length > 0) {
    for (let i = state.embers.length - 1; i >= 0; i--) {
      const p = state.embers[i];
      p.age += dt;
      if (p.age >= p.life) {
        state.embers.splice(i, 1);
        continue;
      }
      p.x += p.vx * dt;
      p.y += p.vy * dt;
      p.vx += Math.sin(p.age * 7 + p.y * 0.09) * 16 * dt;
      p.vy *= 0.985;
    }
  }

  // Update crisp notehead-only SVG ink illumination
  for (const id of prevLit) {
    if (!nextLit.has(id)) elMap.get(id)?.classList.remove("score-notehead-lit");
  }
  for (const id of nextLit) {
    if (!prevLit.has(id)) elMap.get(id)?.classList.add("score-notehead-lit");
  }

  if (focusY === null && glowingNotes.length > 0) {
    focusY = glowingNotes[glowingNotes.length - 1].note.cy;
  }
  const estCenterY =
    focusY ??
    (handArcs.rh.find((p) => p.timeSec >= playTime)?.y ??
      handArcs.lh.find((p) => p.timeSec >= playTime)?.y ??
      0);

  const bandHeight = Math.min(stageH, 920);
  const bandTop = Math.max(
    0,
    Math.min(stageH - bandHeight, Math.round(estCenterY - bandHeight * 0.45))
  );
  const bandBottom = bandTop + bandHeight;

  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const targetW = Math.round(stageW * dpr);
  const targetH = Math.round(bandHeight * dpr);
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
  canvas.style.left = `${host.offsetLeft}px`;
  canvas.style.top = `${host.offsetTop}px`;
  canvas.style.width = `${stageW}px`;
  canvas.style.height = `${bandHeight}px`;
  canvas.style.transform = `translate3d(0, ${bandTop}px, 0)`;
  canvas.style.opacity = "1";

  const ctx = canvas.getContext("2d");
  if (!ctx) return { nextLit, activeY: focusY };

  ctx.setTransform(dpr, 0, 0, dpr, 0, -bandTop * dpr);
  ctx.clearRect(0, bandTop, stageW, bandHeight);

  // 1. Soft warm golden / sapphire backlit bloom behind sounding noteheads (preserves exact solid/hollow shapes!)
  for (const { note, alpha } of glowingNotes) {
    if (note.cy < bandTop - 40 || note.cy > bandBottom + 40) continue;
    const pal = note.staffIdx === 0 ? RH_FIREFLY : LH_FIREFLY;
    const g = ctx.createRadialGradient(note.cx, note.cy, 0, note.cx, note.cy, 17);
    g.addColorStop(0, rgba(pal.rgb, alpha * 0.42));
    g.addColorStop(0.5, rgba(pal.rgb, alpha * 0.16));
    g.addColorStop(1, rgba(pal.rgb, 0));
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(note.cx, note.cy, 17, 0, Math.PI * 2);
    ctx.fill();
  }

  // 2. Smooth parabolic firefly ribbons (LH sapphire + RH gold)
  const lhY = drawHandFirefly(ctx, handArcs.lh, playTime, LH_FIREFLY, bandTop, bandBottom);
  const rhY = drawHandFirefly(ctx, handArcs.rh, playTime, RH_FIREFLY, bandTop, bandBottom);

  // 3. Rising glowing embers drifting upward & dissolving into air (消逝感)
  for (const p of state.embers) {
    if (p.y < bandTop - 30 || p.y > bandBottom + 30) continue;
    const prog = p.age / p.life;
    const alpha = Math.max(0, Math.pow(1 - prog, 1.45));
    const pal = p.isRh ? RH_FIREFLY : LH_FIREFLY;
    const r = Math.max(0.45, p.size * (1 - prog * 0.55));
    ctx.fillStyle = rgba(pal.rgb, alpha * 0.9);
    ctx.beginPath();
    ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
    ctx.fill();
  }

  return { nextLit, activeY: rhY ?? lhY ?? focusY };
}
