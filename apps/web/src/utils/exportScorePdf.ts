import { sanitizeMusicXmlForDisplay } from "./sanitizeMusicXml";

export interface ExportScorePdfParams {
  musicXml: string;
  title: string;
  composer: string;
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

export interface PdfJpegPage {
  jpegBytes: Uint8Array;
  widthPx: number;
  heightPx: number;
}

/**
 * Assemble a standards-compliant multi-page A4 (595.28 x 841.89 pt) PDF 1.4 binary
 * from JPEG-encoded page images with exact xref byte offsets (zero external dependencies).
 */
export function buildMultiPageA4Pdf(pages: PdfJpegPage[]): Uint8Array {
  const encoder = new TextEncoder();
  const chunks: Uint8Array[] = [];
  let byteOffset = 0;

  const pushStr = (s: string) => {
    const b = encoder.encode(s);
    chunks.push(b);
    byteOffset += b.length;
  };
  const pushBytes = (b: Uint8Array) => {
    chunks.push(b);
    byteOffset += b.length;
  };

  // Standard PDF header with binary comment
  pushStr("%PDF-1.4\n%\u00e2\u00e3\u00cf\u00d3\n");

  const offsets: number[] = [0]; // object 0 is the free head
  const pageCount = pages.length;
  // Object numbering:
  // 1 = Catalog, 2 = Pages
  // For each page i (0..N-1):
  //   pageObj = 3 + i*3
  //   imgObj  = 4 + i*3
  //   cntObj  = 5 + i*3
  const pageObjIds = pages.map((_, i) => 3 + i * 3);

  const beginObj = (id: number) => {
    offsets[id] = byteOffset;
    pushStr(`${id} 0 obj\n`);
  };

  // 1: Catalog
  beginObj(1);
  pushStr("<< /Type /Catalog /Pages 2 0 R >>\nendobj\n");

  // 2: Pages
  beginObj(2);
  pushStr(
    `<< /Type /Pages /Kids [${pageObjIds.map((id) => `${id} 0 R`).join(" ")}] /Count ${pageCount} >>\nendobj\n`
  );

  // A4 portrait points (210mm x 297mm)
  const pageW = 595.28;
  const pageH = 841.89;

  for (let i = 0; i < pageCount; i++) {
    const p = pages[i];
    const pageId = 3 + i * 3;
    const imgId = 4 + i * 3;
    const cntId = 5 + i * 3;

    beginObj(pageId);
    pushStr(
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${pageW} ${pageH}] ` +
        `/Resources << /XObject << /Im0 ${imgId} 0 R >> >> /Contents ${cntId} 0 R >>\nendobj\n`
    );

    beginObj(imgId);
    pushStr(
      `<< /Type /XObject /Subtype /Image /Width ${p.widthPx} /Height ${p.heightPx} ` +
        `/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${p.jpegBytes.length} >>\nstream\n`
    );
    pushBytes(p.jpegBytes);
    pushStr("\nendstream\nendobj\n");

    const contentStream = `q\n${pageW} 0 0 ${pageH} 0 0 cm\n/Im0 Do\nQ\n`;
    const contentBytes = encoder.encode(contentStream);
    beginObj(cntId);
    pushStr(`<< /Length ${contentBytes.length} >>\nstream\n`);
    pushBytes(contentBytes);
    pushStr("endstream\nendobj\n");
  }

  const totalObjs = 2 + pageCount * 3;
  const xrefStart = byteOffset;
  pushStr(`xref\n0 ${totalObjs + 1}\n`);
  pushStr("0000000000 65535 f \n");
  for (let id = 1; id <= totalObjs; id++) {
    pushStr(`${String(offsets[id]).padStart(10, "0")} 00000 n \n`);
  }
  pushStr(
    `trailer\n<< /Size ${totalObjs + 1} /Root 1 0 R >>\nstartxref\n${xrefStart}\n%%EOF\n`
  );

  const out = new Uint8Array(byteOffset);
  let pos = 0;
  for (const c of chunks) {
    out.set(c, pos);
    pos += c.length;
  }
  return out;
}

function loadSvgAsImage(svgEl: SVGSVGElement): Promise<HTMLImageElement> {
  const clone = svgEl.cloneNode(true) as SVGSVGElement;
  if (!clone.getAttribute("xmlns")) {
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  }
  const rect = svgEl.getBoundingClientRect();
  const wAttr = parseFloat(svgEl.getAttribute("width") || "") || rect.width || 760;
  const hAttr = parseFloat(svgEl.getAttribute("height") || "") || rect.height || 1050;
  if (!clone.getAttribute("viewBox")) {
    clone.setAttribute("viewBox", `0 0 ${wAttr} ${hAttr}`);
  }
  clone.setAttribute("width", String(wAttr));
  clone.setAttribute("height", String(hAttr));

  const serialized = new XMLSerializer().serializeToString(clone);
  const dataUrl = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(serialized)}`;

  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("Failed to rasterize SVG sheet page."));
    img.src = dataUrl;
  });
}

