import { describe, expect, it } from "vitest";
import { computePedaledNotes } from "./utils/concertPianoPlayer";

describe("ConcertPianoPlayer sustain pedal scheduling", () => {
  it("extends note durations to pedal release and sorts chronologically", () => {
    const notes = [
      { midi: 65, onsetSec: 0.5, offsetSec: 0.9, velocity: 78, hand: "right" as const, measure: 1 },
      { midi: 46, onsetSec: 0.0, offsetSec: 0.4, velocity: 64, hand: "left" as const, measure: 1 },
      { midi: 70, onsetSec: 2.2, offsetSec: 2.6, velocity: 82, hand: "right" as const, measure: 2 },
    ];
    const pedals = [{ onsetSec: 0.0, offsetSec: 1.8 }];

    const scheduled = computePedaledNotes(notes, pedals);

    expect(scheduled).toHaveLength(3);
    // Sorted chronologically
    expect(scheduled.map((n) => n.midi)).toEqual([46, 65, 70]);
    // Bass & inner notes struck during pedal [0.0, 1.8] ring until pedal release at 1.8s
    expect(scheduled[0].effectiveEndSec).toBeCloseTo(1.8, 3);
    expect(scheduled[1].effectiveEndSec).toBeCloseTo(1.8, 3);
    // Note after pedal release keeps its natural offset
    expect(scheduled[2].effectiveEndSec).toBeCloseTo(2.6, 3);
  });
});
