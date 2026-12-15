import { WidgetSize } from "@/lib/types";

// Must match dashboard_widgets_size_check in infra/sql/schema.sql. Checked before saving, so a
// bad value is refused here with a clear message instead of only by the database (find.md #34).
export const WIDGET_SIZES: readonly WidgetSize[] = ["small", "medium", "large"];

export function isWidgetSize(value: unknown): value is WidgetSize {
  return typeof value === "string" && (WIDGET_SIZES as readonly string[]).includes(value);
}

export function widgetSizeOrDefault(value: unknown): WidgetSize {
  return isWidgetSize(value) ? value : "medium";
}
