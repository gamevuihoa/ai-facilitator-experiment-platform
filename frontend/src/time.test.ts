import { describe, expect, it, vi } from "vitest";
import { elapsedSeconds, formatClock, formatMessageTime } from "./time";

describe("time helpers", () => {
  it("formats clocks without relying on String.padStart", () => {
    expect(formatClock(0)).toBe("0:00");
    expect(formatClock(65)).toBe("1:05");
    expect(formatClock(Number.NaN)).toBe("0:00");
  });

  it("rejects invalid timestamps without throwing", () => {
    expect(elapsedSeconds("not-a-date", Date.now())).toBeNull();
    expect(formatMessageTime("not-a-date", "en-US")).toBe("--:--");
  });

  it("uses a numeric fallback if locale formatting fails", () => {
    const localeSpy = vi.spyOn(Date.prototype, "toLocaleTimeString").mockImplementation(() => {
      throw new RangeError("unsupported locale");
    });
    expect(formatMessageTime("2026-07-17T23:03:45+00:00", "en-US")).toMatch(/^\d{2}:\d{2}:\d{2}$/);
    localeSpy.mockRestore();
  });
});
