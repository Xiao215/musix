import { useEffect, useMemo, useRef, useState } from "react";
import { Check, Pencil, Plus, Trash2, X } from "lucide-react";
import type { SheetTag, WorkWithEditions } from "@musix/music-core";
import {
  createTagApi,
  deleteTagApi,
  patchTagApi,
  patchWorkTags,
} from "../api/client";
import { TAG_HUES, pickNextTagHue, tagChipStyle } from "../utils/tagColors";

interface TagPickerProps {
  work: WorkWithEditions;
  allTags: SheetTag[];
  onWorkAndTagsUpdated: (work: WorkWithEditions, tags: SheetTag[]) => void;
  onTagsOnlyUpdated: (tags: SheetTag[]) => void;
  onTagFilterClick?: (tagId: string) => void;
}

export function TagPicker({
  work,
  allTags,
  onWorkAndTagsUpdated,
  onTagsOnlyUpdated,
  onTagFilterClick,
}: TagPickerProps) {
  const [open, setOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [chosenHue, setChosenHue] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [editingTagId, setEditingTagId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editHue, setEditHue] = useState<number>(212);
  const [error, setError] = useState<string | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  const workTags = work.tags ?? [];
  const workTagIds = useMemo(() => new Set(workTags.map((t) => t.id)), [workTags]);
  const usedHues = useMemo(() => allTags.map((t) => t.hue), [allTags]);
  const previewHue = chosenHue ?? pickNextTagHue(newName.trim() || "tag", usedHues);

  useEffect(() => {
    if (!open) return;
    const onDocClick = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
        setEditingTagId(null);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        setEditingTagId(null);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const handleToggleTag = async (tag: SheetTag) => {
    setError(null);
    setBusy(true);
    try {
      const hasIt = workTagIds.has(tag.id);
      const res = await patchWorkTags(
        work.id,
        hasIt ? { remove: [tag.id] } : { add: [tag.id] }
      );
      onWorkAndTagsUpdated(res.work, res.tags);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update tag.");
    } finally {
      setBusy(false);
    }
  };

  const handleCreateAndAttach = async () => {
    const clean = newName.trim();
    if (!clean) return;
    setError(null);
    setBusy(true);
    try {
      const created = await createTagApi({ name: clean, hue: previewHue });
      const res = await patchWorkTags(work.id, { add: [created.tag.id] });
      onWorkAndTagsUpdated(res.work, res.tags);
      setNewName("");
      setChosenHue(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create tag.");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveTagEdit = async () => {
    if (!editingTagId || !editName.trim()) return;
    setError(null);
    setBusy(true);
    try {
      const res = await patchTagApi(editingTagId, { name: editName.trim(), hue: editHue });
      onTagsOnlyUpdated(res.tags);
      setEditingTagId(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not rename tag.");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteTag = async (tagId: string) => {
    setError(null);
    setBusy(true);
    try {
      const res = await deleteTagApi(tagId);
      onTagsOnlyUpdated(res.tags);
      setEditingTagId(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not delete tag.");
    } finally {
      setBusy(false);
    }
  };

  const filteredTags = useMemo(() => {
    const q = newName.trim().toLowerCase();
    if (!q) return allTags;
    return allTags.filter((t) => t.name.toLowerCase().includes(q));
  }, [allTags, newName]);

  const exactExists = allTags.some((t) => t.name.toLowerCase() === newName.trim().toLowerCase());

  return (
    <div ref={wrapRef} className="piece-tags-wrap">
      <div className="piece-tags-row">
        {workTags.map((t) => (
          <button
            key={t.id}
            type="button"
            className="tag-chip tag-chip-sm"
            style={tagChipStyle(t.hue, false)}
            onClick={() => (onTagFilterClick ? onTagFilterClick(t.id) : setOpen(true))}
            title={`Filter sheets by "${t.name}"`}
          >
            {t.name}
          </button>
        ))}

        <button
          type="button"
          className={`tag-add-btn ${open ? "open" : ""}`}
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          title="Add or edit tags"
        >
          <Plus size={11.5} />
          {workTags.length === 0 ? "Add tag" : "Tag"}
        </button>
      </div>

      {open && (
        <div className="tag-picker-popover" role="dialog" aria-label="Edit sheet tags">
          <div className="tag-picker-head">
            <span className="section-label">Sheet Tags</span>
            <button
              type="button"
              className="btn btn-ghost btn-icon"
              style={{ width: 24, height: 24, padding: 3 }}
              onClick={() => {
                setOpen(false);
                setEditingTagId(null);
              }}
              aria-label="Close tag picker"
            >
              <X size={13} />
            </button>
          </div>

          <div className="tag-picker-input-row">
            <input
              type="text"
              className="input"
              style={{ padding: "5px 9px", fontSize: 12.5 }}
              maxLength={30}
              placeholder="Find or create a tag (e.g. Romantic, Late Night)..."
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && newName.trim() && !exactExists) {
                  e.preventDefault();
                  void handleCreateAndAttach();
                }
              }}
            />
          </div>

          {newName.trim() && !exactExists && (
            <div className="tag-create-box">
              <div className="tag-hue-row" aria-label="Tag color">
                {TAG_HUES.map((h) => (
                  <button
                    key={h}
                    type="button"
                    className={`tag-hue-swatch ${previewHue === h ? "active" : ""}`}
                    style={{ background: `hsl(${h}, 60%, 45%)` }}
                    onClick={() => setChosenHue(h)}
                    aria-label={`Color hue ${h}`}
                  />
                ))}
              </div>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={busy}
                onClick={() => void handleCreateAndAttach()}
                style={{ alignSelf: "flex-start" }}
              >
                <Plus size={12.5} />
                Create &ldquo;{newName.trim()}&rdquo;
              </button>
            </div>
          )}

          {error && <div style={{ fontSize: 11.5, color: "var(--tone-bad)" }}>{error}</div>}

          {editingTagId ? (
            <div className="tag-edit-box">
              <div className="section-label">Edit Tag</div>
              <input
                type="text"
                className="input"
                style={{ padding: "5px 9px", fontSize: 12.5 }}
                maxLength={30}
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void handleSaveTagEdit();
                  }
                }}
              />
              <div className="tag-hue-row">
                {TAG_HUES.map((h) => (
                  <button
                    key={h}
                    type="button"
                    className={`tag-hue-swatch ${editHue === h ? "active" : ""}`}
                    style={{ background: `hsl(${h}, 60%, 45%)` }}
                    onClick={() => setEditHue(h)}
                    aria-label={`Edit color hue ${h}`}
                  />
                ))}
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 6 }}>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  style={{ color: "var(--tone-bad)" }}
                  disabled={busy}
                  onClick={() => void handleDeleteTag(editingTagId)}
                >
                  <Trash2 size={12} />
                  Delete
                </button>
                <div style={{ display: "inline-flex", gap: 6 }}>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    onClick={() => setEditingTagId(null)}
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    disabled={busy || !editName.trim()}
                    onClick={() => void handleSaveTagEdit()}
                  >
                    Save
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <div className="tag-picker-chips">
              {filteredTags.length === 0 ? (
                <span style={{ fontSize: 12, color: "var(--ink-muted)" }}>
                  No tags yet — type a name above or ask AI to tag your sheets.
                </span>
              ) : (
                filteredTags.map((tag) => {
                  const picked = workTagIds.has(tag.id);
                  return (
                    <div key={tag.id} className="tag-picker-chip-item">
                      <button
                        type="button"
                        className="tag-chip"
                        style={tagChipStyle(tag.hue, picked)}
                        disabled={busy}
                        onClick={() => void handleToggleTag(tag)}
                      >
                        {picked && <Check size={11} strokeWidth={2.5} />}
                        {tag.name}
                      </button>
                      <button
                        type="button"
                        className="tag-edit-icon-btn"
                        aria-label={`Rename or recolor ${tag.name}`}
                        title="Rename or recolor"
                        onClick={() => {
                          setEditingTagId(tag.id);
                          setEditName(tag.name);
                          setEditHue(tag.hue);
                        }}
                      >
                        <Pencil size={10.5} />
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
