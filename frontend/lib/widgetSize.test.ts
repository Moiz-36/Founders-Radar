import { describe, expect, it } from "vitest";
import { isWidgetSize, widgetSizeOrDefault } from "./widgetSize";

describe("widget sizes (find.md #34)", () => {
  it("accepts only the sizes the database allows", () => {
    expect(["small", "medium", "large"].every(isWidgetSize)).toBe(true);
    expect([undefined, null, "", "huge", "Small", 3].some(isWidgetSize)).toBe(false);
  });

  it("falls back to medium for anything else", () => {
    expect(widgetSizeOrDefault("large")).toBe("large");
    expect(widgetSizeOrDefault("huge")).toBe("medium");
    expect(widgetSizeOrDefault(undefined)).toBe("medium");
  });
});
