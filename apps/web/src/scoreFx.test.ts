import { describe, expect, it } from "vitest";
import { buildTimedNoteheads, sampleFireflyRibbon, type IndexedNotehead } from "./utils/scoreFx";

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
});
