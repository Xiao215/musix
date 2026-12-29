import { describe, expect, it, vi } from "vitest";
import {
  buildGroundedCoachMessages,
  filterChatModels,
  parseCoachJsonResponse,
  probeAvailableModels,
  requestByokCoaching,
} from "./aiClient.js";
import { DEFAULT_APP_SETTINGS } from "./settings.js";
import type { AnalysisReport } from "./types.js";

const SAMPLE_REPORT: AnalysisReport = {
  sessionId: "sess-1",
  editionId: "ed-1",
  workTitle: "Prelude in C Major",
  genreProfile: "classical",
  inputSource: "audio_mic",
  analyzedAt: "2026-12-29T00:00:00Z",
  durationSec: 42.5,
  alignedMeasureStart: 1,
  alignedMeasureEnd: 8,
  totalScoreMeasures: 8,
  scores: {
    overall: 84,
    pitch: 92,
    rhythm: 86,
    dynamics: 72,
    pedal: 78,
    articulation: 85,
    voicing: 82,
  },
  tempoStats: {
    targetBpm: 96,
    medianBpm: 94,
    stabilityPct: 91,
    handAsynchronyMs: 18,
  },
  dynamicsStats: {
    dynamicRangeSpread: 0.42,
    contrastCompliancePct: 70,
    crescendoTrendCompliancePct: 68,
    voicingSeparationDb: 3.1,
    deviceInvariantNormalized: true,
  },
  pedalStats: {
    detectedEvents: 8,
    blurEvents: 2,
    dryGapEvents: 0,
    syncopatedCleanEvents: 6,
    pedalIntervals: [],
  },
  measureBreakdown: [],
  issues: [
    {
      id: "iss-1",
      measure: 4,
      category: "pedal",
      severity: "warning",
      title: "Harmonic pedal blur",
      detail: "Sustain pedal stayed down across harmony shift into measure 4.",
    },
  ],
  weakestSection: {
    startMeasure: 3,
    endMeasure: 6,
    averageScore: 74,
    primaryCategory: "dynamics",
  },
  coach: {
    source: "deterministic",
    summary: "Fallback coach summary",
    strengths: ["Solid note accuracy"],
    priorityFixes: [],
    drills: [],
  },
};

describe("aiClient", () => {
  it("filters non-chat models cleanly", () => {
    const out = filterChatModels([
      "gemini-2.5-pro",
      "text-embedding-3-large",
      "whisper-1",
      "claude-sonnet-4-5",
      "gemini-2.5-pro",
    ]);
    expect(out).toEqual(["claude-sonnet-4-5", "gemini-2.5-pro"]);
  });

  it("builds strictly grounded coaching messages prohibiting audio-quality judgments", () => {
    const msgs = buildGroundedCoachMessages(SAMPLE_REPORT, DEFAULT_APP_SETTINGS);
    expect(msgs).toHaveLength(2);
    expect(msgs[0].content).toContain("NEVER critique microphone quality");
    expect(msgs[1].content).toContain("Prelude in C Major");
    expect(msgs[1].content).toContain("Harmonic pedal blur");
  });

  it("parses fenced JSON coaching replies and falls back safely on invalid output", () => {
    const parsed = parseCoachJsonResponse(
      '```json\n{"summary":"Clean notes; lift pedal earlier at m.4.","strengths":["Pitch"],"priorityFixes":[{"measureRange":"m.3-4","category":"pedal","issue":"Blur","howToPractice":"Slow syncopated lift"}],"drills":[{"title":"Pedal Reset","measureRange":"m.3-4","targetBpm":72,"focus":"pedal","steps":["Lift on beat 1"]}]}\n```',
      SAMPLE_REPORT.coach,
      "gemini-2.5-pro"
    );
    expect(parsed.source).toBe("byok_llm");
    expect(parsed.model).toBe("gemini-2.5-pro");
    expect(parsed.priorityFixes).toHaveLength(1);
    expect(parsed.drills[0].targetBpm).toBe(72);

    const invalid = parseCoachJsonResponse("not json at all", SAMPLE_REPORT.coach, "x");
    expect(invalid).toEqual(SAMPLE_REPORT.coach);
  });

  it("probes models passively via proxy without throwing", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ data: [{ id: "gemini-2.5-pro" }, { id: "gemini-2.5-flash" }] }),
    }) as unknown as typeof fetch;

    const res = await probeAvailableModels(DEFAULT_APP_SETTINGS, "/api/ai/proxy", mockFetch);
    expect(res.reachable).toBe(true);
    expect(res.models).toEqual(["gemini-2.5-flash", "gemini-2.5-pro"]);
  });

  it("routes Anthropic coaching payload to /messages when preset is anthropic", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        content: [
          {
            type: "text",
            text: JSON.stringify({
              summary: "Focus on m.4 pedal lift.",
              strengths: ["Even rhythm"],
              priorityFixes: [],
              drills: [],
            }),
          },
        ],
      }),
    });

    const anthropicSettings = {
      ...DEFAULT_APP_SETTINGS,
      ai: {
        ...DEFAULT_APP_SETTINGS.ai,
        providerPreset: "anthropic" as const,
        baseUrl: "https://api.anthropic.com/v1",
        apiKey: "sk-ant-test",
        coachModel: "claude-sonnet-4-5",
      },
    };
    const coach = await requestByokCoaching(
      SAMPLE_REPORT,
      anthropicSettings,
      "/api/ai/proxy",
      mockFetch as unknown as typeof fetch
    );
    expect(coach.source).toBe("byok_llm");
    expect(coach.summary).toContain("m.4");
    const callBody = JSON.parse((mockFetch.mock.calls[0][1] as RequestInit).body as string);
    expect(callBody.url).toBe("https://api.anthropic.com/v1/messages");
    expect(callBody.protocol).toBe("anthropic");
  });

  it("extracts Vision expressive markings via BYOK Vision LLM and handles HTTP errors", async () => {
    const { requestByokVisionMarkings } = await import("./aiClient.js");
    const mockFetch = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          choices: [
            {
              message: {
                content:
                  '```json\n{"markings":[{"measure":1,"beat":1,"label":"dolce","detail":"Expressive opening","confidence":0.92}]}\n```',
              },
            },
          ],
        }),
      })
      .mockResolvedValueOnce({ ok: false, status: 401 });

    const okRes = await requestByokVisionMarkings(
      "AAAA",
      DEFAULT_APP_SETTINGS,
      "/api/ai/proxy",
      mockFetch as unknown as typeof fetch
    );
    expect(okRes.error).toBeUndefined();
    expect(okRes.items).toHaveLength(1);
    expect(okRes.items[0].label).toBe("dolce");

    const errRes = await requestByokVisionMarkings(
      "AAAA",
      DEFAULT_APP_SETTINGS,
      "/api/ai/proxy",
      mockFetch as unknown as typeof fetch
    );
    expect(errRes.items).toHaveLength(0);
    expect(errRes.error).toContain("401");
  });
});
