import { useEffect, useState } from "react";
import {
  Check,
  Cpu,
  Eye,
  EyeOff,
  FileMusic,
  HardDrive,
  Loader2,
  Mic,
  RefreshCw,
  SlidersHorizontal,
  X,
} from "lucide-react";
import {
  AI_PROVIDER_CATALOG,
  GENRE_PROFILES,
  getProviderPreset,
  probeAvailableModels,
  type AiProviderPresetId,
  type AppSettings,
  type SettingsTabId,
} from "@musix/music-core";
import type { StorageInfo } from "../api/client";

interface SettingsModalProps {
  settings: AppSettings;
  storageInfo: StorageInfo | null;
  initialTab?: SettingsTabId;
  onSave: (next: AppSettings) => Promise<void>;
  onClose: () => void;
}

const TABS: Array<{ id: SettingsTabId; label: string; icon: typeof Cpu }> = [
  { id: "ai", label: "AI & Models", icon: Cpu },
  { id: "coach", label: "Coach & Grading", icon: SlidersHorizontal },
  { id: "audio", label: "Audio & MIDI", icon: Mic },
  { id: "sheet", label: "Sheet Studio", icon: FileMusic },
  { id: "storage", label: "Storage & B2", icon: HardDrive },
];

export function SettingsModal({
  settings,
  storageInfo,
  initialTab = "ai",
  onSave,
  onClose,
}: SettingsModalProps) {
  const [tab, setTab] = useState<SettingsTabId>(initialTab);
  const [draft, setDraft] = useState<AppSettings>(settings);
  const [showApiKey, setShowApiKey] = useState(false);
  const [showB2Key, setShowB2Key] = useState(false);
  const [probing, setProbing] = useState(false);
  const [models, setModels] = useState<string[]>([]);
  const [probeStatus, setProbeStatus] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const applyPreset = (presetId: AiProviderPresetId) => {
    const preset = getProviderPreset(presetId);
    setDraft((prev) => ({
      ...prev,
      ai: {
        ...prev.ai,
        providerPreset: presetId,
        baseUrl: preset.defaultBaseUrl || prev.ai.baseUrl,
        coachModel: preset.defaultCoachModel || prev.ai.coachModel,
        visionModel: preset.defaultVisionModel || prev.ai.visionModel,
        audioModel: preset.defaultAudioModel,
      },
    }));
    setProbeStatus(null);
  };

  const handleProbeModels = async () => {
    setProbing(true);
    setProbeStatus(null);
    const res = await probeAvailableModels(draft);
    setProbing(false);
    if (res.reachable) {
      setModels(res.models);
      setProbeStatus(
        res.models.length > 0
          ? `Connected · ${res.models.length} models discovered`
          : "Connected · endpoint reachable"
      );
    } else {
      setModels([]);
      setProbeStatus(res.error ? `Unreachable (${res.error})` : "Endpoint unreachable");
    }
  };

  const handleSave = async () => {
    setSaving(true);
    setSaveError(null);
    try {
      await onSave(draft);
      onClose();
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Failed to save settings.");
    } finally {
      setSaving(false);
    }
  };

  const activePreset = getProviderPreset(draft.ai.providerPreset);

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Musix Settings"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-card">
        <div className="modal-header">
          <div>
            <h2 style={{ margin: 0, fontSize: 17, fontWeight: 600 }}>Studio Settings</h2>
            <p style={{ margin: "2px 0 0", fontSize: 12, color: "var(--ink-muted)" }}>
              Bring your own AI API key (Gemini, Claude, OpenAI, Ollama, CLI Bridge) and Backblaze B2 storage.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            onClick={onClose}
            aria-label="Close settings"
          >
            <X size={16} />
          </button>
        </div>

        <div className="modal-body">
          <nav className="modal-nav" aria-label="Settings sections">
            {TABS.map((t) => {
              const Icon = t.icon;
              return (
                <button
                  key={t.id}
                  type="button"
                  className={`modal-nav-btn ${tab === t.id ? "active" : ""}`}
                  onClick={() => setTab(t.id)}
                >
                  <Icon size={15} />
                  {t.label}
                </button>
              );
            })}
          </nav>

          <div className="modal-content">
            {saveError && <div className="alert-banner error">{saveError}</div>}
            {tab === "ai" && (
              <>
                <div className="field-group">
                  <label className="field-label">AI Provider Preset</label>
                  <div className="preset-grid">
                    {AI_PROVIDER_CATALOG.map((p) => (
                      <button
                        key={p.id}
                        type="button"
                        className={`preset-card ${
                          draft.ai.providerPreset === p.id ? "active" : ""
                        }`}
                        onClick={() => applyPreset(p.id)}
                      >
                        <span style={{ fontSize: 13, fontWeight: 600 }}>{p.shortLabel}</span>
                        <span style={{ fontSize: 11, color: "var(--ink-muted)" }}>{p.badge}</span>
                      </button>
                    ))}
                  </div>
                  <span className="field-hint">{activePreset.description}</span>
                </div>

                <div className="field-group">
                  <label className="field-label" htmlFor="ai-base-url">
                    API Base URL
                  </label>
                  <input
                    id="ai-base-url"
                    className="input mono"
                    value={draft.ai.baseUrl}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        ai: { ...prev.ai, baseUrl: e.target.value },
                      }))
                    }
                    placeholder="https://generativelanguage.googleapis.com/v1beta/openai"
                  />
                </div>

                <div className="field-group">
                  <label className="field-label" htmlFor="ai-api-key">
                    API Key
                  </label>
                  <div style={{ display: "flex", gap: 6 }}>
                    <input
                      id="ai-api-key"
                      className="input mono"
                      type={showApiKey ? "text" : "password"}
                      value={draft.ai.apiKey}
                      onChange={(e) =>
                        setDraft((prev) => ({
                          ...prev,
                          ai: { ...prev.ai, apiKey: e.target.value },
                        }))
                      }
                      placeholder={activePreset.apiKeyPlaceholder}
                    />
                    <button
                      type="button"
                      className="btn btn-icon"
                      onClick={() => setShowApiKey((v) => !v)}
                      aria-label={showApiKey ? "Hide API key" : "Show API key"}
                    >
                      {showApiKey ? <EyeOff size={15} /> : <Eye size={15} />}
                    </button>
                  </div>
                  <span className="field-hint">
                    Stored locally with 0600 permissions and routed through the SSRF-hardened proxy.
                  </span>
                </div>

                <div className="field-group">
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                    }}
                  >
                    <label className="field-label" htmlFor="ai-coach-model">
                      Coach & Score QA Model
                    </label>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={handleProbeModels}
                      disabled={probing}
                    >
                      {probing ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />}
                      Discover Models
                    </button>
                  </div>
                  <input
                    id="ai-coach-model"
                    className="input mono"
                    list="musix-discovered-models"
                    value={draft.ai.coachModel}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        ai: { ...prev.ai, coachModel: e.target.value },
                      }))
                    }
                    placeholder="gemini-2.5-pro or claude-sonnet-4-5"
                  />
                  <datalist id="musix-discovered-models">
                    {models.map((m) => (
                      <option key={m} value={m} />
                    ))}
                  </datalist>
                  {probeStatus && <span className="field-hint">{probeStatus}</span>}
                </div>

                <div className="form-grid-2">
                  <div className="field-group">
                    <label className="field-label" htmlFor="ai-vision-model">
                      Vision OMR Markings Model
                    </label>
                    <input
                      id="ai-vision-model"
                      className="input mono"
                      value={draft.ai.visionModel}
                      onChange={(e) =>
                        setDraft((prev) => ({
                          ...prev,
                          ai: { ...prev.ai, visionModel: e.target.value },
                        }))
                      }
                      placeholder="gemini-2.5-flash"
                    />
                  </div>
                  <div className="field-group">
                    <label className="field-label" htmlFor="ai-audio-model">
                      Multimodal Audio Model (Optional)
                    </label>
                    <input
                      id="ai-audio-model"
                      className="input mono"
                      value={draft.ai.audioModel}
                      onChange={(e) =>
                        setDraft((prev) => ({
                          ...prev,
                          ai: { ...prev.ai, audioModel: e.target.value },
                        }))
                      }
                      placeholder="gemini-2.5-flash"
                    />
                  </div>
                </div>
              </>
            )}

            {tab === "coach" && (
              <>
                <div className="field-group">
                  <label className="field-label" htmlFor="default-genre">
                    Default Repertoire Genre Profile
                  </label>
                  <select
                    id="default-genre"
                    className="select"
                    value={draft.coach.defaultGenreProfile}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        coach: {
                          ...prev.coach,
                          defaultGenreProfile: e.target.value as AppSettings["coach"]["defaultGenreProfile"],
                        },
                      }))
                    }
                  >
                    {GENRE_PROFILES.map((g) => (
                      <option key={g.id} value={g.id}>
                        {g.label} — {g.emphasis}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="form-grid-2">
                  <div className="field-group">
                    <label className="field-label" htmlFor="grading-strictness">
                      Grading Strictness
                    </label>
                    <select
                      id="grading-strictness"
                      className="select"
                      value={draft.coach.strictness}
                      onChange={(e) =>
                        setDraft((prev) => ({
                          ...prev,
                          coach: {
                            ...prev.coach,
                            strictness: e.target.value as AppSettings["coach"]["strictness"],
                          },
                        }))
                      }
                    >
                      <option value="encouraging">Encouraging (Daily Practice)</option>
                      <option value="balanced">Balanced (Default)</option>
                      <option value="conservatory">Conservatory (Audition Prep)</option>
                    </select>
                  </div>

                  <div className="field-group">
                    <label className="field-label" htmlFor="coach-tone">
                      Coach Tone
                    </label>
                    <select
                      id="coach-tone"
                      className="select"
                      value={draft.coach.tone}
                      onChange={(e) =>
                        setDraft((prev) => ({
                          ...prev,
                          coach: {
                            ...prev.coach,
                            tone: e.target.value as AppSettings["coach"]["tone"],
                          },
                        }))
                      }
                    >
                      <option value="supportive">Supportive & Clear</option>
                      <option value="direct">Concise & Direct</option>
                      <option value="technical">Deep Conservatory Technical</option>
                    </select>
                  </div>
                </div>

                <div className="field-group">
                  <label className="field-label" htmlFor="practice-notes">
                    Personal Practice Context (Optional)
                  </label>
                  <textarea
                    id="practice-notes"
                    className="textarea"
                    rows={3}
                    value={draft.coach.globalPracticeNotes}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        coach: { ...prev.coach, globalPracticeNotes: e.target.value },
                      }))
                    }
                    placeholder="e.g., Playing on an upright acoustic piano; working on lighter left-hand voicing."
                  />
                </div>
              </>
            )}

            {tab === "audio" && (
              <>
                <div className="alert-banner info">
                  <span>
                    Disabling OS Auto-Gain Control preserves your true piano dynamic range (pp to ff).
                  </span>
                </div>

                <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <input
                    type="checkbox"
                    checked={draft.audio.disableAgc}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        audio: { ...prev.audio, disableAgc: e.target.checked },
                      }))
                    }
                  />
                  <span>Disable Automatic Gain Control (AGC) during mic recording</span>
                </label>

                <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <input
                    type="checkbox"
                    checked={draft.audio.disableNoiseSuppression}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        audio: { ...prev.audio, disableNoiseSuppression: e.target.checked },
                      }))
                    }
                  />
                  <span>Disable speech noise suppression (prevents cutting sustained piano tails)</span>
                </label>

                <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <input
                    type="checkbox"
                    checked={draft.audio.disableEchoCancellation}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        audio: { ...prev.audio, disableEchoCancellation: e.target.checked },
                      }))
                    }
                  />
                  <span>Disable acoustic echo cancellation</span>
                </label>
              </>
            )}

            {tab === "sheet" && (
              <>
                <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <input
                    type="checkbox"
                    checked={draft.sheet.autoRunStaticQa}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        sheet: { ...prev.sheet, autoRunStaticQa: e.target.checked },
                      }))
                    }
                  />
                  <span>Run automatic music-theory QA on every uploaded score</span>
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <input
                    type="checkbox"
                    checked={draft.sheet.showPracticeHeatmap}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        sheet: { ...prev.sheet, showPracticeHeatmap: e.target.checked },
                      }))
                    }
                  />
                  <span>Show bar-by-bar practice heatmap below vector score</span>
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <input
                    type="checkbox"
                    checked={draft.sheet.showAiPedalOverlay}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        sheet: { ...prev.sheet, showAiPedalOverlay: e.target.checked },
                      }))
                    }
                  />
                  <span>Display AI suggested pedaling overlays when available</span>
                </label>
              </>
            )}

            {tab === "storage" && (
              <>
                <div className="field-group">
                  <label className="field-label" htmlFor="storage-provider">
                    Sheet & Audio Object Storage
                  </label>
                  <select
                    id="storage-provider"
                    className="select"
                    value={draft.storage.provider}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        storage: {
                          ...prev.storage,
                          provider: e.target.value as "local" | "backblaze_b2",
                        },
                      }))
                    }
                  >
                    <option value="local">Local Disk Storage (Zero-Config)</option>
                    <option value="backblaze_b2">Backblaze B2 Cloud Bucket (10GB Free Tier)</option>
                  </select>
                  {storageInfo && (
                    <span className="field-hint">
                      Active backend: <strong>{storageInfo.provider}</strong> ({storageInfo.bucket})
                    </span>
                  )}
                </div>

                {draft.storage.provider === "backblaze_b2" && (
                  <>
                    <div className="form-grid-2-1">
                      <div className="field-group">
                        <label className="field-label">B2 S3 Endpoint URL</label>
                        <input
                          className="input mono"
                          value={draft.storage.b2EndpointUrl}
                          onChange={(e) =>
                            setDraft((prev) => ({
                              ...prev,
                              storage: { ...prev.storage, b2EndpointUrl: e.target.value },
                            }))
                          }
                        />
                      </div>
                      <div className="field-group">
                        <label className="field-label">Region</label>
                        <input
                          className="input mono"
                          value={draft.storage.b2Region}
                          onChange={(e) =>
                            setDraft((prev) => ({
                              ...prev,
                              storage: { ...prev.storage, b2Region: e.target.value },
                            }))
                          }
                        />
                      </div>
                    </div>

                    <div className="form-grid-2">
                      <div className="field-group">
                        <label className="field-label">Bucket Name</label>
                        <input
                          className="input mono"
                          value={draft.storage.b2BucketName}
                          onChange={(e) =>
                            setDraft((prev) => ({
                              ...prev,
                              storage: { ...prev.storage, b2BucketName: e.target.value },
                            }))
                          }
                          placeholder="musix-sheets-prod"
                        />
                      </div>
                      <div className="field-group">
                        <label className="field-label">Key ID</label>
                        <input
                          className="input mono"
                          value={draft.storage.b2KeyId}
                          onChange={(e) =>
                            setDraft((prev) => ({
                              ...prev,
                              storage: { ...prev.storage, b2KeyId: e.target.value },
                            }))
                          }
                        />
                      </div>
                    </div>

                    <div className="field-group">
                      <label className="field-label">Application Key</label>
                      <div style={{ display: "flex", gap: 6 }}>
                        <input
                          className="input mono"
                          type={showB2Key ? "text" : "password"}
                          value={draft.storage.b2ApplicationKey}
                          onChange={(e) =>
                            setDraft((prev) => ({
                              ...prev,
                              storage: { ...prev.storage, b2ApplicationKey: e.target.value },
                            }))
                          }
                        />
                        <button
                          type="button"
                          className="btn btn-icon"
                          onClick={() => setShowB2Key((v) => !v)}
                          aria-label="Toggle B2 key visibility"
                        >
                          {showB2Key ? <EyeOff size={15} /> : <Eye size={15} />}
                        </button>
                      </div>
                    </div>

                    <div className="field-group">
                      <label className="field-label">Cloudflare CDN Base URL (Optional Zero-Egress)</label>
                      <input
                        className="input mono"
                        value={draft.storage.b2PublicCdnUrl}
                        onChange={(e) =>
                          setDraft((prev) => ({
                            ...prev,
                            storage: { ...prev.storage, b2PublicCdnUrl: e.target.value },
                          }))
                        }
                        placeholder="https://cdn.your-musix-domain.com"
                      />
                    </div>
                  </>
                )}
              </>
            )}
          </div>
        </div>

        <div className="modal-footer">
          <span style={{ fontSize: 12, color: "var(--ink-muted)" }}>
            Recording quality is never penalized — all dynamic scores normalize internally.
          </span>
          <div style={{ display: "flex", gap: 8 }}>
            <button type="button" className="btn" onClick={onClose}>
              Cancel
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={handleSave}
              disabled={saving}
            >
              {saving ? <Loader2 size={14} className="spin" /> : <Check size={14} />}
              Save Settings
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
