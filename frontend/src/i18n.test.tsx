import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { LanguageProvider, useLanguage } from "./i18n";

function CurrentLanguage() {
  const { language } = useLanguage();
  return <span>{language}</span>;
}

describe("LanguageProvider", () => {
  it("renders when browser storage is blocked", () => {
    const getSpy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    const setSpy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    render(<LanguageProvider><CurrentLanguage /></LanguageProvider>);
    expect(screen.getByText(/^(en|ja)$/)).toBeInTheDocument();
    getSpy.mockRestore();
    setSpy.mockRestore();
  });
});
