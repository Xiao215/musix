import { useEffect, useState } from "react";
import { FileUp, Loader2, Upload, X } from "lucide-react";
import { GENRE_PROFILES, type GenreProfile } from "@musix/music-core";

interface UploadSheetModalProps {
  onUpload: (params: {
    file: File;
    title: string;
    composer: string;
    editionLabel: string;
    genreProfile: GenreProfile;
  }) => Promise<void>;
  onClose: () => void;
}

export function UploadSheetModal({ onUpload, onClose }: UploadSheetModalProps) {
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [composer, setComposer] = useState("");
  const [editionLabel, setEditionLabel] = useState("My Practice Edition");
  const [genreProfile, setGenreProfile] = useState<GenreProfile>("classical");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!file) {
      setError("Please select a MusicXML (.musicxml, .xml, .mxl) or MIDI (.mid) file.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await onUpload({ file, title, composer, editionLabel, genreProfile });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Upload Sheet Music"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-card" style={{ width: "min(520px, 100%)" }}>
        <div className="modal-header">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <FileUp size={18} />
            <h2 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>Import Sheet Music</h2>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            onClick={onClose}
            aria-label="Close upload dialog"
          >
            <X size={16} />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="modal-content">
          {error && <div className="alert-banner error">{error}</div>}

          <div className="field-group">
            <label className="field-label" htmlFor="sheet-file-input">
              Score File (.musicxml, .xml, .mxl, .mid)
            </label>
            <input
              id="sheet-file-input"
              type="file"
              className="input"
              accept=".musicxml,.xml,.mxl,.mid,.midi"
              onChange={(e) => {
                const f = e.target.files?.[0] ?? null;
                setFile(f);
                if (f && !title) {
                  setTitle(f.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " "));
                }
              }}
            />
            <span className="field-hint">
              Automatically normalized to vector MusicXML, checked with Static QA, and grouped by
              melodic contour into your Work/Edition tree.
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

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 6 }}>
            <button type="button" className="btn" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={submitting}>
              {submitting ? <Loader2 size={14} className="spin" /> : <Upload size={14} />}
              {submitting ? "Importing..." : "Import & Run QA"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
