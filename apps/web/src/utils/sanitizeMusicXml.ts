/**
 * Clean MusicXML display artifacts before rendering in OSMD:
 *  1. Hidden playback-automation tempo hacks (<direction><words>45</words><sound tempo="45"/></direction>)
 *  2. Private-Use-Area SMuFL glyphs (e.g. "Leland Text" \uE000-\uF8FF) that browsers render as ☐ tofu boxes
 *  3. Explicit print-object="no" text words that OSMD still renders visibly
 *  4. Orphaned, reversed (stop-before-start), or unclosed <wedge> hairpins that otherwise stretch
 *     across dozens of measures as two parallel horizontal lines between every system
 */
const PUA_RE = /[\uE000-\uF8FF]/g;
const BARE_TEMPO_NUMBER_RE = /^\s*\d{2,3}\s*$/;

function pruneDirectionIfEmpty(dir: Element | null) {
  if (!dir) return;
  for (const dt of Array.from(dir.getElementsByTagName("direction-type"))) {
    if (dt.children.length === 0) {
      dt.parentNode?.removeChild(dt);
    }
  }
  if (dir.getElementsByTagName("direction-type").length === 0) {
    dir.parentNode?.removeChild(dir);
  }
}

export function sanitizeMusicXmlForDisplay(rawXml: string): string {
  if (!rawXml || typeof DOMParser === "undefined" || typeof XMLSerializer === "undefined") {
    return rawXml;
  }
  try {
    const doc = new DOMParser().parseFromString(rawXml, "application/xml");
    if (doc.querySelector("parsererror")) return rawXml;

    let mutated = false;
    const directions = Array.from(doc.getElementsByTagName("direction"));

    for (const dir of directions) {
      const hasSoundTempo = Array.from(dir.getElementsByTagName("sound")).some((s) =>
        s.hasAttribute("tempo")
      );
      const wordsList = Array.from(dir.getElementsByTagName("words"));
      let removedAnyWord = false;

      for (const w of wordsList) {
        const text = w.textContent ?? "";
        const hidden = w.getAttribute("print-object") === "no";
        const isTempoHack = hasSoundTempo && BARE_TEMPO_NUMBER_RE.test(text);
        const hasPua = PUA_RE.test(text);
        PUA_RE.lastIndex = 0;

        if (hidden || isTempoHack) {
          w.parentNode?.removeChild(w);
          removedAnyWord = true;
          mutated = true;
          continue;
        }

        if (hasPua) {
          const cleaned = text.replace(PUA_RE, "").trim();
          if (!cleaned) {
            w.parentNode?.removeChild(w);
            removedAnyWord = true;
          } else {
            w.textContent = cleaned;
          }
          mutated = true;
        }
      }

      if (removedAnyWord) {
        pruneDirectionIfEmpty(dir);
      }
    }

    // 4. Clean orphaned, unclosed, or impossibly long (>10-bar) <wedge> crescendo/diminuendo hairpins
    const parts = Array.from(doc.getElementsByTagName("part"));
    for (const part of parts) {
      const openByKey = new Map<string, { wedge: Element; dir: Element; mIdx: number }>();
      const measures = Array.from(part.getElementsByTagName("measure"));

      const removeWedge = (w: Element, dir: Element) => {
        w.parentNode?.removeChild(w);
        pruneDirectionIfEmpty(dir);
        mutated = true;
      };

      measures.forEach((mEl, mIdx) => {
        const mDirs = Array.from(mEl.getElementsByTagName("direction"));
        for (const dir of mDirs) {
          const staff = (dir.getElementsByTagName("staff")[0]?.textContent ?? "1").trim();
          const wedges = Array.from(dir.getElementsByTagName("wedge"));
          for (const w of wedges) {
            const wType = (w.getAttribute("type") ?? "").trim().toLowerCase();
            const num = (w.getAttribute("number") ?? "1").trim();
            const key = `${staff}:${num}`;

            if (wType === "crescendo" || wType === "diminuendo") {
              const prev = openByKey.get(key);
              if (prev) {
                // Previous wedge was never closed before a new wedge started -> drop dangling prev wedge
                removeWedge(prev.wedge, prev.dir);
              }
              openByKey.set(key, { wedge: w, dir, mIdx });
            } else if (wType === "stop") {
              const prev = openByKey.get(key);
              if (!prev) {
                // Orphaned <wedge type="stop"/> (e.g. exported before its matching start)
                removeWedge(w, dir);
              } else {
                openByKey.delete(key);
                if (mIdx - prev.mIdx > 10) {
                  // Corrupted mega-span hairpin linking unrelated measures across multiple systems
                  removeWedge(prev.wedge, prev.dir);
                  removeWedge(w, dir);
                }
              }
            }
          }
        }
      });

      // Drop any wedge still left unclosed at the end of the score
      for (const dangling of openByKey.values()) {
        removeWedge(dangling.wedge, dangling.dir);
      }
    }

    return mutated ? new XMLSerializer().serializeToString(doc) : rawXml;
  } catch {
    return rawXml;
  }
}
