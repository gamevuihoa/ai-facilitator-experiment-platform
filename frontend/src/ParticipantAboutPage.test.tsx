import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "./i18n";
import { navigate } from "./navigation";
import ParticipantAboutPage from "./ParticipantAboutPage";

vi.mock("./navigation", () => ({ navigate: vi.fn() }));

describe("ParticipantAboutPage", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  it("explains purpose, roles, duration, data, and withdrawal before consent", () => {
    window.localStorage.setItem("app_language", "en");
    render(<LanguageProvider><ParticipantAboutPage /></LanguageProvider>);
    expect(screen.getByRole("heading", { name: "About this experiment" })).toBeInTheDocument();
    expect(screen.getByText(/50-55 minutes/)).toBeInTheDocument();
    expect(screen.getByText(/approximately 30 minutes/)).toBeInTheDocument();
    expect(screen.getByText(/Participant C.*shorter questionnaire/)).toBeInTheDocument();
    expect(screen.getByText(/randomly assigned A, B, or C/)).toBeInTheDocument();
    expect(screen.getByText(/shows only A\/B\/C, not real names/)).toBeInTheDocument();
    expect(screen.getByText(/A joins both rounds and enters and submits/)).toBeInTheDocument();
    expect(screen.getByText(/use the Internet while preparing your initial opinion/)).toBeInTheDocument();
    expect(screen.getByText(/focus on the group's conversation/)).toBeInTheDocument();
    expect(screen.getByText(/uses a web research brief prepared before the experiment/)).toBeInTheDocument();
    expect(screen.getByText(/Participant chat is not sent to the web-search task/)).toBeInTheDocument();
    expect(screen.getByText(/private initial opinion is not shown/)).toBeInTheDocument();
    expect(screen.getByText(/stop at any time without disadvantage/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue to participant form" }));
    expect(navigate).toHaveBeenCalledWith("/participant");
  });
});
