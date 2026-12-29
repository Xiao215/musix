import { describe, expect, it } from "vitest";
import {
  categoryLabel,
  findWeakestMeasureWindow,
  GENRE_PROFILES,
  midiToNoteName,
  scoreTierLabel,
  scoreTone,
} from "./scoring.js";

describe("scoring helpers", () => {
  it("converts MIDI numbers to pitch names accurately", () => {
    expect(midiToNoteName(60)).toBe("C4");
    expect(midiToNoteName(69)).toBe("A4");
    expect(midiToNoteName(21)).toBe("A0");
    expect(midiToNoteName(108)).toBe("C8");
  });

  it("maps score tiers and tones consistently", () => {
    expect(scoreTierLabel(94)).toBe("Concert Ready");
    expect(scoreTierLabel(82)).toBe("Expressive");
    expect(scoreTierLabel(68)).toBe("Developing");
    expect(scoreTierLabel(48)).toBe("Needs Focus");
    expect(scoreTone(85)).toBe("good");
    expect(scoreTone(70)).toBe("warn");
    expect(scoreTone(55)).toBe("bad");
    expect(categoryLabel("pedal")).toBe("Sustain Pedal");
    expect(GENRE_PROFILES.length).toBeGreaterThanOrEqual(4);
  });

  it("finds the weakest contiguous measure window for section drills", () => {
    const measures = [92, 90, 58, 60, 62, 64, 88, 91].map((overallScore, idx) => ({
      measure: idx + 1,
      startSec: idx * 2,
      endSec: (idx + 1) * 2,
      pitchAccuracy: overallScore,
      rhythmAccuracy: overallScore,
      dynamicsScore: overallScore,
      pedalScore: overallScore,
      articulationScore: overallScore,
      overallScore,
      measuredBpm: 96,
      relativeVelocity: 0.5,
      pedalCoverage: 0.5,
      pedalBlurDetected: false,
      issueCount: 0,
    }));
    const weakest = findWeakestMeasureWindow(measures, 4);
    expect(weakest.startMeasure).toBe(3);
    expect(weakest.endMeasure).toBe(6);
    expect(weakest.averageScore).toBe(61);
  });
});
