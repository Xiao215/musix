import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Check,
  ChevronDown,
  Cpu,
  Eye,
  EyeOff,
  Keyboard,
  Loader2,
  LogIn,
  Mic,
  RefreshCw,
  SlidersHorizontal,
  X,
} from "lucide-react";
import {
  probeAvailableModels,
  type AiProviderPresetId,
  type AppSettings,
  type SettingsTabId,
} from "@musix/music-core";
import {
  logoutAuth,
  syncGoogleDrive,
  type AuthStatus,
  type StorageInfo,
} from "../api/client";

interface SettingsModalProps {
  settings: AppSettings;
  storageInfo: StorageInfo | null;
  authStatus?: AuthStatus | null;
  initialTab?: SettingsTabId;
  onAuthChanged?: () => Promise<void>;
  onSave: (next: AppSettings) => Promise<void>;
  onClose: () => void;
}

const TABS: Array<{ id: SettingsTabId; label: string; icon: typeof Cpu }> = [
  { id: "general", label: "General", icon: SlidersHorizontal },
  { id: "ai", label: "AI", icon: Cpu },
  { id: "practice", label: "Practice", icon: Mic },
  { id: "shortcuts", label: "Shortcuts", icon: Keyboard },
];

const SHORTCUT_ITEMS: Array<{ keys: string[]; label: string }> = [
  { keys: ["Space"], label: "Play / Pause" },
  { keys: ["F"], label: "Full-screen sheet" },
  { keys: ["J"], label: "Seek back 2s" },
  { keys: ["L"], label: "Seek forward 2s" },
  { keys: ["A"], label: "Listen to My Take (Practice)" },
  { keys: ["B"], label: "Listen to Piano (Practice)" },
  { keys: ["1"], label: "Sheets" },
  { keys: ["2"], label: "Import" },
  { keys: ["P"], label: "Switch Score / Practice" },
  { keys: ["Ctrl", "I"], label: "Toggle AI panel (or Cmd+I)" },
  { keys: ["?"], label: "Shortcuts" },
  { keys: ["Esc"], label: "Close panel or full-screen" },
];

function inferProviderPreset(baseUrl: string): AiProviderPresetId {
  const u = baseUrl.trim().toLowerCase();
  if (u.includes("api.anthropic.com")) return "anthropic";
  if (u.includes("generativelanguage.googleapis.com")) return "gemini";
  if (u.includes("openrouter.ai")) return "openrouter";
  if (u.includes("api.openai.com")) return "openai";
  if (u.includes(":11434")) return "ollama";
  if (u.includes("127.0.0.1") || u.includes("localhost") || u.includes(".ts.net")) {
    return "local_bridge";
  }
  return "custom";
}

interface ModelComboboxProps {
  id: string;
  value: string;
  models: string[];
  placeholder: string;
  ariaLabel: string;
  allowSameAsPrimary?: boolean;
  primaryModel?: string;
  onChange: (value: string, immediate?: boolean) => void;
}

