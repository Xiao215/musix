import { sanitizeMusicXmlForDisplay } from "./sanitizeMusicXml";

export interface ExportScorePdfParams {
  musicXml: string;
  title: string;
  composer: string;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function splitCredits(raw: string): { composerLine: string; arrangerLine: string } {
  const cleaned = (raw || "").trim();
  if (!cleaned) return { composerLine: "", arrangerLine: "" };
  const parts = cleaned.split(/\s*·\s*/);
  if (parts.length >= 2) {
    return { composerLine: parts[0].trim(), arrangerLine: parts.slice(1).join(" · ").trim() };
  }
  if (/^arr\./i.test(cleaned)) {
    return { composerLine: "", arrangerLine: cleaned };
  }
  return { composerLine: cleaned, arrangerLine: "" };
}

/**
 * Render the score into true A4 portrait vector SVG pages using OpenSheetMusicDisplay's
 * built-in page breaker (`pageFormat: "A4_P"`), then trigger the browser's native vector
 * Print / Save-as-PDF dialog via a hidden iframe (no popup blocker, full CJK + music font fidelity).
 */
export async function exportScoreAsPdf({
  musicXml,
  title,
  composer,
}: ExportScorePdfParams): Promise<void> {
  const { OpenSheetMusicDisplay } = await import("opensheetmusicdisplay");

  // Render at crisp A4 portrait pixel width (210mm @ 96dpi ≈ 794px, minus margins)
  const offscreen = document.createElement("div");
  offscreen.style.position = "fixed";
  offscreen.style.left = "-12000px";
  offscreen.style.top = "0";
  offscreen.style.width = "760px";
  offscreen.style.pointerEvents = "none";
  offscreen.style.visibility = "hidden";
  document.body.appendChild(offscreen);

  let pageSvgs: string[] = [];
  try {
    const osmd = new OpenSheetMusicDisplay(offscreen, {
      autoResize: false,
      backend: "svg",
      pageFormat: "A4_P",
      drawTitle: false,
      drawSubtitle: false,
      drawComposer: false,
      drawCredits: false,
      drawPartNames: false,
      drawMeasureNumbersOnlyAtSystemStart: true,
      drawingParameters: "compacttight",
    });

    const rules = osmd.EngravingRules;
    rules.PageTopMargin = 4.5;
    rules.PageBottomMargin = 4.5;
    rules.PageLeftMargin = 3.5;
    rules.PageRightMargin = 3.5;
    rules.StaffDistance = 5.4;
    rules.BetweenStaffDistance = 4.6;
    rules.MinimumDistanceBetweenSystems = 6.2;
    rules.RenderPartNames = false;
    rules.RenderPartAbbreviations = false;
    rules.VoiceSpacingMultiplierVexflow = 0.72;

    await osmd.load(sanitizeMusicXmlForDisplay(musicXml));
    osmd.zoom = 0.72;
    osmd.render();

    const svgs = Array.from(offscreen.querySelectorAll("svg"));
    pageSvgs = svgs.map((svg) => {
      svg.setAttribute("width", "100%");
      svg.removeAttribute("height");
      svg.style.width = "100%";
      svg.style.height = "auto";
      svg.style.display = "block";
      return svg.outerHTML;
    });
  } finally {
    document.body.removeChild(offscreen);
  }

  if (pageSvgs.length === 0) {
    throw new Error("Could not render printable sheet pages.");
  }

  const { composerLine, arrangerLine } = splitCredits(composer);
  const safeTitle = escapeHtml((title || "Piano Sheet").trim());
  const creditsHtml =
    composerLine || arrangerLine
      ? `<div class="pdf-credits">
          ${composerLine ? `<div class="pdf-composer">${escapeHtml(composerLine)}</div>` : ""}
          ${arrangerLine ? `<div class="pdf-arranger">${escapeHtml(arrangerLine)}</div>` : ""}
        </div>`
      : "";

  const pagesHtml = pageSvgs
    .map((svgHtml, idx) => {
      const header =
        idx === 0
          ? `<header class="pdf-header">
              <h1 class="pdf-title">${safeTitle}</h1>
              ${creditsHtml}
            </header>`
          : "";
      const footer =
        idx > 0
          ? `<footer class="pdf-page-num">${idx + 1}</footer>`
          : "";
      return `<section class="pdf-page${idx === 0 ? " first-page" : ""}">
        ${header}
        <div class="pdf-svg-wrap">${svgHtml}</div>
        ${footer}
      </section>`;
    })
    .join("");

  const htmlDoc = `<!doctype html>
<html>
  <head>
    <meta charset="utf-8" />
    <title>${safeTitle}</title>
    <style>
      @page {
        size: A4 portrait;
        margin: 0;
      }
      * { box-sizing: border-box; }
      html, body {
        margin: 0;
        padding: 0;
        background: #ffffff;
        color: #111111;
        -webkit-print-color-adjust: exact;
        print-color-adjust: exact;
      }
      .pdf-page {
        width: 210mm;
        min-height: 296mm;
        padding: 12mm 11mm 14mm;
        position: relative;
        display: flex;
        flex-direction: column;
        page-break-after: always;
        break-after: page;
      }
      .pdf-page:last-child {
        page-break-after: auto;
        break-after: auto;
      }
      .pdf-header {
        text-align: center;
        margin-bottom: 4mm;
      }
      .pdf-title {
        margin: 0;
        font-family: "Baskerville", "Palatino Linotype", Georgia, "Songti SC", "STSong", serif;
        font-size: 22pt;
        font-weight: 700;
        letter-spacing: 0.01em;
        line-height: 1.2;
        color: #111111;
      }
      .pdf-credits {
        margin-top: 2.5mm;
        display: flex;
        flex-direction: column;
        align-items: flex-end;
        padding-right: 4mm;
        font-family: "Baskerville", "Palatino Linotype", Georgia, "Songti SC", "STSong", serif;
      }
      .pdf-composer {
        font-size: 11.5pt;
        color: #222222;
      }
      .pdf-arranger {
        font-size: 10pt;
        font-style: italic;
        color: #444444;
        margin-top: 0.6mm;
      }
      .pdf-svg-wrap {
        flex: 1;
        width: 100%;
      }
      .pdf-svg-wrap svg {
        width: 100%;
        height: auto;
        display: block;
      }
      .pdf-page-num {
        position: absolute;
        bottom: 8mm;
        left: 0;
        right: 0;
        text-align: center;
        font-family: "Baskerville", Georgia, serif;
        font-size: 9.5pt;
        color: #555555;
      }
    </style>
  </head>
  <body>${pagesHtml}</body>
</html>`;

  const iframe = document.createElement("iframe");
  iframe.style.position = "fixed";
  iframe.style.right = "0";
  iframe.style.bottom = "0";
  iframe.style.width = "0";
  iframe.style.height = "0";
  iframe.style.border = "0";
  iframe.setAttribute("aria-hidden", "true");
  document.body.appendChild(iframe);

  const prevDocTitle = document.title;
  const cleanFileTitle = (title || "Musix Sheet").replace(/[\\/:*?"<>|]+/g, "").trim() || "Musix Sheet";

  await new Promise<void>((resolve) => {
    const win = iframe.contentWindow;
    const doc = win?.document;
    if (!win || !doc) {
      document.body.removeChild(iframe);
      resolve();
      return;
    }

    const cleanup = () => {
      document.title = prevDocTitle;
      window.setTimeout(() => {
        if (iframe.parentNode) iframe.parentNode.removeChild(iframe);
      }, 600);
      resolve();
    };

    doc.open();
    doc.write(htmlDoc);
    doc.close();

    window.setTimeout(() => {
      try {
        document.title = cleanFileTitle;
        win.focus();
        win.addEventListener("afterprint", cleanup, { once: true });
        win.print();
        // Fallback cleanup in case afterprint doesn't fire in some browsers
        window.setTimeout(cleanup, 4000);
      } catch {
        cleanup();
      }
    }, 120);
  });
}
