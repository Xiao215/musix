import { useMemo } from "react";

export interface TrendPoint {
  sessionId: string;
  editionId: string;
  workTitle: string;
  createdAt: string;
  overall: number;
  pitch: number;
  rhythm: number;
  dynamics: number;
  pedal: number;
}

interface ProgressTrendChartProps {
  points: TrendPoint[];
}

const SERIES: Array<{
  key: keyof Pick<TrendPoint, "overall" | "pitch" | "rhythm" | "dynamics" | "pedal">;
  label: string;
  color: string;
}> = [
  { key: "overall", label: "Overall", color: "#18181b" },
  { key: "pitch", label: "Pitch", color: "#15803d" },
  { key: "rhythm", label: "Rhythm", color: "#475569" },
  { key: "dynamics", label: "Dynamics", color: "#b45309" },
  { key: "pedal", label: "Pedal", color: "#0369a1" },
];

export function ProgressTrendChart({ points }: ProgressTrendChartProps) {
  const width = 760;
  const height = 224;
  const padL = 36;
  const padR = 18;
  const padT = 16;
  const padB = 28;

  const paths = useMemo(() => {
    if (points.length === 0) return {};
    const innerW = width - padL - padR;
    const innerH = height - padT - padB;
    const xAt = (idx: number) =>
      points.length === 1 ? padL + innerW / 2 : padL + (idx / (points.length - 1)) * innerW;
    const yAt = (val: number) =>
      padT + innerH - (Math.max(0, Math.min(100, val)) / 100) * innerH;

    const out: Record<
      string,
      { d: string; coords: Array<{ x: number; y: number; val: number; label: string }> }
    > = {};
    for (const s of SERIES) {
      const coords = points.map((p, idx) => ({
        x: xAt(idx),
        y: yAt(p[s.key]),
        val: Math.round(p[s.key]),
        label: `Take ${idx + 1} (${p.workTitle})`,
      }));
      const d = coords
        .map((c, i) => `${i === 0 ? "M" : "L"} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`)
        .join(" ");
      out[s.key] = { d, coords };
    }
    return out;
  }, [points]);

  if (points.length === 0) return null;

  // Decimate X-axis labels cleanly when there are many sessions so labels never collide
  const tickStep = Math.max(1, Math.ceil(points.length / 10));

  return (
    <div className="surface-panel" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 10,
        }}
      >
        <span className="section-label">Longitudinal Musical Progress</span>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 14, fontSize: 12 }}>
          {SERIES.map((s) => (
            <span
              key={s.key}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
                color: "var(--ink-secondary)",
              }}
            >
              <span
                style={{
                  width: 10,
                  height: 3,
                  borderRadius: 2,
                  background: s.color,
                  display: "inline-block",
                }}
              />
              {s.label}
            </span>
          ))}
        </div>
      </div>

      <div style={{ width: "100%", overflowX: "auto" }}>
        <svg
          viewBox={`0 0 ${width} ${height}`}
          style={{ width: "100%", minWidth: 460, height: "auto", display: "block" }}
          role="img"
          aria-label="Longitudinal practice score trend chart"
        >
          {[0, 25, 50, 75, 100].map((tick) => {
            const y = padT + (height - padT - padB) * (1 - tick / 100);
            return (
              <g key={tick}>
                <line
                  x1={padL}
                  x2={width - padR}
                  y1={y}
                  y2={y}
                  stroke="rgba(24,24,27,0.08)"
                  strokeWidth="1"
                />
                <text
                  x={padL - 8}
                  y={y + 4}
                  textAnchor="end"
                  fontSize="10"
                  fill="#71717a"
                  fontFamily="JetBrains Mono, monospace"
                >
                  {tick}
                </text>
              </g>
            );
          })}

          {SERIES.map((s) => {
            const entry = paths[s.key];
            if (!entry) return null;
            return (
              <g key={s.key}>
                {points.length > 1 && (
                  <path
                    d={entry.d}
                    fill="none"
                    stroke={s.color}
                    strokeWidth={s.key === "overall" ? 2.4 : 1.4}
                    strokeOpacity={s.key === "overall" ? 1 : 0.72}
                    strokeLinejoin="round"
                  />
                )}
                {entry.coords.map((c, idx) => (
                  <circle
                    key={idx}
                    cx={c.x}
                    cy={c.y}
                    r={s.key === "overall" ? 4 : 2.6}
                    fill={s.color}
                  >
                    <title>{`${s.label}: ${c.val}/100 — ${c.label}`}</title>
                  </circle>
                ))}
              </g>
            );
          })}

          {points.map((_p, idx) => {
            if (idx % tickStep !== 0 && idx !== points.length - 1) return null;
            const x =
              points.length === 1
                ? padL + (width - padL - padR) / 2
                : padL + (idx / (points.length - 1)) * (width - padL - padR);
            return (
              <text
                key={idx}
                x={x}
                y={height - 8}
                textAnchor="middle"
                fontSize="10"
                fill="#71717a"
                fontFamily="JetBrains Mono, monospace"
              >
                #{idx + 1}
              </text>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