function dataUrlToBytes(dataUrl: string): Uint8Array {
  const comma = dataUrl.indexOf(",");
  const b64 = comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl;
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    bytes[i] = bin.charCodeAt(i);
  }
  return bytes;
}

/**
 * Directly download a crisp multi-page A4 PDF file (200 DPI, zero print dialog)
 * using OpenSheetMusicDisplay's built-in A4 pagination (`pageFormat: "A4_P"`).
 */
export async function exportScoreAsPdf({
  musicXml,
  title,
  composer,
}: ExportScorePdfParams): Promise<void> {
  const { OpenSheetMusicDisplay } = await import("opensheetmusicdisplay");

  const offscreen = document.createElement("div");
  offscreen.style.position = "fixed";
  offscreen.style.left = "-12000px";
  offscreen.style.top = "0";
  offscreen.style.width = "760px";
  offscreen.style.pointerEvents = "none";
  offscreen.style.visibility = "hidden";
  document.body.appendChild(offscreen);

  const pdfPages: PdfJpegPage[] = [];
  // 200 DPI A4 Portrait canvas (210mm x 297mm)
  const canvasW = 1654;
  const canvasH = 2339;
  const marginX = 96;
  const marginTop = 92;
  const marginBottom = 104;
  const { composerLine, arrangerLine } = splitCredits(composer);
  const cleanTitle = (title || "Piano Sheet").trim();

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
    rules.PageTopMargin = 4.0;
    rules.PageBottomMargin = 4.0;
    rules.PageLeftMargin = 2.8;
    rules.PageRightMargin = 2.8;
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
    if (svgs.length === 0) {
      throw new Error("Could not render printable sheet pages.");
    }

    const canvas = document.createElement("canvas");
    canvas.width = canvasW;
    canvas.height = canvasH;
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      throw new Error("Canvas 2D context is unavailable for PDF export.");
    }

    const serifFont = '"Baskerville", "Palatino Linotype", Georgia, "Songti SC", "STSong", serif';

    for (let idx = 0; idx < svgs.length; idx++) {
      const img = await loadSvgAsImage(svgs[idx]);

      // Pure crisp white sheet paper background
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvasW, canvasH);

      let svgTopY = marginTop;

      // Page 1: engraved serif title & right-aligned composer / arranger credits
      if (idx === 0) {
        ctx.fillStyle = "#141210";
        ctx.font = `700 54px ${serifFont}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "top";
        ctx.fillText(cleanTitle, canvasW / 2, marginTop, canvasW - marginX * 2);
        svgTopY = marginTop + 74;

        if (composerLine || arrangerLine) {
          ctx.textAlign = "right";
          if (composerLine) {
            ctx.fillStyle = "#262320";
            ctx.font = `400 28px ${serifFont}`;
            ctx.fillText(composerLine, canvasW - marginX - 16, svgTopY);
            svgTopY += 34;
          }
          if (arrangerLine) {
            ctx.fillStyle = "#4c4742";
            ctx.font = `italic 25px ${serifFont}`;
            ctx.fillText(arrangerLine, canvasW - marginX - 16, svgTopY);
            svgTopY += 30;
          }
          svgTopY += 10;
        } else {
          svgTopY += 18;
        }
      }

      // Draw crisp OSMD vector SVG fitted cleanly within printable A4 margins
      const availW = canvasW - marginX * 2;
      const availH = canvasH - svgTopY - marginBottom;
      const imgW = img.naturalWidth || 760;
      const imgH = img.naturalHeight || 1050;
      const scale = Math.min(availW / imgW, availH / imgH);
      const drawW = imgW * scale;
      const drawH = imgH * scale;
      const drawX = (canvasW - drawW) / 2;

      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(img, drawX, svgTopY, drawW, drawH);

      // Subtle centered page number on pages 2+
      if (idx > 0) {
        ctx.fillStyle = "#57534e";
        ctx.font = `400 24px ${serifFont}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "bottom";
        ctx.fillText(String(idx + 1), canvasW / 2, canvasH - 46);
      }

      const jpegUrl = canvas.toDataURL("image/jpeg", 0.94);
      pdfPages.push({
        jpegBytes: dataUrlToBytes(jpegUrl),
        widthPx: canvasW,
        heightPx: canvasH,
      });
    }
  } finally {
    document.body.removeChild(offscreen);
  }

  const pdfBytes = buildMultiPageA4Pdf(pdfPages);
  const blob = new Blob([pdfBytes.buffer as ArrayBuffer], { type: "application/pdf" });
  const blobUrl = URL.createObjectURL(blob);
  const safeFilename =
    (cleanTitle.replace(/[\\/:*?"<>|]+/g, "").trim() || "Musix_Sheet") + ".pdf";

  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = safeFilename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 3000);
}
