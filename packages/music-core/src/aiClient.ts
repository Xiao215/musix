import type { AnalysisReport, CoachFeedback, IssueCategory } from "./types.js";
import { getProviderPreset, type AppSettings } from "./settings.js";

export interface ModelProbeResult {
  reachable: boolean;
  models: string[];
  error?: string;
}

export function filterChatModels(ids: string[]): string[] {
  const excluded = /(embed|whisper|tts|dall-e|moderation|imagen|veo|realtime-audio-only)/i;
  return Array.from(new Set(ids.map((s) => s.trim()).filter(Boolean)))
    .filter((id) => !excluded.test(id))
    .sort((a, b) => a.localeCompare(b));
}

export async function probeAvailableModels(
  settings: AppSettings,
  proxyEndpoint = "/api/ai/proxy",
  fetchImpl: typeof fetch = fetch
): Promise<ModelProbeResult> {
  const baseUrl = settings.ai.baseUrl.replace(/\/+$/, "");
  if (!baseUrl) {
    return { reachable: false, models: [], error: "Base URL is empty" };
  }
  const preset = getProviderPreset(settings.ai.providerPreset);
  const url = `${baseUrl}/models`;
  try {
    const res = await fetchImpl(proxyEndpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        method: "GET",
        protocol: preset.protocol,
        apiKey: settings.ai.apiKey,
        probe: true,
      }),
    });
    if (!res.ok) {
      return { reachable: false, models: [], error: `HTTP ${res.status}` };
    }
    const json = (await res.json()) as {
      reachable?: boolean;
      data?: Array<{ id?: string }>;
      models?: Array<{ id?: string; name?: string }>;
      error?: string;
    };
    if (json.reachable === false) {
      return { reachable: false, models: [], error: json.error };
    }
    const rawIds: string[] = [];
    if (Array.isArray(json.data)) {
      for (const item of json.data) {
        if (item?.id) rawIds.push(item.id);
      }
    }
    if (Array.isArray(json.models)) {
      for (const item of json.models) {
        const id = item?.id || item?.name;
        if (id) rawIds.push(id.replace(/^models\//, ""));
      }
    }
    return { reachable: true, models: filterChatModels(rawIds) };
  } catch (err) {
    return {
      reachable: false,
      models: [],
      error: err instanceof Error ? err.message : String(err),
    };
  }
}

export function buildGroundedCoachMessages(
  report: AnalysisReport,
  settings: AppSettings
): Array<{ role: "system" | "user"; content: string }> {
  const systemPrompt = [
    "You are an expert piano teacher giving grounded, practical feedback from verified Music Information Retrieval (MIR) analysis.",
    "STRICT RULES:",
    "1. NEVER critique microphone quality, audio fidelity, room acoustics, or background noise.",
    "2. ONLY cite measure numbers, scores, and issue details that appear in the provided MIR JSON.",
    "3. Keep advice strictly aligned with the piece's genre profile and the user's coaching tone.",
    "4. Return valid JSON matching: { summary: string, strengths: string[], priorityFixes: [{ measureRange, category, issue, howToPractice }], drills: [{ title, measureRange, targetBpm, focus, steps: string[] }] }.",
  ].join("\n");

  const compactReport = {
    workTitle: report.workTitle,
    genreProfile: report.genreProfile,
    inputSource: report.inputSource,
    alignedMeasures: [report.alignedMeasureStart, report.alignedMeasureEnd],
    scores: report.scores,
    tempoStats: report.tempoStats,
    dynamicsStats: report.dynamicsStats,
    pedalStats: {
      detectedEvents: report.pedalStats.detectedEvents,
      blurEvents: report.pedalStats.blurEvents,
      dryGapEvents: report.pedalStats.dryGapEvents,
      syncopatedCleanEvents: report.pedalStats.syncopatedCleanEvents,
    },
    weakestSection: report.weakestSection,
    issues: report.issues.slice(0, 18),
    coachingTone: settings.coach.tone,
    strictness: settings.coach.strictness,
    userPracticeNotes: settings.coach.globalPracticeNotes || undefined,
  };

  return [
    { role: "system", content: systemPrompt },
    {
      role: "user",
      content: `Analyze this verified MIR practice report and produce concise, actionable piano coaching JSON:\n${JSON.stringify(compactReport)}`,
    },
  ];
}

const VALID_CATEGORIES = new Set<IssueCategory>([
  "pitch",
  "rhythm",
  "dynamics",
  "pedal",
  "articulation",
  "voicing",
]);

