import type { GenreProfile } from "./types.js";

export type AiProviderPresetId =
  | "gemini"
  | "anthropic"
  | "openai"
  | "openrouter"
  | "ollama"
  | "local_bridge"
  | "custom";

export type VisionDetailMode = "low" | "high";
export type GradingStrictness = "encouraging" | "balanced" | "conservatory";
export type CoachingTone = "supportive" | "direct" | "technical";
export type SettingsTabId = "general" | "ai" | "practice" | "shortcuts";

export interface AiProviderPresetMeta {
  id: AiProviderPresetId;
  label: string;
  shortLabel: string;
  badge: string;
  description: string;
  protocol: "openai_compat" | "anthropic";
  defaultBaseUrl: string;
  defaultCoachModel: string;
  defaultVisionModel: string;
  defaultAudioModel: string;
  needsApiKey: boolean;
  apiKeyPlaceholder: string;
}

export const AI_PROVIDER_CATALOG: AiProviderPresetMeta[] = [
  {
    id: "gemini",
    label: "Google Gemini",
    shortLabel: "Gemini",
    badge: "Multimodal Audio & Vision",
    description:
      "Google AI Studio via OpenAI-compatible endpoint. Great for coaching, sheet vision markings, and optional audio phrasing feedback.",
    protocol: "openai_compat",
    defaultBaseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
    defaultCoachModel: "gemini-2.5-pro",
    defaultVisionModel: "gemini-2.5-flash",
    defaultAudioModel: "gemini-2.5-flash",
    needsApiKey: true,
    apiKeyPlaceholder: "AIza...",
  },
  {
    id: "anthropic",
    label: "Anthropic Claude",
    shortLabel: "Claude",
    badge: "Deep Coaching & Score QA",
    description:
      "Anthropic Messages API for thoughtful bar-by-bar practice plans, score theory audits, and vision annotation verification.",
    protocol: "anthropic",
    defaultBaseUrl: "https://api.anthropic.com/v1",
    defaultCoachModel: "claude-sonnet-4-5",
    defaultVisionModel: "claude-sonnet-4-5",
    defaultAudioModel: "",
    needsApiKey: true,
    apiKeyPlaceholder: "sk-ant-...",
  },
  {
    id: "openai",
    label: "OpenAI",
    shortLabel: "OpenAI",
    badge: "GPT-4.1 / o-Series",
    description: "Standard OpenAI /v1 endpoint for coaching and vision QA.",
    protocol: "openai_compat",
    defaultBaseUrl: "https://api.openai.com/v1",
    defaultCoachModel: "gpt-4.1",
    defaultVisionModel: "gpt-4.1-mini",
    defaultAudioModel: "",
    needsApiKey: true,
    apiKeyPlaceholder: "sk-...",
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    shortLabel: "OpenRouter",
    badge: "Multi-Model Gateway",
    description: "Access Gemini, Claude, and open models through a single API key.",
    protocol: "openai_compat",
    defaultBaseUrl: "https://openrouter.ai/api/v1",
    defaultCoachModel: "anthropic/claude-sonnet-4.5",
    defaultVisionModel: "google/gemini-2.5-flash",
    defaultAudioModel: "",
    needsApiKey: true,
    apiKeyPlaceholder: "sk-or-...",
  },
  {
    id: "ollama",
    label: "Ollama (Local)",
    shortLabel: "Ollama",
    badge: "Local & Private",
    description: "Zero-cost local OpenAI-compatible inference running on your own machine.",
    protocol: "openai_compat",
    defaultBaseUrl: "http://127.0.0.1:11434/v1",
    defaultCoachModel: "qwen2.5:14b",
    defaultVisionModel: "qwen2.5vl:7b",
    defaultAudioModel: "",
    needsApiKey: false,
    apiKeyPlaceholder: "(optional for local server)",
  },
  {
    id: "local_bridge",
    label: "CLI Bridge (Local / Tailscale)",
    shortLabel: "CLI Bridge",
    badge: "cli-bridge /v1",
    description:
      "Connect to your local (127.0.0.1:8787/v1) or Tailscale (*.ts.net) OpenAI-compatible cli-bridge server with full tool-calling support.",
    protocol: "openai_compat",
    defaultBaseUrl: "http://127.0.0.1:8787/v1",
    defaultCoachModel: "sonnet",
    defaultVisionModel: "haiku",
    defaultAudioModel: "",
    needsApiKey: false,
    apiKeyPlaceholder: "sk-bridge-... (optional for localhost)",
  },
  {
    id: "custom",
    label: "Custom OpenAI-Compatible",
    shortLabel: "Custom",
    badge: "Any /v1 Endpoint",
    description: "Bring any OpenAI-compatible gateway or self-hosted inference server.",
    protocol: "openai_compat",
    defaultBaseUrl: "",
    defaultCoachModel: "",
    defaultVisionModel: "",
    defaultAudioModel: "",
    needsApiKey: false,
    apiKeyPlaceholder: "Bearer token (if required)",
  },
];

