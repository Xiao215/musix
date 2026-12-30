/**
 * Clean MuseScore-specific MusicXML display artifacts before rendering in OSMD:
 *  1. Hidden playback-automation tempo hacks (<direction><words>45</words><sound tempo="45"/></direction>)
 *  2. Private-Use-Area SMuFL glyphs (e.g. "Leland Text" \uE000-\uF8FF) that browsers render as ☐ tofu boxes
 *  3. Explicit print-object="no" text words that OSMD still renders visibly
 */
const PUA_RE = /[\uE000-\uF8FF]/g;
const BARE_TEMPO_NUMBER_RE = /^\s*\d{2,3}\s*$/;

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
        // Prune empty <direction-type> wrappers, and empty <direction> if nothing displayable remains
        for (const dt of Array.from(dir.getElementsByTagName("direction-type"))) {
          if (dt.children.length === 0) {
            dt.parentNode?.removeChild(dt);
          }
        }
        if (dir.getElementsByTagName("direction-type").length === 0) {
          dir.parentNode?.removeChild(dir);
        }
      }
    }

    return mutated ? new XMLSerializer().serializeToString(doc) : rawXml;
  } catch {
    return rawXml;
  }
}
