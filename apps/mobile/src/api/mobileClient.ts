import {
  sanitizeAppSettings,
  type AppSettings,
  type PracticeSessionSummary,
  type WorkWithEditions,
} from "@musix/music-core";

export function normalizeServerUrl(raw: string): string {
  const trimmed = String(raw || "").trim().replace(/\/+$/, "");
  if (!trimmed) return "http://127.0.0.1:8000";
  if (!/^https?:\/\//i.test(trimmed)) return `http://${trimmed}`;
  return trimmed;
}

async function readErrorMessage(res: Response, fallback: string): Promise<string> {
  try {
    const data = (await res.json()) as { detail?: string; error?: string };
    if (typeof data.detail === "string" && data.detail) return data.detail;
    if (typeof data.error === "string" && data.error) return data.error;
  } catch {
    // ignore non-JSON error
  }
  return `${fallback} (HTTP ${res.status})`;
}

export class MusixMobileClient {
  private baseUrl: string;
  private fetchImpl: typeof fetch;

  constructor(baseUrl = "http://127.0.0.1:8000", fetchImpl: typeof fetch = fetch) {
    this.baseUrl = normalizeServerUrl(baseUrl);
    this.fetchImpl = fetchImpl;
  }

  getBaseUrl(): string {
    return this.baseUrl;
  }

  private async request(url: string, init?: RequestInit, timeoutMs = 30_000): Promise<Response> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await this.fetchImpl(url, { ...init, signal: controller.signal });
    } finally {
      clearTimeout(timer);
    }
  }

  async listWorks(): Promise<WorkWithEditions[]> {
    const res = await this.request(`${this.baseUrl}/api/works`);
    if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to fetch works"));
    const data = (await res.json()) as { works: WorkWithEditions[] };
    return data.works;
  }

  async getEditionMusicXml(editionId: string): Promise<string> {
    const res = await this.request(
      `${this.baseUrl}/api/editions/${encodeURIComponent(editionId)}/musicxml`
    );
    if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load sheet"));
    return await res.text();
  }

  async getSettings(): Promise<AppSettings> {
    const res = await this.request(`${this.baseUrl}/api/settings`);
    if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to fetch settings"));
    const data = (await res.json()) as { settings: unknown };
    return sanitizeAppSettings(data.settings);
  }

  async saveSettings(settings: AppSettings): Promise<AppSettings> {
    const res = await this.request(`${this.baseUrl}/api/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings }),
    });
    if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to save settings"));
    const data = (await res.json()) as { settings: unknown };
    return sanitizeAppSettings(data.settings);
  }

  async uploadAudioTake(params: {
    uri: string;
    filename: string;
    mimeType: string;
    editionId: string;
    genreProfile: string;
  }): Promise<PracticeSessionSummary> {
    const form = new FormData();
    form.append("file", {
      uri: params.uri,
      name: params.filename,
      type: params.mimeType,
    } as unknown as Blob);
    form.append("editionId", params.editionId);
    form.append("genreProfile", params.genreProfile);
    form.append("inputSource", "audio_mic");

    const res = await this.request(
      `${this.baseUrl}/api/practice/analyze`,
      { method: "POST", body: form },
      60_000
    );
    if (!res.ok) throw new Error(await readErrorMessage(res, "Analysis failed"));
    const data = (await res.json()) as { session: PracticeSessionSummary };
    return data.session;
  }

  async uploadSheetScan(params: {
    uri: string;
    filename: string;
    mimeType: string;
    title?: string;
    genreProfile?: string;
  }): Promise<{ work: WorkWithEditions; confidenceScore: number }> {
    const form = new FormData();
    form.append("file", {
      uri: params.uri,
      name: params.filename,
      type: params.mimeType,
    } as unknown as Blob);
    if (params.title) form.append("title", params.title);
    if (params.genreProfile) form.append("genreProfile", params.genreProfile);

    const res = await this.request(
      `${this.baseUrl}/api/sheets/omr-import`,
      { method: "POST", body: form },
      60_000
    );
    if (!res.ok) throw new Error(await readErrorMessage(res, "OMR scan failed"));
    const data = (await res.json()) as {
      work: WorkWithEditions;
      omr: { confidenceScore: number };
    };
    return { work: data.work, confidenceScore: data.omr.confidenceScore };
  }
}
