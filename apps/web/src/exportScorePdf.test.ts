import { describe, expect, it } from "vitest";
import { buildMultiPageA4Pdf } from "./utils/exportScorePdf";

describe("buildMultiPageA4Pdf", () => {
  it("generates a valid multi-page A4 PDF 1.4 binary with accurate xref offsets", () => {
    const fakeJpeg1 = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0x00, 0x10, 0xff, 0xd9]);
    const fakeJpeg2 = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0x00, 0x12, 0xaa, 0xbb, 0xff, 0xd9]);

    const pdf = buildMultiPageA4Pdf([
      { jpegBytes: fakeJpeg1, widthPx: 1654, heightPx: 2339 },
      { jpegBytes: fakeJpeg2, widthPx: 1654, heightPx: 2339 },
    ]);

    const text = new TextDecoder("latin1").decode(pdf);
    expect(text.startsWith("%PDF-1.4\n")).toBe(true);
    expect(text).toContain("/Count 2");
    expect(text).toContain("/MediaBox [0 0 595.28 841.89]");
    expect(text).toContain("/Kids [3 0 R 6 0 R]");
    expect(text.endsWith("%%EOF\n")).toBe(true);

    // Verify startxref points directly to the "xref\n" table
    const m = text.match(/startxref\n(\d+)\n%%EOF/);
    expect(m).not.toBeNull();
    const xrefPos = Number(m![1]);
    expect(new TextDecoder("latin1").decode(pdf.slice(xrefPos, xrefPos + 5))).toBe("xref\n");
  });
});
