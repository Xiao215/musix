import { useEffect, useRef, useState } from "react";
import { Music } from "lucide-react";
import { fetchEditionMusicXml } from "../api/client";
import { sanitizeMusicXmlForDisplay } from "../utils/sanitizeMusicXml";

// Module-level cache so rendered first-page previews persist instantaneously across view switches
const svgCache = new Map<string, string>();

// Serialize OSMD thumbnail renders one-by-one so the UI thread stays responsive
let renderQueue: Promise<void> = Promise.resolve();

function enqueueRender(task: () => Promise<void>): Promise<void> {
  const next = renderQueue.then(task, task);
  renderQueue = next.catch(() => {});
  return next;
}

interface SheetThumbnailProps {
  editionId: string;
  title: string;
  composer: string;
}

export function SheetThumbnail({ editionId, title, composer }: SheetThumbnailProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const [svgMarkup, setSvgMarkup] = useState<string | null>(() => svgCache.get(editionId) ?? null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const cached = svgCache.get(editionId);
    if (cached) {
      setSvgMarkup(cached);
      return;
    }

    let cancelled = false;

    const generatePreview = async () => {
      try {
        const xml = await fetchEditionMusicXml(editionId);
        if (cancelled) return;

        await enqueueRender(async () => {
          if (cancelled || svgCache.has(editionId)) return;
          const { OpenSheetMusicDisplay } = await import("opensheetmusicdisplay");
          if (cancelled) return;

          // Render opening 4 measures off-screen into a fixed-width virtual music page
          const offscreen = document.createElement("div");
          offscreen.style.position = "fixed";
          offscreen.style.left = "-9999px";
          offscreen.style.top = "0";
          offscreen.style.width = "640px";
          offscreen.style.pointerEvents = "none";
          offscreen.style.visibility = "hidden";
          document.body.appendChild(offscreen);

          try {
            const osmd = new OpenSheetMusicDisplay(offscreen, {
              autoResize: false,
              backend: "svg",
              drawTitle: false,
              drawSubtitle: false,
              drawComposer: false,
              drawCredits: false,
              drawPartNames: false,
              drawMeasureNumbersOnlyAtSystemStart: true,
              drawFromMeasureNumber: 0,
              drawUpToMeasureNumber: 28,
              drawingParameters: "compacttight",
            });
            const rules = osmd.EngravingRules;
            rules.PageTopMargin = 3.2;
            rules.PageBottomMargin = 1.6;
            rules.PageLeftMargin = 1.4;
            rules.PageRightMargin = 1.4;
            rules.StaffDistance = 4.8;
            rules.BetweenStaffDistance = 4.0;
            rules.MinimumDistanceBetweenSystems = 5.4;
            rules.RenderPartNames = false;
            rules.RenderPartAbbreviations = false;
            rules.VoiceSpacingMultiplierVexflow = 0.68;

            await osmd.load(sanitizeMusicXmlForDisplay(xml));
            if (cancelled) return;
            osmd.zoom = 0.74;
            osmd.render();

            const svg = offscreen.querySelector("svg");
            if (svg) {
              const w = svg.getAttribute("width") || "640";
              const h = svg.getAttribute("height") || "320";
              const numW = parseFloat(w) || 640;
              const numH = parseFloat(h) || 320;
              if (!svg.getAttribute("viewBox")) {
                svg.setAttribute("viewBox", `0 0 ${numW} ${numH}`);
              }
              svg.setAttribute("width", "100%");
              svg.removeAttribute("height");
              svg.style.display = "block";
              svg.style.overflow = "visible";
              const serialized = svg.outerHTML;
              svgCache.set(editionId, serialized);
              if (!cancelled) setSvgMarkup(serialized);
            } else if (!cancelled) {
              setFailed(true);
            }
          } finally {
            offscreen.remove();
          }
        });
      } catch {
        if (!cancelled) setFailed(true);
      }
    };

    const el = hostRef.current;
    if (el && typeof IntersectionObserver !== "undefined") {
      const io = new IntersectionObserver(
        (entries) => {
          if (entries.some((e) => e.isIntersecting)) {
            io.disconnect();
            void generatePreview();
          }
        },
        { rootMargin: "180px" }
      );
      io.observe(el);
      return () => {
        cancelled = true;
        io.disconnect();
      };
    }

    void generatePreview();
    return () => {
      cancelled = true;
    };
  }, [editionId]);

  return (
    <div ref={hostRef} className="sheet-thumb-page" aria-hidden="true">
      <div className="sheet-thumb-header">
        <div className="sheet-thumb-title">{title}</div>
        <div className="sheet-thumb-composer">{composer}</div>
      </div>
      {svgMarkup ? (
        <div
          className="sheet-thumb-svg"
          // Safe: SVG generated locally by OpenSheetMusicDisplay from canonical MusicXML
          dangerouslySetInnerHTML={{ __html: svgMarkup }}
        />
      ) : (
        <div className="sheet-thumb-placeholder">
          <Music size={18} strokeWidth={1.5} style={{ opacity: 0.35 }} />
          {!failed && (
            <div className="sheet-thumb-staff-lines">
              <span />
              <span />
              <span />
              <span />
              <span />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