export function parseCoachJsonResponse(
  rawText: string,
  fallback: CoachFeedback,
  modelName: string
): CoachFeedback {
  const cleaned = rawText
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/i, "")
    .trim();
  const start = cleaned.indexOf("{");
  const end = cleaned.lastIndexOf("}");
  if (start === -1 || end === -1 || end <= start) {
    return fallback;
  }
  try {
    const parsed = JSON.parse(cleaned.slice(start, end + 1)) as Partial<CoachFeedback>;
    if (typeof parsed.summary !== "string" || !parsed.summary.trim()) {
      return fallback;
    }
    const priorityFixes = Array.isArray(parsed.priorityFixes)
      ? parsed.priorityFixes
          .filter((item) => item && typeof item.issue === "string" && typeof item.howToPractice === "string")
          .slice(0, 5)
          .map((item) => ({
            measureRange: String(item.measureRange || "Full piece"),
            category: VALID_CATEGORIES.has(item.category) ? item.category : "pitch",
            issue: item.issue.trim(),
            howToPractice: item.howToPractice.trim(),
          }))
      : fallback.priorityFixes;

    const drills = Array.isArray(parsed.drills)
      ? parsed.drills
          .filter((d) => d && typeof d.title === "string" && Array.isArray(d.steps))
          .slice(0, 4)
          .map((d) => ({
            title: d.title.trim(),
            measureRange: String(d.measureRange || "Full piece"),
            targetBpm: Number.isFinite(Number(d.targetBpm)) ? Number(d.targetBpm) : 72,
            focus: VALID_CATEGORIES.has(d.focus) ? d.focus : "rhythm",
            steps: d.steps.map((s) => String(s).trim()).filter(Boolean).slice(0, 5),
          }))
      : fallback.drills;

    return {
      source: "byok_llm",
      model: modelName,
      summary: parsed.summary.trim(),
      strengths: Array.isArray(parsed.strengths)
        ? parsed.strengths.map((s) => String(s).trim()).filter(Boolean).slice(0, 4)
        : fallback.strengths,
      priorityFixes: priorityFixes.length > 0 ? priorityFixes : fallback.priorityFixes,
      drills: drills.length > 0 ? drills : fallback.drills,
    };
  } catch {
    return fallback;
  }
}

export interface ByokCoachResult {
  coach: CoachFeedback;
  error?: string;
}

export async function requestByokCoachingWithStatus(
  report: AnalysisReport,
  settings: AppSettings,
  proxyEndpoint = "/api/ai/proxy",
  fetchImpl: typeof fetch = fetch
): Promise<ByokCoachResult> {
  const baseUrl = settings.ai.baseUrl.replace(/\/+$/, "");
  const model = settings.ai.coachModel.trim();
  if (!baseUrl || !model) {
    return {
      coach: report.coach,
      error: "Configure an AI Base URL and Coach Model in Studio Settings first.",
    };
  }
  const preset = getProviderPreset(settings.ai.providerPreset);
  const messages = buildGroundedCoachMessages(report, settings);
  const isAnthropic = preset.protocol === "anthropic";
  const url = isAnthropic ? `${baseUrl}/messages` : `${baseUrl}/chat/completions`;
  const payload = isAnthropic
    ? {
        model,
        max_tokens: 1200,
        system: messages[0].content,
        messages: [{ role: "user", content: messages[1].content }],
      }
    : {
        model,
        temperature: 0.3,
        messages,
      };

  try {
    const res = await fetchImpl(proxyEndpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        method: "POST",
        protocol: preset.protocol,
        apiKey: settings.ai.apiKey,
        payload,
      }),
    });
    if (!res.ok) {
      let detail = `AI provider returned HTTP ${res.status}`;
      try {
        const errBody = (await res.json()) as {
          error?: string | { message?: string };
          detail?: string;
        };
        if (typeof errBody.detail === "string") detail = errBody.detail;
        else if (typeof errBody.error === "string") detail = errBody.error;
        else if (errBody.error && typeof errBody.error.message === "string")
          detail = errBody.error.message;
      } catch {
        // keep default
      }
      return { coach: report.coach, error: detail };
    }
    const data = (await res.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
      content?: Array<{ type?: string; text?: string }>;
    };
    const rawText = isAnthropic
      ? (data.content ?? []).map((b) => b.text ?? "").join("\n")
      : data.choices?.[0]?.message?.content ?? "";
    const parsed = parseCoachJsonResponse(rawText, report.coach, model);
    if (parsed.source !== "byok_llm") {
      return {
        coach: report.coach,
        error: "AI model replied in an unexpected format; showing deterministic coaching.",
      };
    }
    return { coach: parsed };
  } catch (err) {
    return {
      coach: report.coach,
      error: err instanceof Error ? err.message : "Unable to reach AI provider.",
    };
  }
}

