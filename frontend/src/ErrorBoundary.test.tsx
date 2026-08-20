import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import ErrorBoundary from "./ErrorBoundary";

function BrokenView(): ReactNode {
  throw new Error("render failed");
}

describe("ErrorBoundary", () => {
  it("shows a recovery screen instead of an empty React root", () => {
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    render(<ErrorBoundary><BrokenView /></ErrorBoundary>);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /reload|再読み込み/i })).toBeInTheDocument();
    consoleSpy.mockRestore();
  });
});
