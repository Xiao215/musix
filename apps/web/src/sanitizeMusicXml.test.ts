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

  it("removes orphaned, reversed (stop-before-start), and unclosed <wedge> hairpins while preserving valid ones", () => {
    const sample = `<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part id="P1">
    <measure number="27">
      <direction><direction-type><wedge type="crescendo"/></direction-type><staff>1</staff></direction>
      <direction><direction-type><wedge type="stop"/></direction-type><staff>1</staff></direction>
    </measure>
    <measure number="28">
      <direction><direction-type><wedge type="stop"/></direction-type><staff>1</staff></direction>
      <direction><direction-type><wedge type="diminuendo"/></direction-type><staff>1</staff></direction>
    </measure>
    <measure number="67">
      <direction><direction-type><wedge type="crescendo"/></direction-type><staff>1</staff></direction>
      <direction><direction-type><wedge type="stop"/></direction-type><staff>1</staff></direction>
    </measure>
  </part>
</score-partwise>`;

    const cleaned = sanitizeMusicXmlForDisplay(sample);
    const doc = new DOMParser().parseFromString(cleaned, "application/xml");
    const wedges = Array.from(doc.getElementsByTagName("wedge")).map((w) => w.getAttribute("type"));
    // Both valid crescendos (m.27 and m.67) remain intact; reversed/unclosed m.28 diminuendo is removed!
    expect(wedges).toEqual(["crescendo", "stop", "crescendo", "stop"]);
  });
});