export interface AppSettings {
  version: 1;
  ai: {
    providerPreset: AiProviderPresetId;
    baseUrl: string;
    apiKey: string;
    coachModel: string;
    visionModel: string;
    audioModel: string;
    visionDetail: VisionDetailMode;
    autoCoachAfterAnalysis: boolean;
  };
  coach: {
    defaultGenreProfile: GenreProfile;
    strictness: GradingStrictness;
    tone: CoachingTone;
    ignoreRecordingQuality: boolean;
    globalPracticeNotes: string;
  };
  audio: {
    disableAgc: boolean;
    disableNoiseSuppression: boolean;
    disableEchoCancellation: boolean;
    preferredMidiInput: string;
    latencyOffsetMs: number;
    metronomeVolume: number;
  };
  sheet: {
    autoRunStaticQa: boolean;
    showAiPedalOverlay: boolean;
    showDynamicsOverlay: boolean;
    showPracticeHeatmap: boolean;
    defaultZoom: number;
  };
  storage: {
    provider: "local" | "backblaze_b2";
    b2EndpointUrl: string;
    b2Region: string;
    b2BucketName: string;
    b2KeyId: string;
    b2ApplicationKey: string;
    b2PublicCdnUrl: string;
    autoPruneUnstarredDays: number;
  };
}

export const DEFAULT_APP_SETTINGS: AppSettings = {
  version: 1,
  ai: {
    providerPreset: "gemini",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
    apiKey: "",
    coachModel: "gemini-2.5-pro",
    visionModel: "gemini-2.5-flash",
    audioModel: "gemini-2.5-flash",
    visionDetail: "high",
    autoCoachAfterAnalysis: true,
  },
  coach: {
    defaultGenreProfile: "classical",
    strictness: "balanced",
    tone: "supportive",
    ignoreRecordingQuality: true,
    globalPracticeNotes: "",
  },
  audio: {
    disableAgc: true,
    disableNoiseSuppression: true,
    disableEchoCancellation: true,
    preferredMidiInput: "",
    latencyOffsetMs: 0,
    metronomeVolume: 0.6,
  },
  sheet: {
    autoRunStaticQa: true,
    showAiPedalOverlay: true,
    showDynamicsOverlay: true,
    showPracticeHeatmap: true,
    defaultZoom: 0.78,
  },
  storage: {
    provider: "local",
    b2EndpointUrl: "https://s3.us-west-004.backblazeb2.com",
    b2Region: "us-west-004",
    b2BucketName: "",
    b2KeyId: "",
    b2ApplicationKey: "",
    b2PublicCdnUrl: "",
    autoPruneUnstarredDays: 90,
  },
};

export function getProviderPreset(id: AiProviderPresetId): AiProviderPresetMeta {
  return AI_PROVIDER_CATALOG.find((p) => p.id === id) ?? AI_PROVIDER_CATALOG[0];
}

export function maskSecret(value: string): string {
  const trimmed = String(value || "").trim();
  if (!trimmed) return "";
  if (trimmed.length <= 8) return "••••••••";
  return `${trimmed.slice(0, 4)}••••${trimmed.slice(-4)}`;
}

export function isMaskedSecret(value: string): boolean {
  return value.includes("••••");
}

function clampNumber(val: unknown, fallback: number, min: number, max: number): number {
  const n = Number(val);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, n));
}

