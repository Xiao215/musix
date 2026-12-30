import { useMemo, useState } from "react";
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Download,
  Loader2,
  Music2,
  Sparkles,
  Target,
} from "lucide-react";
import {
  categoryLabel,
  scoreTierLabel,
  scoreTone,
  type AnalysisReport,
  type IssueCategory,
} from "@musix/music-core";
import {
  formatReportAsMarkdown,
  sanitizeReportFilename,
  triggerTextDownload,
} from "../utils/exportReport";

interface AnalysisInspectorProps {
  report: AnalysisReport | null;
  selectedMeasure: number | null;
  onJumpToMeasure: (measure: number, timeSec?: number) => void;
  onRunByokCoach: () => void;
  coachingLoading: boolean;
  coachingError: string | null;
  byokConfigured: boolean;
  analyzing?: boolean;
  onTrySampleTake?: () => void;
  onOpenSettings: () => void;
}

const FILTER_TABS: Array<{ id: "all" | IssueCategory; label: string }> = [
  { id: "all", label: "All" },
  { id: "pitch", label: "Pitch" },
  { id: "rhythm", label: "Rhythm" },
  { id: "dynamics", label: "Dynamics" },
  { id: "pedal", label: "Pedal" },
  { id: "articulation", label: "Articulation" },
  { id: "voicing", label: "Voicing" },
];