export async function requestByokCoaching(
  report: AnalysisReport,
  settings: AppSettings,
  proxyEndpoint = "/api/ai/proxy",
  fetchImpl: typeof fetch = fetch
): Promise<CoachFeedback> {
  const res = await requestByokCoachingWithStatus(report, settings, proxyEndpoint, fetchImpl);
  return res.coach;
}

export interface VisionMarkingSuggestion {
  id: string;
  measure: number;
  beat: number;
  label: string;
  detail: string;
  confidence: number;
}

export async function requestByokVisionMarkings(
  previewBase64: string,
  settings: AppSettings,
  proxyEndpoint = "/api/ai/proxy",
  fetchImpl: typeof fetch = fetch
): Promise<{ items: VisionMarkingSuggestion[]; error?: string }> {
  const baseUrl = settings.ai.baseUrl.replace(/\/+$/, "");
  const model = (settings.ai.visionModel || settings.ai.coachModel).trim();
  if (!baseUrl || !model) {
    return {
      items: [],
      error: "Configure a Vision Model and API key in Studio Settings to run VLM marking extraction.",
    };
  }
  const preset = getProviderPreset(settings.ai.providerPreset);
  const isAnthropic = preset.protocol === "anthropic";
  const url = isAnthropic ? `${baseUrl}/messages` : `${baseUrl}/chat/completions`;
  const prompt = [
    "Inspect this sheet music page image and extract expressive markings that OMR often misses:",
    "dynamics (pp, p, mp, mf, f, ff, cresc., dim., sfz), sustain pedal markings (Ped., *), tempo/expression text (dolce, rit., accel., legato), and fingerings.",
    'Return ONLY valid JSON: {"markings": [{"measure": 1, "beat": 1, "label": "mf", "detail": "Right hand melody dynamic", "confidence": 0.9}]}.',
  ].join(" ");

  const payload = isAnthropic
    ? {
        model,
        max_tokens: 900,
        messages: [
          {
            role: "user",
            content: [
              {
                type: "image",
                source: { type: "base64", media_type: "image/jpeg", data: previewBase64 },
              },
              { type: "text", text: prompt },
            ],
          },
        ],
      }
    : {
        model,
        temperature: 0.2,
        messages: [
          {
            role: "user",
            content: [
              { type: "text", text: prompt },
              {
                type: "image_url",
                image_url: {
                  url: `data:image/jpeg;base64,${previewBase64}`,
                  detail: settings.ai.visionDetail,
                },
              },
            ],
          },
        ],
      };

  try {
    const res = await fetchImpl(proxyEndpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        method: "POST",
        protocol: preset.protocol,
        apiKey: settings.ai.apiKey,
        payload,
      }),
    });
    if (!res.ok) {
      return { items: [], error: `Vision provider returned HTTP ${res.status}` };
    }
    const data = (await res.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
      content?: Array<{ type?: string; text?: string }>;
    };
    const rawText = isAnthropic
      ? (data.content ?? []).map((b) => b.text ?? "").join("\n")
      : data.choices?.[0]?.message?.content ?? "";
    const start = rawText.indexOf("{");
    const end = rawText.lastIndexOf("}");
    if (start === -1 || end <= start) {
      return { items: [], error: "Vision model did not return structured JSON markings." };
    }
    const parsed = JSON.parse(rawText.slice(start, end + 1)) as {
      markings?: Array<Partial<VisionMarkingSuggestion>>;
    };
    const items: VisionMarkingSuggestion[] = (parsed.markings ?? [])
      .filter((m) => m && typeof m.label === "string")
      .slice(0, 40)
      .map((m, idx) => ({
        id: `vlm-${idx + 1}`,
        measure: Math.max(1, Number(m.measure) || 1),
        beat: Math.max(1, Number(m.beat) || 1),
        label: String(m.label).trim(),
        detail: String(m.detail || "Extracted via BYOK Vision LLM").trim(),
        confidence: Math.max(0.1, Math.min(1.0, Number(m.confidence) || 0.85)),
      }));
    return { items };
  } catch (err) {
    return {
      items: [],
      error: err instanceof Error ? err.message : "Vision LLM request failed.",
    };
  }
}