function ModelCombobox({
  id,
  value,
  models,
  placeholder,
  ariaLabel,
  allowSameAsPrimary = false,
  primaryModel,
  onChange,
}: ModelComboboxProps) {
  const [open, setOpen] = useState(false);
  const [filterActive, setFilterActive] = useState(false);
  const [menuPos, setMenuPos] = useState<{
    top?: number;
    bottom?: number;
    left: number;
    width: number;
    maxHeight: number;
  } | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const computePos = useCallback(() => {
    const el = rootRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    const gap = 4;
    const margin = 10;
    const spaceBelow = Math.max(80, window.innerHeight - rect.bottom - gap - margin);
    const spaceAbove = Math.max(80, rect.top - gap - margin);
    const up = spaceBelow < 160 && spaceAbove > spaceBelow;
    return up
      ? {
          bottom: window.innerHeight - rect.top + gap,
          left: rect.left,
          width: rect.width,
          maxHeight: Math.min(220, spaceAbove),
        }
      : {
          top: rect.bottom + gap,
          left: rect.left,
          width: rect.width,
          maxHeight: Math.min(220, spaceBelow),
        };
  }, []);

  useLayoutEffect(() => {
    if (!open) {
      setMenuPos(null);
      return;
    }
    setMenuPos(computePos());
  }, [open, computePos]);

  useEffect(() => {
    if (!open) return;
    const onDocDown = (e: MouseEvent) => {
      const t = e.target as Node | null;
      if (rootRef.current?.contains(t) || menuRef.current?.contains(t)) return;
      setOpen(false);
      setFilterActive(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setOpen(false);
        setFilterActive(false);
      }
    };
    const onReposition = () => setMenuPos(computePos());
    document.addEventListener("mousedown", onDocDown);
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("resize", onReposition);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
      window.removeEventListener("keydown", onKey, true);
      window.removeEventListener("resize", onReposition);
    };
  }, [open, computePos]);

  const trimmed = value.trim();
  const query = filterActive ? trimmed.toLowerCase() : "";
  const filteredModels = useMemo(() => {
    if (!query) return models;
    return models.filter((m) => m.toLowerCase().includes(query));
  }, [models, query]);

  const hasDropdown = models.length > 0 || allowSameAsPrimary;

  return (
    <div ref={rootRef} className="model-combobox">
      <div className={`model-combobox-wrap ${open ? "open" : ""}`}>
        <input
          ref={inputRef}
          id={id}
          type="text"
          className="model-combobox-input mono"
          aria-label={ariaLabel}
          placeholder={placeholder}
          value={value}
          onFocus={() => {
            if (hasDropdown) {
              setOpen(true);
              setFilterActive(false);
            }
          }}
          onChange={(e) => {
            onChange(e.target.value, false);
            if (hasDropdown) {
              setOpen(true);
              setFilterActive(true);
            }
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && open) {
              if (filteredModels.length === 1 && filterActive) {
                onChange(filteredModels[0]!, true);
              }
              setOpen(false);
              setFilterActive(false);
            } else if (e.key === "ArrowDown" && hasDropdown && !open) {
              e.preventDefault();
              setOpen(true);
              setFilterActive(false);
            }
          }}
        />
        {hasDropdown && (
          <button
            type="button"
            className="model-combobox-chevron"
            aria-label={`Show ${ariaLabel} options`}
            tabIndex={-1}
            onClick={() => {
              setOpen((prev) => {
                const next = !prev;
                if (next) {
                  setFilterActive(false);
                  inputRef.current?.focus();
                }
                return next;
              });
            }}
          >
            <ChevronDown
              size={14}
              style={{
                transform: open ? "rotate(180deg)" : "none",
                transition: "transform 130ms ease",
              }}
            />
          </button>
        )}
      </div>

      {open &&
        hasDropdown &&
        menuPos &&
        createPortal(
          <div
            ref={menuRef}
            role="listbox"
            aria-label={ariaLabel}
            className="model-combobox-menu"
            style={{
              position: "fixed",
              top: menuPos.top,
              bottom: menuPos.bottom,
              left: menuPos.left,
              width: menuPos.width,
              maxHeight: menuPos.maxHeight,
              zIndex: 1200,
            }}
            onClick={(e) => e.stopPropagation()}
          >
            {allowSameAsPrimary && (
              <>
                <button
                  type="button"
                  role="option"
                  aria-selected={!trimmed}
                  className={`model-combobox-item ${!trimmed ? "selected" : ""}`}
                  onClick={() => {
                    onChange("", true);
                    setOpen(false);
                    setFilterActive(false);
                  }}
                >
                  <span className="model-combobox-check">
                    {!trimmed ? <Check size={12} /> : null}
                  </span>
                  <span style={{ flex: 1, textAlign: "left" }}>Same as Model</span>
                  {primaryModel?.trim() && (
                    <span className="mono" style={{ fontSize: 11, color: "var(--ink-muted)" }}>
                      {primaryModel.trim()}
                    </span>
                  )}
                </button>
                {filteredModels.length > 0 && <div className="model-combobox-divider" />}
              </>
            )}

            {filteredModels.length === 0 ? (
              <div style={{ padding: "8px 10px", fontSize: 12, color: "var(--ink-muted)" }}>
                No matching models
              </div>
            ) : (
              filteredModels.map((m) => {
                const selected = m === trimmed;
                return (
                  <button
                    key={m}
                    type="button"
                    role="option"
                    aria-selected={selected}
                    className={`model-combobox-item mono ${selected ? "selected" : ""}`}
                    onClick={() => {
                      onChange(m, true);
                      setOpen(false);
                      setFilterActive(false);
                    }}
                  >
                    <span className="model-combobox-check">
                      {selected ? <Check size={12} /> : null}
                    </span>
                    <span
                      style={{
                        flex: 1,
                        textAlign: "left",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                      }}
                    >
                      {m}
                    </span>
                  </button>
                );
              })
            )}
          </div>,
          document.body
        )}
    </div>
  );
}

