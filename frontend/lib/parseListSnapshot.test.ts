import { describe, expect, it } from "vitest";
import { parseListSnapshot } from "./parseListSnapshot";

describe("parseListSnapshot", () => {
  it("keeps http(s) links", () => {
    expect(parseListSnapshot("launch — https://x.com/a (points: 5)")?.[0].url).toBe("https://x.com/a");
  });

  it("drops links that aren't http(s), since the text comes from scraped pages (find.md #24)", () => {
    const items = parseListSnapshot("bad — javascript:alert(1) (points: 5) worse — data:text/html,x (points: 1)");
    expect(items?.map((i) => i.url)).toEqual([null, null]);
  });
});
