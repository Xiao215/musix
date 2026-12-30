import type { CSSProperties } from "react";

// Curated 13-hue wheel for deterministic tag identity
export const TAG_HUES = [0, 22, 40, 58, 95, 140, 168, 192, 212, 235, 262, 290, 318] as const;

function hueGap(a: number, b: number): number {
  const d = Math.abs((((a - b) % 360) + 360) % 360);
  return Math.min(d, 360 - d);
}

function hueFromName(name: string): number {
  let h = 2166136261;
  const s = name.toLowerCase();
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return TAG_HUES[Math.abs(h) % TAG_HUES.length];
}

/** Pick the palette hue farthest from all existing tag hues, tie-broken deterministically by name. */
export function pickNextTagHue(name: string, inUse: readonly number[]): number {
  const own = hueFromName(name || "tag");
  if (inUse.length === 0) return own;
  const room = (c: number) => Math.min(...inUse.map((u) => hueGap(c, u)));
  let best: number = TAG_HUES[0];
  for (const candidate of TAG_HUES) {
    const more = room(candidate) - room(best);
    if (more > 0 || (more === 0 && hueGap(candidate, own) < hueGap(best, own))) {
      best = candidate;
    }
  }
  return best;
}

/**
 * Editorial two-state tag styling:
 * - Unselected: muted translucent tint + subtle hairline edge (restrained, never neon)
 * - Selected: crisp solid hue fill with white ink for instant scan contrast
 */
export function tagChipStyle(hue: number, picked: boolean): CSSProperties {
  const h = ((Math.round(hue) % 360) + 360) % 360;
  const isWarmLight = h >= 42 && h <= 110;
  if (picked) {
    const bgLight = isWarmLight ? 36 : 40;
    return {
      background: `hsl(${h}, 46%, ${bgLight}%)`,
      borderColor: `hsl(${h}, 50%, ${bgLight - 5}%)`,
      color: "#ffffff",
    };
  }
  const inkLight = isWarmLight ? 29 : 34;
  return {
    background: `hsla(${h}, 36%, 48%, 0.06)`,
    borderColor: `hsla(${h}, 34%, 44%, 0.24)`,
    color: `hsl(${h}, 42%, ${inkLight}%)`,
  };
}
