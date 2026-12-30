import { describe, expect, it } from "vitest";
import {
  buildTimedNoteheads,
  computeActiveNoteGlows,
  sampleFireflyRibbon,
  type IndexedNotehead,
  type TimedNotehead,
} from "./utils/scoreFx";

describe("scoreFx pickup-measure & sequential alignment", () => {
  it("keeps OSMD pickup-renumbered scores (MeasureNumber 0,1,2...) 1-to-1 synced with 1-based measureTimings", () => {
    // Reproduces Chopin Nocturne Op. 9 No. 1:
    // OSMD numbers pickup bar (measureIndex=0) as MeasureNumber=0 and printed bar 13 (measureIndex=12) as MeasureNumber=12,
    // while backend measureTimings numbers them 1..13.
    const indexed: IndexedNotehead[] = [
      { id: 1, measureIndex: 0, measure: 0, relStart: 0, relEnd: 0.5, cx: 100, cy: 50, staffIdx: 0, isGrace: false },
      { id: 2, measureIndex: 11, measure: 11, relStart: 0.5, relEnd: 0.7, cx: 200, cy: 250, staffIdx: 0, isGrace: false },
      { id: 3, measureIndex: 12, measure: 12, relStart: 0.7, relEnd: 0.9, cx: 350, cy: 250, staffIdx: 0, isGrace: false },
    ];

    const measureTimings = Array.from({ length: 14 }, (_, i) => ({
      measure: i + 1,
      startSec: i === 0 ? 0.14 : 1.72 + (i - 1) * 3.1,
      endSec: i === 0 ? 1.72 : 1.72 + i * 3.1,
      expectedDynamic: "p",
      pedalActive: true,
      harmonyLabel: "Bbm",
      bpm: 116,
    }));

    const { timedNotes } = buildTimedNoteheads(indexed, measureTimings);
    expect(timedNotes).toHaveLength(3);

    // Pickup bar (measureIndex=0) MUST get measureTimings[0] (0.14s), not be dropped!
    expect(timedNotes[0].id).toBe(1);
    expect(timedNotes[0].startSec).toBeCloseTo(0.14, 2);

    // Printed bar 12 (measureIndex=11) MUST align with measureTimings[11] (m.12), NOT m.11!
    expect(timedNotes[1].id).toBe(2);
    expect(timedNotes[1].startSec).toBeGreaterThan(measureTimings[11].startSec);
    expect(timedNotes[1].startSec).toBeLessThan(measureTimings[11].endSec);

    // Printed bar 13 (measureIndex=12) MUST align with measureTimings[12] (m.13), NOT m.12!
    expect(timedNotes[2].id).toBe(3);
    expect(timedNotes[2].startSec).toBeGreaterThan(measureTimings[12].startSec);
    expect(timedNotes[2].startSec).toBeLessThan(measureTimings[12].endSec);
  });

  it("falls back to measure-number lookup for sparse partial-take timelines starting after bar 1", () => {
    const indexed: IndexedNotehead[] = [
      { id: 10, measureIndex: 4, measure: 5, relStart: 0.25, relEnd: 0.5, cx: 180, cy: 120, staffIdx: 0, isGrace: false },
    ];
    const partialTimings = [
      { measure: 5, startSec: 12.0, endSec: 16.0, expectedDynamic: "mf", pedalActive: false, harmonyLabel: "F", bpm: 96 },
    ];

    const { timedNotes } = buildTimedNoteheads(indexed, partialTimings);
    expect(timedNotes).toHaveLength(1);
    expect(timedNotes[0].startSec).toBeCloseTo(13.0, 2);
  });

  it("never creates a diagonal slash across systems when the firefly jumps to the next line", () => {
    const endOfLine1 = { timeSec: 4.0, x: 920, y: 200, systemId: 0 };
    const startOfLine2 = { timeSec: 4.5, x: 85, y: 410, systemId: 1 };

    for (let step = 0; step <= 40; step++) {
      const u = step / 40;
      const { points } = sampleFireflyRibbon(endOfLine1, startOfLine2, u, 0.5);
      for (let i = 1; i < points.length; i++) {
        const jump = Math.hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y);
        expect(jump).toBeLessThan(25);
      }
      // During the middle crossing gap, no ribbon should be drawn
      if (u > 0.35 && u < 0.65) {
        expect(points).toHaveLength(0);
      }
    }
  });

  it("illuminates ONLY the clicked note/chord on seek jump without lighting previous finished notes", () => {
    const notes: TimedNotehead[] = [
      // Previous bar's beat-2 quarter + final 16th ending right at barline t=4.0
      { id: 1, measureIndex: 0, measure: 1, relStart: 0.5, relEnd: 1.0, cx: 200, cy: 100, staffIdx: 0, isGrace: false, startSec: 3.0, endSec: 4.0 },
      { id: 2, measureIndex: 0, measure: 1, relStart: 0.875, relEnd: 1.0, cx: 280, cy: 120, staffIdx: 0, isGrace: false, startSec: 3.75, endSec: 4.0 },
      { id: 3, measureIndex: 0, measure: 1, relStart: 0.5, relEnd: 1.0, cx: 200, cy: 220, staffIdx: 1, isGrace: false, startSec: 3.0, endSec: 4.0 },
      // Clicked downbeat of bar 2 at t=4.0
      { id: 4, measureIndex: 1, measure: 2, relStart: 0, relEnd: 0.5, cx: 340, cy: 95, staffIdx: 0, isGrace: false, startSec: 4.0, endSec: 5.0 },
      { id: 5, measureIndex: 1, measure: 2, relStart: 0, relEnd: 0.5, cx: 340, cy: 240, staffIdx: 1, isGrace: false, startSec: 4.0, endSec: 5.0 },
    ];

    // Jump directly to t=4.0 (seekAnchorSec=4.0): previous notes ending at 4.0 must NOT glow or light up!
    const onJump = computeActiveNoteGlows(notes, 4.0, true, 4.0);
    expect(Array.from(onJump.litIds).sort()).toEqual([4, 5]);
    expect(onJump.glowingNotes.map((g) => g.note.id).sort()).toEqual([4, 5]);

    // Continuous playback crossing t=4.05 (seekAnchorSec=0): litIds stay strictly on [4, 5], while
    // previous notes keep only a soft fading bloom (not solid ink)
    const duringPlay = computeActiveNoteGlows(notes, 4.05, true, 0.0);
    expect(Array.from(duringPlay.litIds).sort()).toEqual([4, 5]);
    expect(duringPlay.glowingNotes.some((g) => g.note.id === 2)).toBe(true);
  });
});
