import { categoryLabel, genreProfileLabel, inputSourceLabel, type AnalysisReport } from "@musix/music-core";

export function isEditableTarget(target: EventTarget | null): boolean {
  if (!target || !(target instanceof HTMLElement)) return false;
  const tag = target.tagName.toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select") return true;
  return Boolean(target.isContentEditable);
}

export function sanitizeReportFilename(title: string, ext: "md" | "json"): string {
  const base = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
  return `${base || "musix-practice"}-report.${ext}`;
}

export function formatReportAsMarkdown(report: AnalysisReport): string {
  const lines: string[] = [
    `# Musix Practice Report — ${report.workTitle}`,
    "",
    `- **Analyzed**: ${report.analyzedAt}`,
    `- **Genre Profile**: ${genreProfileLabel(report.genreProfile)}`,
    `- **Input Source**: ${inputSourceLabel(report.inputSource)} (Device-Invariant Relative Normalization)`,
    `- **Aligned Measures**: m.${report.alignedMeasureStart}–${report.alignedMeasureEnd} of ${report.totalScoreMeasures}`,
    `- **Duration**: ${report.durationSec.toFixed(1)}s`,
    "",
    `## Overall Musical Score: ${Math.round(report.scores.overall)} / 100`,
    "",
    "| Dimension | Score |",
    "| --- | ---: |",
    `| Pitch & Voices | ${Math.round(report.scores.pitch)} |`,
    `| Rhythm & Tempo | ${Math.round(report.scores.rhythm)} |`,
    `| Dynamics (Relative) | ${Math.round(report.scores.dynamics)} |`,
    `| Sustain Pedal | ${Math.round(report.scores.pedal)} |`,
    `| Articulation | ${Math.round(report.scores.articulation)} |`,
    `| Melody Voicing | ${Math.round(report.scores.voicing)} |`,
    "",
    "## Key Musical Metrics",
    "",
    `- **Tempo**: ${report.tempoStats.medianBpm} BPM median (target ${report.tempoStats.targetBpm} BPM, stability ${report.tempoStats.stabilityPct}%, hand asynchrony ${report.tempoStats.handAsynchronyMs} ms)`,
    `- **Dynamics**: ${Math.round(report.dynamicsStats.dynamicRangeSpread * 100)}% internal spread, ${report.dynamicsStats.contrastCompliancePct}% contrast compliance, ${report.dynamicsStats.voicingSeparationDb.toFixed(1)} dB melody voicing separation`,
    `- **Sustain Pedal**: ${report.pedalStats.detectedEvents} detected event(s), ${report.pedalStats.syncopatedCleanEvents} clean syncopated changes, ${report.pedalStats.blurEvents} harmonic blur(s), ${report.pedalStats.dryGapEvents} dry gap(s)`,
    "",
    "## Coach Summary",
    "",
    report.coach.summary,
    "",
  ];

  if (report.coach.strengths.length > 0) {
    lines.push("### Strengths", "");
    for (const s of report.coach.strengths) {
      lines.push(`- ${s}`);
    }
    lines.push("");
  }

  if (report.coach.priorityFixes.length > 0) {
    lines.push("### Priority Fixes", "");
    for (const fix of report.coach.priorityFixes) {
      lines.push(
        `- **${fix.measureRange} (${categoryLabel(fix.category)})**: ${fix.issue} — *Practice:* ${fix.howToPractice}`
      );
    }
    lines.push("");
  }

  if (report.coach.drills.length > 0) {
    lines.push("### Targeted Practice Drills", "");
    for (const drill of report.coach.drills) {
      lines.push(`- **${drill.title}** (${drill.measureRange}, target ${drill.targetBpm} BPM)`);
      for (const step of drill.steps) {
        lines.push(`  - ${step}`);
      }
    }
    lines.push("");
  }

  if (report.issues.length > 0) {
    lines.push("## Pinpointed Bar-by-Bar Issues", "");
    for (const iss of report.issues) {
      lines.push(
        `- **m.${iss.measure}** [${iss.severity.toUpperCase()} · ${categoryLabel(iss.category)}] **${iss.title}**: ${iss.detail}`
      );
    }
    lines.push("");
  }

  return lines.join("\n");
}

export function triggerTextDownload(content: string, filename: string, mimeType: string): void {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
