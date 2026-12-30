import type { CSSProperties } from "react";

// Faithful to selfmp3's curated 13-hue wheel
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
 * Two-shape tag chip styling (faithful to selfmp3's hollow vs filled contrast):
 * - Not picked: hollow (transparent fill, colored edge, readable ink in tag hue)
 * - Picked: filled hue with high-contrast text and subtle bright ring
 */
export function tagChipStyle(hue: number, picked: boolean): CSSProperties {
  const h = ((Math.round(hue) % 360) + 360) % 360;
  // Yellow/lime band (45..110) needs slightly deeper lightness for readable text on ivory paper
  const isWarmLight = h >= 42 && h <= 110;
  if (picked) {
    const bgLight = isWarmLight ? 38 : 42;
    return {
      background: `hsl(${h}, 60%, ${bgLight}%)`,
      borderColor: `hsl(${h}, 64%, ${bgLight - 6}%)`,
      color: "#ffffff",
    };
  }
  const inkLight = isWarmLight ? 31 : 36;
  return {
    background: "transparent",
    borderColor: `hsla(${h}, 54%, 44%, 0.45)`,
    color: `hsl(${h}, 58%, ${inkLight}%)`,
  };
}