export function AnalysisInspector({
  report,
  selectedMeasure,
  onJumpToMeasure,
  onRunByokCoach,
  coachingLoading,
  coachingError,
  byokConfigured,
  analyzing = false,
  onTrySampleTake,
  onOpenSettings,
}: AnalysisInspectorProps) {
  const [categoryFilter, setCategoryFilter] = useState<"all" | IssueCategory>("all");

  const filteredIssues = useMemo(() => {
    if (!report) return [];
    return report.issues.filter((iss) => {
      if (selectedMeasure !== null && iss.measure !== selectedMeasure) return false;
      if (categoryFilter !== "all" && iss.category !== categoryFilter) return false;
      return true;
    });
  }, [report, selectedMeasure, categoryFilter]);

  if (!report) {
    return (
      <aside className="rail-right" aria-label="Performance Analysis Inspector">
        <div className="empty-state" style={{ marginTop: 28 }}>
          <Music2 size={28} strokeWidth={1.6} />
          <div style={{ fontWeight: 600, color: "var(--ink-primary)" }}>
            Ready for Your First Take
          </div>
          <p style={{ margin: 0, fontSize: 13, maxWidth: 260 }}>
            Record with your microphone, connect a MIDI piano, or upload an audio recording to
            inspect pitch accuracy, rhythm, dynamics, sustain pedaling, and voicing.
          </p>
          {onTrySampleTake && (
            <button
              type="button"
              className="btn btn-sm"
              style={{ marginTop: 8 }}
              disabled={analyzing}
              onClick={onTrySampleTake}
            >
              {analyzing ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
              {analyzing ? "Analyzing..." : "Try a Sample Take"}
            </button>
          )}
        </div>
      </aside>
    );
  }

  const overallTone = scoreTone(report.scores.overall);
  const axes: Array<{ key: keyof AnalysisReport["scores"]; label: string }> = [
    { key: "pitch", label: "Pitch & Voices" },
    { key: "rhythm", label: "Rhythm & Tempo" },
    { key: "dynamics", label: "Dynamics (Relative)" },
    { key: "pedal", label: "Sustain Pedal" },
    { key: "articulation", label: "Articulation" },
    { key: "voicing", label: "Melody Voicing" },
  ];

  const parseFirstMeasure = (rangeText: string): number | null => {
    const match = rangeText.match(/\d+/);
    return match ? Number(match[0]) : null;
  };

  return (
    <aside className="rail-right" aria-label="Performance Analysis Inspector">
      {/* Hero Score */}
      <div className="score-hero">
        <div>
          <p className="section-label">Musical Performance</p>
          <div style={{ display: "flex", alignItems: "baseline", gap: 6, marginTop: 4 }}>
            <span className="score-big">{Math.round(report.scores.overall)}</span>
            <span style={{ color: "var(--ink-muted)", fontSize: 13 }}>/ 100</span>
          </div>
        </div>
        <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 5 }}>
          <span className={`score-tier tone-${overallTone}`}>
            {scoreTierLabel(report.scores.overall)}
          </span>
          <span className="mono" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
            m.{report.alignedMeasureStart}–{report.alignedMeasureEnd} · {report.tempoStats.medianBpm}{" "}
            BPM
          </span>
        </div>
      </div>

      {/* 6-Axis Breakdown */}
      <div className="axis-list">
        {axes.map(({ key, label }) => {
          const val = report.scores[key];
          const tone = scoreTone(val);
          return (
            <div key={key} className="axis-row">
              <div className="axis-head">
                <span style={{ color: "var(--ink-secondary)" }}>{label}</span>
                <span className="mono" style={{ fontWeight: 600 }}>
                  {Math.round(val)}
                </span>
              </div>
              <div className="axis-bar-track">
                <div className={`axis-bar-fill tone-${tone}`} style={{ width: `${val}%` }} />
              </div>
            </div>
          );
        })}
      </div>

      {/* Dynamics & Pedal Telemetry */}
      <div className="stat-pair-grid">
        <div className="stat-tile">
          <div className="stat-tile-label">Dynamic Contrast</div>
          <div className="stat-tile-value">
            {Math.round(report.dynamicsStats.contrastCompliancePct)}%
          </div>
        </div>
        <div className="stat-tile">
          <div className="stat-tile-label">Pedal Blurs / Clean</div>
          <div className="stat-tile-value">
            {report.pedalStats.blurEvents} / {report.pedalStats.syncopatedCleanEvents}
          </div>
        </div>
        <div className="stat-tile">
          <div className="stat-tile-label">Hand Sync Offset</div>
          <div className="stat-tile-value">{report.tempoStats.handAsynchronyMs} ms</div>
        </div>
        <div className="stat-tile">
          <div className="stat-tile-label">Voicing Lead</div>
          <div className="stat-tile-value">
            {report.dynamicsStats.voicingSeparationDb >= 0 ? "+" : ""}
            {report.dynamicsStats.voicingSeparationDb} dB
          </div>
        </div>
      </div>

      {/* Grounded Piano Coach */}
      <div className="coach-block">
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
          }}
        >
          <span
            className="section-label"
            style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
          >
            <Sparkles size={13} />
            Piano Coach {report.coach.source === "byok_llm" ? `· ${report.coach.model}` : ""}
          </span>
          {byokConfigured ? (
            <button
              type="button"
              className="btn btn-sm"
              onClick={onRunByokCoach}
              disabled={coachingLoading}
            >
              {coachingLoading ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
              {coachingLoading ? "Thinking..." : "Enhance with AI"}
            </button>
          ) : (
            <button type="button" className="btn btn-ghost btn-sm" onClick={onOpenSettings}>
              Connect AI Key
            </button>
          )}
        </div>

        {coachingError && (
          <div className="alert-banner error" style={{ padding: "7px 10px", fontSize: 12 }}>
            {coachingError}
          </div>
        )}

        <p className="coach-summary">{report.coach.summary}</p>

        {report.coach.strengths.length > 0 && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            {report.coach.strengths.map((st, idx) => (
              <span key={idx} className="badge badge-good">
                <CheckCircle2 size={11} />
                {st}
              </span>
            ))}
          </div>
        )}

        {report.coach.priorityFixes.length > 0 && (
          <div className="priority-fix-list">
            <span className="section-label">Priority Fixes</span>
            {report.coach.priorityFixes.map((fix, idx) => {
              const targetM = parseFirstMeasure(fix.measureRange);
              const matchedBar = targetM
                ? report.measureBreakdown.find((mb) => mb.measure === targetM)
                : undefined;
              return (
                <button
                  key={idx}
                  type="button"
                  className="priority-fix-item"
                  onClick={() => {
                    if (targetM) onJumpToMeasure(targetM, matchedBar?.startSec);
                  }}
                >
                  <div className="issue-head">
                    <span className="mono">{fix.measureRange}</span>
                    <span className="badge">{categoryLabel(fix.category)}</span>
                  </div>
                  <div className="issue-detail" style={{ color: "var(--ink-primary)" }}>
                    {fix.issue}
                  </div>
                  <div className="issue-detail">{fix.howToPractice}</div>
                </button>
              );
            })}
          </div>
        )}

        {report.coach.drills[0] && (
          <div className="drill-box">
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 6,
                fontSize: 12.5,
                fontWeight: 600,
              }}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                <Target size={13} />
                {report.coach.drills[0].title}
              </span>
              <span className="mono" style={{ fontSize: 11.5, color: "var(--accent-brass)" }}>
                {report.coach.drills[0].targetBpm} BPM
              </span>
            </div>
            <ol className="drill-steps">
              {report.coach.drills[0].steps.map((step, i) => (
                <li key={i}>{step}</li>
              ))}
            </ol>
          </div>
        )}
      </div>

      {/* Pinpointed Issues */}
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <span
            className="section-label"
            style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
          >
            <Activity size={13} />
            Pinpointed Notes ({filteredIssues.length})
          </span>
          {selectedMeasure !== null && <span className="badge">m.{selectedMeasure} only</span>}
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
          {FILTER_TABS.map((tab) => (
            <button
              key={tab.id}
              type="button"
              className={`toggle-chip ${categoryFilter === tab.id ? "active" : ""}`}
              onClick={() => setCategoryFilter(tab.id)}
            >
              {tab.label}
            </button>
          ))}
        </div>

        {filteredIssues.length === 0 ? (
          <div style={{ fontSize: 12.5, color: "var(--ink-muted)", padding: "8px 0" }}>
            No flagged issues in this filter.
          </div>
        ) : (
          <div className="issue-list">
            {filteredIssues.slice(0, 14).map((iss) => (
              <button
                key={iss.id}
                type="button"
                className="issue-item"
                onClick={() => onJumpToMeasure(iss.measure, iss.timeSec)}
              >
                <div className="issue-head">
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                    <AlertCircle
                      size={13}
                      color={
                        iss.severity === "critical"
                          ? "var(--tone-bad)"
                          : iss.severity === "warning"
                          ? "var(--tone-warn)"
                          : "var(--ink-muted)"
                      }
                    />
                    {iss.title}
                  </span>
                  <span className="badge">{categoryLabel(iss.category)}</span>
                </div>
                <div className="issue-detail">{iss.detail}</div>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Export Report */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          paddingTop: 10,
          borderTop: "1px solid var(--border-hairline)",
        }}
      >
        <span className="section-label">Export Report</span>
        <div style={{ display: "inline-flex", gap: 6 }}>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() =>
              triggerTextDownload(
                formatReportAsMarkdown(report),
                sanitizeReportFilename(report.workTitle, "md"),
                "text/markdown;charset=utf-8"
              )
            }
          >
            <Download size={12} />
            Markdown
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() =>
              triggerTextDownload(
                JSON.stringify(report, null, 2),
                sanitizeReportFilename(report.workTitle, "json"),
                "application/json;charset=utf-8"
              )
            }
          >
            <Download size={12} />
            JSON
          </button>
        </div>
      </div>
    </aside>
  );
}
