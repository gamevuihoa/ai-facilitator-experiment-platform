import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import Countdown from "./Countdown";
import { LanguageProvider } from "./i18n";

describe("Countdown", () => {
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    window.localStorage.clear();
  });

  it("starts at 15 minutes and allows calm overtime", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-07-24T01:00:00Z"));
    window.localStorage.setItem("app_language", "en");

    render(
      <LanguageProvider>
        <Countdown
          startedAt="2026-07-24T01:00:00Z"
          durationSeconds={900}
          status="active"
        />
      </LanguageProvider>,
    );

    expect(screen.getByText("Time remaining: 15:00")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(901_000);
    });
    expect(screen.getByText(/You may continue discussing to complete the final answer/)).toBeInTheDocument();
    expect(screen.getByText(/\(\+0:01\)/)).toBeInTheDocument();
  });
});
