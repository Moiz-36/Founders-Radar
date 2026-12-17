import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const root = path.resolve(__dirname, "..");
const read = (file: string) => readFileSync(path.join(root, file));

/** Width and height from a PNG's IHDR chunk. */
function pngSize(file: string): [number, number] {
  const bytes = read(file);
  return [bytes.readUInt32BE(16), bytes.readUInt32BE(20)];
}

describe("brand logo", () => {
  // Without app/favicon.ico every page view makes a request that ends in a 404.
  it.each(["app/favicon.ico", "app/icon.png", "app/apple-icon.png", "public/logo.png"])(
    "ships %s",
    (file) => {
      expect(existsSync(path.join(root, file))).toBe(true);
    },
  );

  it.each(["app/icon.png", "app/apple-icon.png", "public/logo.png"])("%s is square", (file) => {
    const [width, height] = pngSize(file);
    expect(width).toBe(height);
  });

  it.each([
    "components/Nav.tsx",
    "components/MarketingNav.tsx",
    "components/AuthShell.tsx",
    "components/Footer.tsx",
    "app/report/[id]/page.tsx",
  ])("%s shows the logo, not the placeholder radar icon", (file) => {
    const source = read(file).toString("utf-8");
    expect(source).toContain("<BrandLogo");
    expect(source).not.toContain("<Radar size={17} />");
  });
});
