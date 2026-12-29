import { describe, expect, it } from "vitest";
import {
  AI_PROVIDER_CATALOG,
  DEFAULT_APP_SETTINGS,
  getProviderPreset,
  isMaskedSecret,
  maskSecret,
  sanitizeAppSettings,
} from "./settings.js";

describe("settings", () => {
  it("exposes all expected BYOK provider presets including Gemini, Claude, Ollama, and CLI Bridge", () => {
    const ids = AI_PROVIDER_CATALOG.map((p) => p.id);
    expect(ids).toContain("gemini");
    expect(ids).toContain("anthropic");
    expect(ids).toContain("openai");
    expect(ids).toContain("openrouter");
    expect(ids).toContain("ollama");
    expect(ids).toContain("local_bridge");
    expect(getProviderPreset("anthropic").protocol).toBe("anthropic");
    expect(getProviderPreset("gemini").protocol).toBe("openai_compat");
  });

  it("sanitizes malformed or out-of-range settings safely", () => {
    const sanitized = sanitizeAppSettings({
      ai: {
        providerPreset: "invalid_preset",
        baseUrl: "  https://api.example.com/v1///  ",
        visionDetail: "low",
      },
      coach: {
        defaultGenreProfile: "pop_acg",
        strictness: "conservatory",
        ignoreRecordingQuality: false, // must always remain true
      },
      audio: {
        latencyOffsetMs: 9999,
        metronomeVolume: -2,
      },
      sheet: {
        defaultZoom: 12,
      },
      storage: {
        provider: "backblaze_b2",
        b2PublicCdnUrl: "https://cdn.musix.app/",
        autoPruneUnstarredDays: -5,
      },
    });

    expect(sanitized.ai.providerPreset).toBe(DEFAULT_APP_SETTINGS.ai.providerPreset);
    expect(sanitized.ai.baseUrl).toBe("https://api.example.com/v1");
    expect(sanitized.ai.visionDetail).toBe("low");
    expect(sanitized.coach.defaultGenreProfile).toBe("pop_acg");
    expect(sanitized.coach.strictness).toBe("conservatory");
    expect(sanitized.coach.ignoreRecordingQuality).toBe(true);
    expect(sanitized.audio.latencyOffsetMs).toBe(250);
    expect(sanitized.audio.metronomeVolume).toBe(0);
    expect(sanitized.sheet.defaultZoom).toBe(2);
    expect(sanitized.storage.provider).toBe("backblaze_b2");
    expect(sanitized.storage.b2PublicCdnUrl).toBe("https://cdn.musix.app");
    expect(sanitized.storage.autoPruneUnstarredDays).toBe(0);
  });

  it("masks secrets cleanly", () => {
    expect(maskSecret("")).toBe("");
    expect(maskSecret("short")).toBe("••••••••");
    const masked = maskSecret("AIzaSyD1234567890XYZ");
    expect(masked).toBe("AIza••••0XYZ");
    expect(isMaskedSecret(masked)).toBe(true);
    expect(isMaskedSecret("AIzaSyD1234567890XYZ")).toBe(false);
  });
});