export function SettingsModal({
  settings,
  storageInfo,
  authStatus,
  initialTab = "general",
  onAuthChanged,
  onSave,
  onClose,
}: SettingsModalProps) {
  const [tab, setTab] = useState<SettingsTabId>(initialTab);
  const [draft, setDraft] = useState<AppSettings>(settings);
  const [showApiKey, setShowApiKey] = useState(false);
  const [syncingDrive, setSyncingDrive] = useState(false);
  const [driveMessage, setDriveMessage] = useState<string | null>(null);

  const [models, setModels] = useState<string[]>([]);
  const [probing, setProbing] = useState(false);
  const [probeError, setProbeError] = useState<string | null>(null);

  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [saveError, setSaveError] = useState<string | null>(null);

  const draftRef = useRef(draft);
  draftRef.current = draft;
  const dirtyRef = useRef(false);
  const debounceRef = useRef<number | null>(null);
  const savedHideRef = useRef<number | null>(null);

  const persistNow = useCallback(
    async (next: AppSettings) => {
      if (debounceRef.current !== null) {
        window.clearTimeout(debounceRef.current);
        debounceRef.current = null;
      }
      dirtyRef.current = false;
      setSaveState("saving");
      setSaveError(null);
      try {
        await onSave(next);
        setSaveState("saved");
        if (savedHideRef.current !== null) window.clearTimeout(savedHideRef.current);
        savedHideRef.current = window.setTimeout(() => setSaveState("idle"), 1500);
      } catch (err) {
        setSaveState("error");
        setSaveError(err instanceof Error ? err.message : "Failed to save settings.");
      }
    },
    [onSave]
  );

  const updateDraft = useCallback(
    (updater: (prev: AppSettings) => AppSettings, immediate = false) => {
      setDraft((prev) => {
        const next = updater(prev);
        draftRef.current = next;
        dirtyRef.current = true;
        if (immediate) {
          void persistNow(next);
        } else {
          if (debounceRef.current !== null) window.clearTimeout(debounceRef.current);
          debounceRef.current = window.setTimeout(() => {
            void persistNow(draftRef.current);
          }, 400);
        }
        return next;
      });
    },
    [persistNow]
  );

  const handleClose = useCallback(() => {
    if (dirtyRef.current) {
      void persistNow(draftRef.current);
    }
    onClose();
  }, [onClose, persistNow]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") handleClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (debounceRef.current !== null) window.clearTimeout(debounceRef.current);
      if (savedHideRef.current !== null) window.clearTimeout(savedHideRef.current);
    };
  }, [handleClose]);

  const fetchModels = useCallback(async (target: AppSettings) => {
    if (!target.ai.baseUrl.trim()) {
      setModels([]);
      setProbeError(null);
      return;
    }
    setProbing(true);
    setProbeError(null);
    const res = await probeAvailableModels(target);
    setProbing(false);
    if (res.reachable) {
      setModels(res.models);
      setProbeError(null);
    } else {
      setModels([]);
      setProbeError(res.error || "Endpoint unreachable");
    }
  }, []);

  // Auto-discover available models whenever the AI tab is opened or endpoint/key changes
  useEffect(() => {
    if (tab !== "ai" || !draft.ai.baseUrl.trim()) return;
    const timer = window.setTimeout(() => {
      void fetchModels(draftRef.current);
    }, 350);
    return () => window.clearTimeout(timer);
  }, [tab, draft.ai.baseUrl, draft.ai.apiKey, fetchModels]);

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Settings"
      onClick={(e) => {
        if (e.target === e.currentTarget) handleClose();
      }}
    >
      <div className="modal-card" style={{ width: "min(680px, 100%)" }}>
        <div className="modal-header" style={{ padding: "14px 18px" }}>
          <h2 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>Settings</h2>
          <div style={{ display: "inline-flex", alignItems: "center", gap: 10 }}>
            {saveState === "saving" && (
              <span className="settings-saved-pill">
                <Loader2 size={11.5} className="spin" />
                Saving
              </span>
            )}
            {saveState === "saved" && (
              <span className="settings-saved-pill saved">
                <Check size={11.5} strokeWidth={2.5} />
                Saved
              </span>
            )}
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              onClick={handleClose}
              aria-label="Close settings"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="modal-body" style={{ minHeight: 380 }}>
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

            {tab === "general" && (
              <>
                <div className="field-group">
                  <label className="field-label">Account &amp; Sync</label>
                  <div
                    className="surface-panel"
                    style={{
                      padding: "12px 14px",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 10,
                      flexWrap: "wrap",
                    }}
                  >
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 13 }}>
                        {authStatus?.user ? authStatus.user.name : "Not signed in"}
                      </div>
                      <div style={{ fontSize: 12, color: "var(--ink-muted)", marginTop: 2 }}>
                        {authStatus?.user
                          ? `${authStatus.user.email}${
                              authStatus.user.lastDriveSyncAt
                                ? ` · synced ${new Date(authStatus.user.lastDriveSyncAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
                                : ""
                            }`
                          : authStatus?.googleOAuthConfigured
                            ? "Sign in with Google to sync sheets to your Google Drive."
                            : "Configure Google OAuth credentials on the Sheets page or in .env."}
                      </div>
                      {driveMessage && (
                        <div style={{ fontSize: 11.5, color: "var(--ink-secondary)", marginTop: 4 }}>
                          {driveMessage}
                        </div>
                      )}
                    </div>
                    <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                      {authStatus?.user ? (
                        <>
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={syncingDrive}
                            onClick={async () => {
                              setSyncingDrive(true);
                              setDriveMessage(null);
                              try {
                                const res = await syncGoogleDrive();
                                setDriveMessage(
                                  `Synced (${res.pushed} uploaded, ${res.updated} updated, ${res.pulled} pulled).`
                                );
                                await onAuthChanged?.();
                              } catch (err) {
                                setDriveMessage(
                                  err instanceof Error ? err.message : "Sync failed."
                                );
                              } finally {
                                setSyncingDrive(false);
                              }
                            }}
                          >
                            {syncingDrive ? (
                              <Loader2 size={12.5} className="spin" />
                            ) : (
                              <RefreshCw size={12.5} />
                            )}
                            Sync Now
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={async () => {
                              await logoutAuth();
                              await onAuthChanged?.();
                            }}
                          >
                            Sign out
                          </button>
                        </>
                      ) : (
                        authStatus?.googleOAuthConfigured && (
                          <a href="/api/auth/google/login" className="btn btn-primary btn-sm">
                            <LogIn size={13} />
                            Sign in
                          </a>
                        )
                      )}
                    </div>
                  </div>
                </div>

                <div className="field-group">
                  <label className="field-label" htmlFor="default-zoom">
                    Default Sheet Zoom ({Math.round(draft.sheet.defaultZoom * 100)}%)
                  </label>
                  <input
                    id="default-zoom"
                    type="range"
                    min={0.6}
                    max={1.4}
                    step={0.01}
                    value={draft.sheet.defaultZoom}
                    onChange={(e) =>
                      updateDraft(
                        (prev) => ({
                          ...prev,
                          sheet: { ...prev.sheet, defaultZoom: Number(e.target.value) },
                        }),
                        true
                      )
                    }
                  />
                </div>

                {storageInfo && (
                  <div className="field-group">
                    <label className="field-label">Local Library Path</label>
                    <span className="field-hint mono">{storageInfo.bucket}</span>
                  </div>
                )}
              </>
            )}

            {tab === "ai" && (
              <>
                <div className="field-group">
                  <label className="field-label" htmlFor="ai-base-url">
                    API Base URL
                  </label>
                  <input
                    id="ai-base-url"
                    className="input mono"
                    value={draft.ai.baseUrl}
                    onChange={(e) => {
                      const val = e.target.value;
                      updateDraft((prev) => ({
                        ...prev,
                        ai: {
                          ...prev.ai,
                          baseUrl: val,
                          providerPreset: inferProviderPreset(val),
                        },
                      }));
                    }}
                    placeholder="https://api.openai.com/v1"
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
                        updateDraft((prev) => ({
                          ...prev,
                          ai: { ...prev.ai, apiKey: e.target.value },
                        }))
                      }
                      placeholder="sk-..."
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
                </div>

                <div className="field-group">
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <label className="field-label" htmlFor="ai-coach-model">
                      Model
                    </label>
                    <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                      {probing ? (
                        <span style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>Loading...</span>
                      ) : probeError ? (
                        <span style={{ fontSize: 11.5, color: "var(--tone-bad)" }}>{probeError}</span>
                      ) : models.length > 0 ? (
                        <span className="mono" style={{ fontSize: 11, color: "var(--ink-muted)" }}>
                          {models.length} available
                        </span>
                      ) : null}
                      <button
                        type="button"
                        className="btn btn-ghost btn-icon"
                        style={{ width: 24, height: 24 }}
                        onClick={() => void fetchModels(draft)}
                        disabled={probing}
                        aria-label="Refresh available models"
                        title="Refresh available models"
                      >
                        {probing ? <Loader2 size={12.5} className="spin" /> : <RefreshCw size={12.5} />}
                      </button>
                    </div>
                  </div>
                  <ModelCombobox
                    id="ai-coach-model"
                    ariaLabel="Model"
                    value={draft.ai.coachModel}
                    models={models}
                    placeholder="Select or type model ID..."
                    onChange={(val, immediate) =>
                      updateDraft(
                        (prev) => ({ ...prev, ai: { ...prev.ai, coachModel: val } }),
                        Boolean(immediate)
                      )
                    }
                  />
                </div>

                <div className="field-group">
                  <label className="field-label" htmlFor="ai-vision-model">
                    Vision Model
                  </label>
                  <ModelCombobox
                    id="ai-vision-model"
                    ariaLabel="Vision Model"
                    value={draft.ai.visionModel}
                    models={models}
                    allowSameAsPrimary
                    primaryModel={draft.ai.coachModel}
                    placeholder="Same as Model"
                    onChange={(val, immediate) =>
                      updateDraft(
                        (prev) => ({ ...prev, ai: { ...prev.ai, visionModel: val } }),
                        Boolean(immediate)
                      )
                    }
                  />
                </div>

                <label style={{ display: "flex", alignItems: "center", gap: 9, fontSize: 13 }}>
                  <input
                    type="checkbox"
                    checked={draft.ai.autoCoachAfterAnalysis}
                    onChange={(e) =>
                      updateDraft(
                        (prev) => ({
                          ...prev,
                          ai: { ...prev.ai, autoCoachAfterAnalysis: e.target.checked },
                        }),
                        true
                      )
                    }
                  />
                  <span>Auto-enhance coaching after take</span>
                </label>
              </>
            )}

            {tab === "practice" && (
              <>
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
                        updateDraft(
                          (prev) => ({
                            ...prev,
                            coach: {
                              ...prev.coach,
                              strictness: e.target.value as AppSettings["coach"]["strictness"],
                            },
                          }),
                          true
                        )
                      }
                    >
                      <option value="encouraging">Encouraging</option>
                      <option value="balanced">Balanced</option>
                      <option value="conservatory">Conservatory</option>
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
                        updateDraft(
                          (prev) => ({
                            ...prev,
                            coach: {
                              ...prev.coach,
                              tone: e.target.value as AppSettings["coach"]["tone"],
                            },
                          }),
                          true
                        )
                      }
                    >
                      <option value="supportive">Supportive</option>
                      <option value="direct">Concise &amp; Direct</option>
                      <option value="technical">Technical</option>
                    </select>
                  </div>
                </div>

                <div className="field-group">
                  <label className="field-label" htmlFor="practice-notes">
                    Practice Notes
                  </label>
                  <textarea
                    id="practice-notes"
                    className="textarea"
                    rows={2}
                    value={draft.coach.globalPracticeNotes}
                    onChange={(e) =>
                      updateDraft((prev) => ({
                        ...prev,
                        coach: { ...prev.coach, globalPracticeNotes: e.target.value },
                      }))
                    }
                    placeholder="Optional instrument or focus context..."
                  />
                </div>

                <div className="field-group">
                  <label className="field-label">Microphone</label>
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    <label style={{ display: "flex", alignItems: "center", gap: 9, fontSize: 13 }}>
                      <input
                        type="checkbox"
                        checked={draft.audio.disableAgc}
                        onChange={(e) =>
                          updateDraft(
                            (prev) => ({
                              ...prev,
                              audio: { ...prev.audio, disableAgc: e.target.checked },
                            }),
                            true
                          )
                        }
                      />
                      <span>Disable Auto-Gain Control</span>
                    </label>
                    <label style={{ display: "flex", alignItems: "center", gap: 9, fontSize: 13 }}>
                      <input
                        type="checkbox"
                        checked={draft.audio.disableNoiseSuppression}
                        onChange={(e) =>
                          updateDraft(
                            (prev) => ({
                              ...prev,
                              audio: { ...prev.audio, disableNoiseSuppression: e.target.checked },
                            }),
                            true
                          )
                        }
                      />
                      <span>Disable Noise Suppression</span>
                    </label>
                    <label style={{ display: "flex", alignItems: "center", gap: 9, fontSize: 13 }}>
                      <input
                        type="checkbox"
                        checked={draft.audio.disableEchoCancellation}
                        onChange={(e) =>
                          updateDraft(
                            (prev) => ({
                              ...prev,
                              audio: { ...prev.audio, disableEchoCancellation: e.target.checked },
                            }),
                            true
                          )
                        }
                      />
                      <span>Disable Echo Cancellation</span>
                    </label>
                  </div>
                </div>

                <div className="field-group">
                  <label className="field-label" htmlFor="metro-vol">
                    Metronome Volume ({Math.round(draft.audio.metronomeVolume * 100)}%)
                  </label>
                  <input
                    id="metro-vol"
                    type="range"
                    min={0}
                    max={1}
                    step={0.05}
                    value={draft.audio.metronomeVolume}
                    onChange={(e) =>
                      updateDraft(
                        (prev) => ({
                          ...prev,
                          audio: { ...prev.audio, metronomeVolume: Number(e.target.value) },
                        }),
                        true
                      )
                    }
                  />
                </div>
              </>
            )}

            {tab === "shortcuts" && (
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {SHORTCUT_ITEMS.map((item) => (
                  <div
                    key={item.label}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 12,
                      padding: "7px 10px",
                      borderRadius: "var(--radius-sm)",
                      background: "var(--bg-canvas)",
                      border: "1px solid var(--border-hairline)",
                    }}
                  >
                    <span style={{ fontSize: 13 }}>{item.label}</span>
                    <div style={{ display: "inline-flex", gap: 4, flexShrink: 0 }}>
                      {item.keys.map((k) => (
                        <kbd key={k} className="kbd-key mono">
                          {k}
                        </kbd>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
