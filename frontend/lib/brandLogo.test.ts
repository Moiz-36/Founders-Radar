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

  // On the site the mark sits on a black rounded square with a white F.
  it("draws the site's mark on a black square with a white F", () => {
    const source = read("components/BrandLogo.tsx");
    expect(source).toMatch(/<rect[^>]*fill="#0a0a0a"/);
    expect(source).toMatch(/<path[^>]*fill="#ffffff"/);
  });

  // The tab icon has no square; its F turns white in a dark browser.
  it("keeps the tab icon without a background square", () => {
    const icon = read("app/icon.svg");
    expect(icon).not.toContain("<rect");
    expect(icon).toContain("prefers-color-scheme: dark");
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