export function sanitizeAppSettings(raw: unknown): AppSettings {
  const src = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const aiRaw = (src.ai && typeof src.ai === "object" ? src.ai : {}) as Record<string, unknown>;
  const coachRaw = (src.coach && typeof src.coach === "object"
    ? src.coach
    : {}) as Record<string, unknown>;
  const audioRaw = (src.audio && typeof src.audio === "object"
    ? src.audio
    : {}) as Record<string, unknown>;
  const sheetRaw = (src.sheet && typeof src.sheet === "object"
    ? src.sheet
    : {}) as Record<string, unknown>;
  const storageRaw = (src.storage && typeof src.storage === "object"
    ? src.storage
    : {}) as Record<string, unknown>;

  const validPresets = new Set<AiProviderPresetId>(AI_PROVIDER_CATALOG.map((p) => p.id));
  const preset = validPresets.has(aiRaw.providerPreset as AiProviderPresetId)
    ? (aiRaw.providerPreset as AiProviderPresetId)
    : DEFAULT_APP_SETTINGS.ai.providerPreset;

  const validGenres = new Set<GenreProfile>(["classical", "pop_acg", "jazz", "contemporary"]);
  const genre = validGenres.has(coachRaw.defaultGenreProfile as GenreProfile)
    ? (coachRaw.defaultGenreProfile as GenreProfile)
    : DEFAULT_APP_SETTINGS.coach.defaultGenreProfile;

  const validStrictness = new Set<GradingStrictness>(["encouraging", "balanced", "conservatory"]);
  const strictness = validStrictness.has(coachRaw.strictness as GradingStrictness)
    ? (coachRaw.strictness as GradingStrictness)
    : DEFAULT_APP_SETTINGS.coach.strictness;

  const validTones = new Set<CoachingTone>(["supportive", "direct", "technical"]);
  const tone = validTones.has(coachRaw.tone as CoachingTone)
    ? (coachRaw.tone as CoachingTone)
    : DEFAULT_APP_SETTINGS.coach.tone;

  return {
    version: 1,
    ai: {
      providerPreset: preset,
      baseUrl: String(aiRaw.baseUrl ?? DEFAULT_APP_SETTINGS.ai.baseUrl).trim().replace(/\/+$/, ""),
      apiKey: String(aiRaw.apiKey ?? "").trim(),
      coachModel: String(aiRaw.coachModel ?? DEFAULT_APP_SETTINGS.ai.coachModel).trim(),
      visionModel: String(aiRaw.visionModel ?? DEFAULT_APP_SETTINGS.ai.visionModel).trim(),
      audioModel: String(aiRaw.audioModel ?? DEFAULT_APP_SETTINGS.ai.audioModel).trim(),
      visionDetail: aiRaw.visionDetail === "low" ? "low" : "high",
      autoCoachAfterAnalysis:
        typeof aiRaw.autoCoachAfterAnalysis === "boolean"
          ? aiRaw.autoCoachAfterAnalysis
          : DEFAULT_APP_SETTINGS.ai.autoCoachAfterAnalysis,
    },
    coach: {
      defaultGenreProfile: genre,
      strictness,
      tone,
      ignoreRecordingQuality: true,
      globalPracticeNotes: String(coachRaw.globalPracticeNotes ?? "").slice(0, 1000),
    },
    audio: {
      disableAgc:
        typeof audioRaw.disableAgc === "boolean"
          ? audioRaw.disableAgc
          : DEFAULT_APP_SETTINGS.audio.disableAgc,
      disableNoiseSuppression:
        typeof audioRaw.disableNoiseSuppression === "boolean"
          ? audioRaw.disableNoiseSuppression
          : DEFAULT_APP_SETTINGS.audio.disableNoiseSuppression,
      disableEchoCancellation:
        typeof audioRaw.disableEchoCancellation === "boolean"
          ? audioRaw.disableEchoCancellation
          : DEFAULT_APP_SETTINGS.audio.disableEchoCancellation,
      preferredMidiInput: String(audioRaw.preferredMidiInput ?? "").trim(),
      latencyOffsetMs: clampNumber(audioRaw.latencyOffsetMs, 0, -250, 250),
      metronomeVolume: clampNumber(audioRaw.metronomeVolume, 0.6, 0, 1),
    },
    sheet: {
      autoRunStaticQa:
        typeof sheetRaw.autoRunStaticQa === "boolean"
          ? sheetRaw.autoRunStaticQa
          : DEFAULT_APP_SETTINGS.sheet.autoRunStaticQa,
      showAiPedalOverlay:
        typeof sheetRaw.showAiPedalOverlay === "boolean"
          ? sheetRaw.showAiPedalOverlay
          : DEFAULT_APP_SETTINGS.sheet.showAiPedalOverlay,
      showDynamicsOverlay:
        typeof sheetRaw.showDynamicsOverlay === "boolean"
          ? sheetRaw.showDynamicsOverlay
          : DEFAULT_APP_SETTINGS.sheet.showDynamicsOverlay,
      showPracticeHeatmap:
        typeof sheetRaw.showPracticeHeatmap === "boolean"
          ? sheetRaw.showPracticeHeatmap
          : DEFAULT_APP_SETTINGS.sheet.showPracticeHeatmap,
      defaultZoom: clampNumber(sheetRaw.defaultZoom, 0.78, 0.5, 2.0),
    },
    storage: {
      provider: storageRaw.provider === "backblaze_b2" ? "backblaze_b2" : "local",
      b2EndpointUrl: String(
        storageRaw.b2EndpointUrl ?? DEFAULT_APP_SETTINGS.storage.b2EndpointUrl
      ).trim(),
      b2Region: String(storageRaw.b2Region ?? DEFAULT_APP_SETTINGS.storage.b2Region).trim(),
      b2BucketName: String(storageRaw.b2BucketName ?? "").trim(),
      b2KeyId: String(storageRaw.b2KeyId ?? "").trim(),
      b2ApplicationKey: String(storageRaw.b2ApplicationKey ?? "").trim(),
      b2PublicCdnUrl: String(storageRaw.b2PublicCdnUrl ?? "")
        .trim()
        .replace(/\/+$/, ""),
      autoPruneUnstarredDays: clampNumber(storageRaw.autoPruneUnstarredDays, 90, 0, 3650),
    },
  };
}
