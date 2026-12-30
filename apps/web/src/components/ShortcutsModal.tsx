import { Keyboard, X } from "lucide-react";

interface ShortcutsModalProps {
  open: boolean;
  onClose: () => void;
}

const SHORTCUT_ITEMS: Array<{ keys: string[]; label: string; scope: string }> = [
  { keys: ["Space"], label: "Play / Pause Concert Grand or Take audio", scope: "Sheet & Practice" },
  { keys: ["F"], label: "Toggle Full-Screen Sheet Reading", scope: "Sheet & Practice" },
  { keys: ["J"], label: "Seek backward 2 seconds", scope: "Sheet & Practice" },
  { keys: ["L"], label: "Seek forward 2 seconds", scope: "Sheet & Practice" },
  { keys: ["A"], label: "Switch audio transport to A · My Take", scope: "Practice" },
  { keys: ["B"], label: "Switch audio transport to B · Concert Grand", scope: "Practice" },
  { keys: ["1"], label: "Open Sheets Vault", scope: "Global" },
  { keys: ["2"], label: "Open Import Music", scope: "Global" },
  { keys: ["3"], label: "Open Score View", scope: "Global" },
  { keys: ["4"], label: "Open Practice & Rate Audio", scope: "Global" },
  { keys: ["Ctrl", "I"], label: "Toggle AI Sheet Assistant Side Panel (or Cmd+I)", scope: "Global" },
  { keys: ["?"], label: "Toggle Keyboard Shortcuts", scope: "Global" },
  { keys: ["Esc"], label: "Close full-screen, dialog, or AI panel", scope: "Global" },
];

export function ShortcutsModal({ open, onClose }: ShortcutsModalProps) {
  if (!open) return null;

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Keyboard Shortcuts"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-card" style={{ width: "min(560px, 100%)" }}>
        <div className="modal-header">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Keyboard size={17} />
            <h2 style={{ margin: 0, fontFamily: "var(--font-serif)", fontSize: 22, fontWeight: 400 }}>
              Keyboard Shortcuts
            </h2>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-icon"
            onClick={onClose}
            aria-label="Close shortcuts dialog"
          >
            <X size={16} />
          </button>
        </div>

        <div className="modal-content" style={{ padding: "16px 20px", gap: 8 }}>
          <p style={{ margin: "0 0 6px", fontSize: 12.5, color: "var(--ink-secondary)" }}>
            Shortcuts pause automatically while typing inside inputs, search boxes, or dialogs.
          </p>
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {SHORTCUT_ITEMS.map((item) => (
              <div
                key={item.label}
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 12,
                  padding: "8px 10px",
                  borderRadius: "var(--radius-sm)",
                  background: "var(--bg-canvas)",
                  border: "1px solid var(--border-hairline)",
                }}
              >
                <div style={{ fontSize: 13 }}>
                  <span>{item.label}</span>
                  <span
                    className="badge"
                    style={{ marginLeft: 8, fontSize: 10.5 }}
                  >
                    {item.scope}
                  </span>
                </div>
                <div style={{ display: "inline-flex", gap: 4 }}>
                  {item.keys.map((k) => (
                    <kbd key={k} className="kbd-key mono">
                      {k}
                    </kbd>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
