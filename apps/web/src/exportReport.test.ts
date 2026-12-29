import { describe, expect, it } from "vitest";
import type { AnalysisReport } from "@musix/music-core";
import {
  formatReportAsMarkdown,
  isEditableTarget,
  sanitizeReportFilename,
} from "./utils/exportReport";

const SAMPLE_REPORT: AnalysisReport = {
  sessionId: "sess-demo-1",
  editionId: "ed-demo-1",
  workTitle: "Windmill Waltz in D Minor (Ghibli-Idiom Study)",
  genreProfile: "pop_acg",
  inputSource: "audio_mic",
  analyzedAt: "2026-12-29T07:00:00Z",
  durationSec: 18.4,
  alignedMeasureStart: 1,
  alignedMeasureEnd: 8,
  totalScoreMeasures: 8,
  scores: {
    overall: 88.4,
    pitch: 94.0,
    rhythm: 86.0,
    dynamics: 89.0,
    pedal: 85.0,
    articulation: 87.0,
    voicing: 91.0,
  },
  tempoStats: {
    targetBpm: 114,
    medianBpm: 112,
    stabilityPct: 91.5,
    handAsynchronyMs: 18,
  },
  dynamicsStats: {
    dynamicRangeSpread: 0.72,
    contrastCompliancePct: 88.0,
    crescendoTrendCompliancePct: 84.0,
    voicingSeparationDb: 5.6,
    deviceInvariantNormalized: true,
  },
  pedalStats: {
    detectedEvents: 7,
    blurEvents: 1,
    dryGapEvents: 0,
    syncopatedCleanEvents: 6,
    pedalIntervals: [],
  },
  measureBreakdown: [],
  issues: [
    {
      id: "iss-1",
      measure: 5,
      category: "pedal",
      severity: "warning",
      title: "Harmonic blur across barline",
      detail: "Clear damper pedal right after beat 1 bass note in m.5.",
    },
  ],
  weakestSection: {
    startMeasure: 4,
    endMeasure: 6,
    averageScore: 81.2,
    primaryCategory: "pedal",
  },
  coach: {
    source: "deterministic",
    summary: "Expressive waltz phrasing with clear melody voicing and minor pedal overlap in m.5.",
    strengths: ["Strong melody projection (+5.6 dB above accompaniment)."],
    priorityFixes: [
      {
        measureRange: "m.5",
        category: "pedal",
        issue: "Harmonic blur across barline",
        howToPractice: "Practice syncopated lift-and-catch at 80 BPM.",
      },
    ],
    drills: [
      {
        title: "Syncopated Pedal Change Drill",
        measureRange: "m.4-6",
        targetBpm: 84,
        focus: "pedal",
        steps: ["Play bass note cleanly, then lift and depress pedal immediately after attack."],
      },
    ],
  },
};

describe("exportReport & keyboard shortcut guards", () => {
  it("formats a complete Markdown practice report with all 6 axes and drills", () => {
    const md = formatReportAsMarkdown(SAMPLE_REPORT);
    expect(md).toContain("# Musix Practice Report — Windmill Waltz in D Minor");
    expect(md).toContain("Overall Musical Score: 88 / 100");
    expect(md).toContain("Device-Invariant Relative Normalization");
    expect(md).toContain("| Sustain Pedal | 85 |");
    expect(md).toContain("Syncopated Pedal Change Drill");
    expect(md).toContain("m.5");
  });

  it("sanitizes exported filenames cleanly", () => {
    expect(sanitizeReportFilename("Windmill Waltz (Ghibli-Idiom Study)!", "md")).toBe(
      "windmill-waltz-ghibli-idiom-study-report.md"
    );
    expect(sanitizeReportFilename("   ", "json")).toBe("musix-practice-report.json");
  });

  it("detects editable form inputs for keyboard shortcut suppression", () => {
    const input = document.createElement("input");
    const textarea = document.createElement("textarea");
    const button = document.createElement("button");
    expect(isEditableTarget(input)).toBe(true);
    expect(isEditableTarget(textarea)).toBe(true);
    expect(isEditableTarget(button)).toBe(false);
    expect(isEditableTarget(null)).toBe(false);
  });
});
