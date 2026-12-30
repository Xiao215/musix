import { describe, expect, it } from "vitest";
import { sanitizeMusicXmlForDisplay } from "./utils/sanitizeMusicXml";

describe("sanitizeMusicXmlForDisplay", () => {
  it("strips MuseScore hidden tempo numbers and Private-Use-Area SMuFL tofu boxes while keeping real markings", () => {
    const sample = `<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part id="P1">
    <measure number="16">
      <direction placement="above">
        <direction-type><words font-style="italic">stretto</words></direction-type>
        <sound tempo="44"/>
      </direction>
      <direction placement="above">
        <direction-type><words font-size="10">45</words></direction-type>
        <sound tempo="45"/>
      </direction>
      <direction placement="above">
        <direction-type><words font-family="Leland Text">\uE567</words></direction-type>
      </direction>
      <direction placement="above">
        <direction-type><words font-family="Leland Text">\uE263</words></direction-type>
      </direction>
    </measure>
  </part>
</score-partwise>`;

    const cleaned = sanitizeMusicXmlForDisplay(sample);
    expect(cleaned).toContain("stretto");
    expect(cleaned).not.toContain(">45<");
    expect(cleaned).not.toContain("\uE567");
    expect(cleaned).not.toContain("\uE263");
  });
});