export function extractMeasureCitations(text: string): number[] {
  const nums = new Set<number>();
  const rangeRe = /\[m\.?\s*(\d{1,3})\s*[-–—~]\s*(?:m\.?\s*)?(\d{1,3})\]/gi;
  let rm: RegExpExecArray | null = null;
  while ((rm = rangeRe.exec(text)) !== null) {
    const a = Number(rm[1]);
    const b = Number(rm[2]);
    if (Number.isInteger(a) && a >= 1 && a <= 999) nums.add(a);
    if (Number.isInteger(b) && b >= 1 && b <= 999) nums.add(b);
  }
  const re = /(?:\[m\.?\s*(\d{1,3})\]|\bm\.\s*(\d{1,3})\b)/gi;
  let match: RegExpExecArray | null = null;
  while ((match = re.exec(text)) !== null) {
    const val = Number(match[1] ?? match[2]);
    if (Number.isInteger(val) && val >= 1 && val <= 999) {
      nums.add(val);
    }
  }
  return Array.from(nums).sort((a, b) => a - b);
}

export interface ByokAssistantResult {
  answer: string;
  model: string;
  citedMeasures: number[];
  error?: string;
}

function normalizeChatHistoryForTurn(
  history: Array<{ role: "user" | "assistant"; content: string }>
): Array<{ role: "user" | "assistant"; content: string }> {
  // Collapse consecutive same-role messages, drop leading assistant turns,
  // and drop a trailing unanswered user turn so appending the new user turn
  // always obeys strict user/assistant alternation (required by Anthropic /v1/messages).
  const cleaned: Array<{ role: "user" | "assistant"; content: string }> = [];
  for (const item of history.slice(-8)) {
    const content = (item?.content ?? "").trim().slice(0, 1400);
    if (!content) continue;
    const role = item.role === "assistant" ? "assistant" : "user";
    if (cleaned.length === 0 && role === "assistant") continue;
    const prev = cleaned[cleaned.length - 1];
    if (prev && prev.role === role) {
      prev.content = `${prev.content}\n${content}`.slice(0, 1400);
    } else {
      cleaned.push({ role, content });
    }
  }
  while (cleaned.length > 0 && cleaned[cleaned.length - 1].role === "user") {
    cleaned.pop();
  }
  return cleaned.slice(-6);
}

export async function requestByokAssistantReply(
  groundedSystemPrompt: string,
  groundedUserPrompt: string,
  history: Array<{ role: "user" | "assistant"; content: string }>,
  settings: AppSettings,
  proxyEndpoint = "/api/ai/proxy",
  fetchImpl: typeof fetch = fetch
): Promise<ByokAssistantResult | null> {
  const baseUrl = settings.ai.baseUrl.replace(/\/+$/, "");
  const model = settings.ai.coachModel.trim();
  if (!baseUrl || !model) {
    return null;
  }
  const preset = getProviderPreset(settings.ai.providerPreset);
  const isAnthropic = preset.protocol === "anthropic";
  const url = isAnthropic ? `${baseUrl}/messages` : `${baseUrl}/chat/completions`;
  const recentHistory = normalizeChatHistoryForTurn(history);

  const payload = isAnthropic
    ? {
        model,
        max_tokens: 1000,
        system: groundedSystemPrompt,
        messages: [...recentHistory, { role: "user", content: groundedUserPrompt }],
      }
    : {
        model,
        temperature: 0.35,
        messages: [
          { role: "system", content: groundedSystemPrompt },
          ...recentHistory,
          { role: "user", content: groundedUserPrompt },
        ],
      };

  try {
    const res = await fetchImpl(proxyEndpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        method: "POST",
        protocol: preset.protocol,
        apiKey: settings.ai.apiKey,
        payload,
      }),
    });
    if (!res.ok) {
      let detail = `AI provider returned HTTP ${res.status}`;
      try {
        const errBody = (await res.json()) as {
          error?: string | { message?: string };
          detail?: string;
        };
        if (typeof errBody.detail === "string") detail = errBody.detail;
        else if (typeof errBody.error === "string") detail = errBody.error;
        else if (errBody.error && typeof errBody.error.message === "string")
          detail = errBody.error.message;
      } catch {
        // keep default
      }
      return { answer: "", model, citedMeasures: [], error: detail };
    }
    const data = (await res.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
      content?: Array<{ type?: string; text?: string }>;
    };
    const rawText = isAnthropic
      ? (data.content ?? []).map((b) => b.text ?? "").join("\n").trim()
      : (data.choices?.[0]?.message?.content ?? "").trim();
    if (!rawText) {
      return {
        answer: "",
        model,
        citedMeasures: [],
        error: "AI provider returned an empty response.",
      };
    }
    return {
      answer: rawText,
      model,
      citedMeasures: extractMeasureCitations(rawText),
    };
  } catch (err) {
    return {
      answer: "",
      model,
      citedMeasures: [],
      error: err instanceof Error ? err.message : "AI assistant request failed.",
    };
  }
}

