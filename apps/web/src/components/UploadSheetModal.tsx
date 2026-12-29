import { useEffect, useState } from "react";
import { Camera, CheckCircle2, FileUp, Loader2, Sparkles, Upload, X } from "lucide-react";
import {
  GENRE_PROFILES,
  requestByokVisionMarkings,
  type AppSettings,
  type GenreProfile,
} from "@musix/music-core";
import { createEditionOverlay, omrImportSheet, type OmrImportResponse } from "../api/client";

interface UploadSheetModalProps {
  settings: AppSettings;
  byokConfigured: boolean;
  onUpload: (params: {
    file: File;
    title: string;
    composer: string;
    editionLabel: string;
    genreProfile: GenreProfile;
  }) => Promise<void>;
  onOmrComplete: (workId: string, editionId: string) => Promise<void>;
  onClose: () => void;
}

export function UploadSheetModal({
  settings,
  byokConfigured,
  onUpload,
  onOmrComplete,
  onClose,
}: UploadSheetModalProps) {
  const [mode, setMode] = useState<"digital" | "omr">("digital");
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [composer, setComposer] = useState("");
  const [editionLabel, setEditionLabel] = useState("My Practice Edition");
  const [genreProfile, setGenreProfile] = useState<GenreProfile>("classical");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Hybrid OMR stage result
  const [omrResult, setOmrResult] = useState<OmrImportResponse | null>(null);
  const [runningVision, setRunningVision] = useState(false);
  const [visionStatus, setVisionStatus] = useState<string | null>(null);

  const handleSafeClose = async () => {
    if (omrResult) {
      await onOmrComplete(omrResult.work.id, omrResult.edition.id);
    }
    onClose();
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") void handleSafeClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [omrResult]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!file) {
      setError(
        mode === "digital"
          ? "Please select a MusicXML (.musicxml, .xml, .mxl) or MIDI (.mid) file."
          : "Please select a sheet music PDF (.pdf) or photo (.png, .jpg, .webp)."
      );
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      if (mode === "digital") {
        await onUpload({ file, title, composer, editionLabel, genreProfile });
        onClose();
      } else {
        const res = await omrImportSheet({
          file,
          title,
          composer,
          editionLabel: editionLabel === "My Practice Edition" ? "OMR Clean Re-Engraving" : editionLabel,
          genreProfile,
        });
        setOmrResult(res);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Import failed.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleVisionEnrich = async () => {
    if (!omrResult) return;
    setRunningVision(true);
    setVisionStatus(null);
    try {
      const res = await requestByokVisionMarkings(omrResult.omr.previewImageBase64, settings);
      if (res.error) {
        setVisionStatus(res.error);
      } else if (res.items.length === 0) {
        setVisionStatus("Vision pass completed: no additional markings found on page 1.");
      } else {
        await createEditionOverlay(omrResult.edition.id, {
          layerType: "reference_dynamics",
          name: "Vision Expressive Markings",
          source: settings.ai.visionModel || settings.ai.coachModel || "byok_vision",
          items: res.items.map((item) => ({
            ...item,
            status: "proposed",
          })),
        });
        setVisionStatus(`Added ${res.items.length} proposed markings as an overlay layer.`);
      }
    } catch (err) {
      setVisionStatus(err instanceof Error ? err.message : "Failed to save Vision overlay.");
    } finally {
      setRunningVision(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Import Sheet Music"
      onClick={(e) => {
        if (e.target === e.currentTarget) void handleSafeClose();
      }}
    >
      <div className="modal-card" style={{ width: "min(580px, 100%)" }}>
        <div className="modal-header">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            {mode === "digital" ? <FileUp size={18} /> : <Camera size={18} />}
            <h2 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>Import & Re-Engrave Sheet</h2>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            onClick={() => void handleSafeClose()}
            aria-label="Close upload dialog"
          >
            <X size={16} />
          </button>
        </div>

        <div className="modal-content">
          {!omrResult && (
            <div className="nav-segmented" style={{ width: "100%" }}>
              <button
                type="button"
                className={`nav-seg-btn ${mode === "digital" ? "active" : ""}`}
                style={{ flex: 1, justifyContent: "center" }}
                onClick={() => {
                  setMode("digital");
                  setFile(null);
                  setError(null);
                }}
              >
                <FileUp size={14} />
                MusicXML / MIDI
              </button>
              <button
                type="button"
                className={`nav-seg-btn ${mode === "omr" ? "active" : ""}`}
                style={{ flex: 1, justifyContent: "center" }}
                onClick={() => {
                  setMode("omr");
                  setFile(null);
                  setError(null);
                }}
              >
                <Camera size={14} />
                PDF / Photo OMR
              </button>
            </div>
          )}

          {error && <div className="alert-banner error">{error}</div>}

          {omrResult ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="alert-banner info">
                <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <CheckCircle2 size={15} />
                  Clean vector score engraved · {omrResult.omr.stavesDetected} staves ·{" "}
                  {omrResult.omr.notesExtracted} notes ({Math.round(omrResult.omr.confidenceScore)}%
                  confidence)
                </span>
              </div>

              <div className="omr-preview-grid">
                <img
                  src={`data:image/jpeg;base64,${omrResult.omr.previewImageBase64}`}
                  alt="Scanned sheet preview"
                  style={{
                    width: "100%",
                    borderRadius: "var(--radius-sm)",
                    border: "1px solid var(--border-hairline)",
                  }}
                />
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <div style={{ fontWeight: 600, fontSize: 14 }}>{omrResult.work.title}</div>
                  <div style={{ fontSize: 12.5, color: "var(--ink-secondary)" }}>
                    {omrResult.omr.diagnostics.join(" ")}
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 4 }}>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={handleVisionEnrich}
                      disabled={runningVision || !byokConfigured}
                      title={
                        byokConfigured
                          ? "Run BYOK Vision LLM to detect dynamics, Ped., and expression marks"
                          : "Configure an AI API key in Settings to enable Vision enrichment"
                      }
                    >
                      {runningVision ? (
                        <Loader2 size={13} className="spin" />
                      ) : (
                        <Sparkles size={13} />
                      )}
                      {runningVision
                        ? "Reading Markings..."
                        : byokConfigured
                        ? "Enrich Markings (Vision AI)"
                        : "Connect AI Key for Vision Pass"}
                    </button>
                  </div>
                  {visionStatus && (
                    <div style={{ fontSize: 12, color: "var(--ink-secondary)" }}>{visionStatus}</div>
                  )}
                </div>
              </div>

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => void handleSafeClose()}
                >
                  Open in Practice Studio
                </button>
              </div>
            </div>
          ) : (
            <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="field-group">
                <label className="field-label" htmlFor="sheet-file-input">
                  {mode === "digital"
                    ? "Score File (.musicxml, .xml, .mxl, .mid)"
                    : "Sheet Scan or Photo (.pdf, .png, .jpg, .webp)"}
                </label>
                <input
                  id="sheet-file-input"
                  type="file"
                  className="input"
                  accept={
                    mode === "digital"
                      ? ".musicxml,.xml,.mxl,.mid,.midi"
                      : ".pdf,.png,.jpg,.jpeg,.webp"
                  }
                  onChange={(e) => {
                    const f = e.target.files?.[0] ?? null;
                    setFile(f);
                    if (f && !title) {
                      setTitle(f.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " "));
                    }
                  }}
                />
                <span className="field-hint">
                  {mode === "digital"
                    ? "Normalized to canonical MusicXML, checked with Static QA, and grouped by melodic contour."
                    : "Auto-deskews camera tilt, removes uneven shadows, detects grand staves & noteheads, and re-engraves clean vector MusicXML."}
                </span>
              </div>

              <div className="form-grid-2">
                <div className="field-group">
                  <label className="field-label" htmlFor="sheet-title-input">
                    Piece Title (Optional)
                  </label>
                  <input
                    id="sheet-title-input"
                    className="input"
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                    placeholder="Auto-read from score"
                  />
                </div>
                <div className="field-group">
                  <label className="field-label" htmlFor="sheet-composer-input">
                    Composer (Optional)
                  </label>
                  <input
                    id="sheet-composer-input"
                    className="input"
                    value={composer}
                    onChange={(e) => setComposer(e.target.value)}
                    placeholder="Auto-read from score"
                  />
                </div>
              </div>

              <div className="form-grid-2">
                <div className="field-group">
                  <label className="field-label" htmlFor="sheet-edition-input">
                    Edition Label
                  </label>
                  <input
                    id="sheet-edition-input"
                    className="input"
                    value={editionLabel}
                    onChange={(e) => setEditionLabel(e.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label className="field-label" htmlFor="sheet-genre-select">
                    Genre Evaluation Profile
                  </label>
                  <select
                    id="sheet-genre-select"
                    className="select"
                    value={genreProfile}
                    onChange={(e) => setGenreProfile(e.target.value as GenreProfile)}
                  >
                    {GENRE_PROFILES.map((g) => (
                      <option key={g.id} value={g.id}>
                        {g.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 4 }}>
                <button type="button" className="btn" onClick={onClose}>
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary" disabled={submitting}>
                  {submitting ? <Loader2 size={14} className="spin" /> : <Upload size={14} />}
                  {submitting
                    ? mode === "omr"
                      ? "Re-Engraving Scan..."
                      : "Importing..."
                    : mode === "omr"
                    ? "Run OMR Re-Engraving"
                    : "Import & Run QA"}
                </button>
              </div>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
