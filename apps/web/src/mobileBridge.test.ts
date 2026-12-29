import { describe, expect, it, vi } from "vitest";
import { MusixMobileClient, normalizeServerUrl } from "../../mobile/src/api/mobileClient";
import {
  buildMobileOsmdHtml,
  escapeJsonForInlineScript,
  PIANO_AGC_OFF_RECORDING_OPTIONS,
  recordingFileMetaForPlatform,
} from "../../mobile/src/recordingConfig";

describe("Musix Mobile Core Integration", () => {
  it("normalizes mobile studio server URLs cleanly", () => {
    expect(normalizeServerUrl("")).toBe("http://127.0.0.1:8000");
    expect(normalizeServerUrl("192.168.1.50:8000/")).toBe("http://192.168.1.50:8000");
    expect(normalizeServerUrl("https://musix.example.com///")).toBe("https://musix.example.com");
  });

  it("configures platform-accurate recording containers (iOS LPCM WAV, Android AAC M4A)", () => {
    expect(PIANO_AGC_OFF_RECORDING_OPTIONS.ios.extension).toBe(".wav");
    expect(PIANO_AGC_OFF_RECORDING_OPTIONS.ios.outputFormat).toBe("lpcm");
    expect(PIANO_AGC_OFF_RECORDING_OPTIONS.android.extension).toBe(".m4a");
    expect(PIANO_AGC_OFF_RECORDING_OPTIONS.android.outputFormat).toBe(2);
    expect(recordingFileMetaForPlatform("ios")).toEqual({
      filename: "mobile-take.wav",
      mimeType: "audio/wav",
    });
    expect(recordingFileMetaForPlatform("android")).toEqual({
      filename: "mobile-take.m4a",
      mimeType: "audio/mp4",
    });
  });

  it("escapes </script> payloads safely in OSMD WebView HTML against XSS breakout", () => {
    const malicious = '<score-partwise><work-title></script><script>alert("xss")</script></work-title></score-partwise>';
    const escaped = escapeJsonForInlineScript(malicious);
    expect(escaped).not.toContain("</script>");
    const html = buildMobileOsmdHtml(malicious, 0.8);
    expect(html).not.toContain('<script>alert("xss")</script>');
    expect(html).toContain("\\u003c/script\\u003e");
    expect(html).toContain("osmd.zoom = 0.8");
  });

  it("fetches works and settings via MusixMobileClient and parses FastAPI detail errors", async () => {
    const mockFetch = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ works: [{ id: "w1", title: "Etude" }] }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ settings: { ai: { coachModel: "gemini-2.5-pro" } } }) })
      .mockResolvedValueOnce({ ok: false, status: 422, json: async () => ({ detail: "Invalid scan" }) });

    const client = new MusixMobileClient("192.168.1.25:8000", mockFetch as unknown as typeof fetch);
    const works = await client.listWorks();
    expect(works).toHaveLength(1);
    const settings = await client.getSettings();
    expect(settings.ai.coachModel).toBe("gemini-2.5-pro");
    expect(settings.coach.ignoreRecordingQuality).toBe(true);
    await expect(client.listWorks()).rejects.toThrow("Invalid scan");
  });
});
