import { describe, expect, it, vi } from "vitest";
import {
  DEFAULT_APP_SETTINGS,
  extractMeasureCitations,
  requestByokAssistantReply,
} from "@musix/music-core";

describe("Phase 6 AI Side Panel helpers", () => {
  it("extracts sorted unique measure citations without false positives on chords or BPM", () => {
    const cited = extractMeasureCitations(
      "Watch Dm7 -> Gm7 -> Am9 at [m.4] (BPM 96), prepare the thumb leap at m.2, and taper m.8 (see [m.4] again)."
    );
    expect(cited).toEqual([2, 4, 8]);
  });

  it("routes BYOK assistant chat through /api/ai/proxy for OpenAI-compatible protocol", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        choices: [{ message: { content: "Watch the Dm7 to Bb transition at [m.2] and voice A4 cleanly." } }],
      }),
    });

    const settings = {
      ...DEFAULT_APP_SETTINGS,
      ai: {
        ...DEFAULT_APP_SETTINGS.ai,
        providerPreset: "gemini" as const,
        baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
        apiKey: "test-key-redacted",
        coachModel: "gemini-2.5-flash",
      },
    };

    const res = await requestByokAssistantReply(
      "System prompt",
      "User prompt with context",
      [{ role: "user", content: "Prior Q" }, { role: "assistant", content: "Prior A" }],
      settings,
      "/api/ai/proxy",
      mockFetch as unknown as typeof fetch
    );

    expect(res).not.toBeNull();
    expect(res?.error).toBeUndefined();
    expect(res?.model).toBe("gemini-2.5-flash");
    expect(res?.citedMeasures).toEqual([2]);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    const body = JSON.parse(mockFetch.mock.calls[0][1].body as string);
    expect(body.url).toBe("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions");
    expect(body.payload.messages[0].role).toBe("system");
  });

  it("normalizes Anthropic Messages history alternation and handles HTTP error fallback", async () => {
    const mockFetchOk = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        content: [{ type: "text", text: "Keep [m.1] through [m.4] crisp and dry (Gmaj7 at m.2)." }],
      }),
    });

    const settings = {
      ...DEFAULT_APP_SETTINGS,
      ai: {
        ...DEFAULT_APP_SETTINGS.ai,
        providerPreset: "anthropic" as const,
        baseUrl: "https://api.anthropic.com/v1",
        apiKey: "test-key-redacted",
        coachModel: "claude-sonnet-4-20250514",
      },
    };

    // Malformed history starting with assistant and ending with an unanswered user turn
    const res = await requestByokAssistantReply(
      "System prompt",
      "Fresh Question",
      [
        { role: "assistant", content: "Leading orphan" },
        { role: "user", content: "First Q" },
        { role: "assistant", content: "First A" },
        { role: "user", content: "Failed previous Q" },
      ],
      settings,
      "/api/ai/proxy",
      mockFetchOk as unknown as typeof fetch
    );
    expect(res?.citedMeasures).toEqual([1, 2, 4]);
    const body = JSON.parse(mockFetchOk.mock.calls[0][1].body as string);
    expect(body.url).toBe("https://api.anthropic.com/v1/messages");
    expect(body.protocol).toBe("anthropic");
    // Roles must strictly alternate starting and ending with user
    expect(body.payload.messages.map((m: { role: string }) => m.role)).toEqual([
      "user",
      "assistant",
      "user",
    ]);

    // HTTP 429 error surfaces cleanly for UI fallback
    const mockFetchErr = vi.fn().mockResolvedValue({
      ok: false,
      status: 429,
      json: async () => ({ error: { message: "Rate limit exceeded" } }),
    });
    const errRes = await requestByokAssistantReply(
      "System prompt",
      "Fresh Question",
      [],
      settings,
      "/api/ai/proxy",
      mockFetchErr as unknown as typeof fetch
    );
    expect(errRes?.error).toBe("Rate limit exceeded");
    expect(errRes?.answer).toBe("");
  });
});
