import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const SRC_DIR = path.resolve(__dirname);

function collectTsxFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...collectTsxFiles(full));
    } else if (entry.name.endsWith(".tsx")) {
      out.push(full);
    }
  }
  return out;
}

describe("Musix Studio UI Standards Guard (inherited from OpenVideo)", () => {
  it("uses zero native OS emojis in UI chrome (lucide-react icons only)", () => {
    const emojiPattern = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/u;
    for (const file of collectTsxFiles(SRC_DIR)) {
      const content = fs.readFileSync(file, "utf8");
      expect(emojiPattern.test(content), `Found native emoji in ${path.basename(file)}`).toBe(
        false
      );
    }
  });

  it("uses zero Material UI / Materialize packages", () => {
    const pkg = JSON.parse(
      fs.readFileSync(path.resolve(SRC_DIR, "../package.json"), "utf8")
    ) as { dependencies?: Record<string, string> };
    const deps = Object.keys(pkg.dependencies ?? {});
    expect(deps.some((d) => d.includes("mui") || d.includes("materialize"))).toBe(false);
  });
});
