import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const root = path.resolve(__dirname, "..");
const read = (file: string) => readFileSync(path.join(root, file)).toString("utf-8");

describe("brand logo", () => {
  // Without app/favicon.ico every page view makes a request that ends in a 404.
  it.each(["app/favicon.ico", "app/icon.svg", "app/apple-icon.png"])("ships %s", (file) => {
    expect(existsSync(path.join(root, file))).toBe(true);
  });

  // A resized screenshot of the logo looked blurry, so the mark is drawn as vectors.
  it("draws the site's mark as an inline SVG, not a bitmap", () => {
    const source = read("components/BrandLogo.tsx");
    expect(source).toContain("<svg");
    expect(source).not.toMatch(/\.png|<Image|<img/);
  });

  // No square behind the mark: the F takes the text colour so it shows on light and dark.
  it.each(["components/BrandLogo.tsx", "app/icon.svg"])("%s has no background square", (file) => {
    expect(read(file)).not.toContain("<rect");
  });

  it("colours the F with the text colour", () => {
    expect(read("components/BrandLogo.tsx")).toContain('fill="currentColor"');
  });

  it("switches the tab icon's F to white in a dark browser", () => {
    expect(read("app/icon.svg")).toContain("prefers-color-scheme: dark");
  });

  it.each([
    "components/Nav.tsx",
    "components/MarketingNav.tsx",
    "components/AuthShell.tsx",
    "components/Footer.tsx",
    "app/report/[id]/page.tsx",
  ])("%s shows the logo, not the placeholder radar icon", (file) => {
    const source = read(file);
    expect(source).toContain("<BrandLogo");
    expect(source).not.toContain("<Radar size={17} />");
  });
});
