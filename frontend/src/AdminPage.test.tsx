import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import AdminPage from "./AdminPage";

vi.mock("./api", () => ({
  adminLogout: vi.fn(),
  adminRequest: vi.fn(),
}));

vi.mock("./navigation", () => ({ navigate: vi.fn() }));

describe("AdminPage autosave status", () => {
  beforeEach(() => {
    vi.mocked(api.adminRequest).mockImplementation(async (path) => {
      if (path === "/api/health") {
        return { ai_model: "test-model", ai_ready: true };
      }
      if (path === "/api/admin/groups") {
        return [{
          id: 1,
          code: "XG-TEST01",
          experiment_name: "Test group",
          data_classification: "test",
          counterbalance_cell: "G1",
          ai_mode: "muca_ai",
          language: "ja",
          created_at: "2026-07-18T00:00:00+00:00",
          rooms: [],
          invite_cards: [],
          export_status: {
            state: "saved",
            directory: "C:\\experiment-platform\\data\\XG-TEST01",
            last_saved_at: "2026-07-18T01:00:00+00:00",
            files: [
              { name: "XG-TEST01.json", size_bytes: 100 },
              { name: "XG-TEST01.summary.json", size_bytes: 80 },
              { name: "XG-TEST01.csv", size_bytes: 120 },
            ],
            last_error: null,
          },
        }];
      }
      if (path === "/api/admin/topic-briefs") {
        return ["J1", "J2"].map((topicId, index) => ({
          id: index + 1,
          topic_id: topicId,
          topic_version: "2026-07-27.v5",
          status: index === 0 ? "ready" : "locked",
          model: "test-model",
          search_query: `Search ${topicId}`,
          brief: {
            facts: [{
              text: `${topicId} fact`,
              context: "japan_practical",
              evidence_ids: [`${topicId}-E1`],
              source_ids: [`${topicId}-S1`],
            }],
            evidence: [{
              id: `${topicId}-E1`,
              text: `${topicId} evidence`,
              source_ids: [`${topicId}-S1`],
              context: "japan_practical",
            }],
            planning_considerations: [],
          },
          sources: [{
            id: `${topicId}-S1`,
            title: `${topicId} source`,
            url: `https://example.com/${topicId}`,
            context: "japan_practical",
          }],
          updated_at: "2026-07-19T00:00:00+00:00",
          completed_at: "2026-07-19T00:00:00+00:00",
          locked_at: index === 1 ? "2026-07-19T01:00:00+00:00" : null,
          error: null,
        }));
      }
      throw new Error(`Unexpected request: ${path}`);
    });
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("shows fixed briefs, autosave, and opens the live log in a new tab", async () => {
    const open = vi.spyOn(window, "open").mockImplementation(() => null);
    render(<AdminPage />);
    expect(await screen.findByText("Data autosave")).toBeInTheDocument();
    expect(screen.getByText("C:\\experiment-platform\\data\\XG-TEST01")).toBeInTheDocument();
    expect(screen.getByText("saved")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Group CSV" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Group JSON" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Group Summary" })).not.toBeInTheDocument();
    expect(screen.getByText("Fixed web research briefs")).toBeInTheDocument();
    expect(screen.getByText("J1 source")).toBeInTheDocument();
    expect(screen.getByText("J2 source")).toBeInTheDocument();
    expect(screen.getAllByText("日本の実用情報")).toHaveLength(2);
    expect(screen.getByText("Test group / TEST / G1")).toBeInTheDocument();
    expect(screen.getByLabelText("Data classification")).toHaveValue("test");
    expect(screen.getByRole("button", { name: "Create group" })).toBeEnabled();
    expect(vi.mocked(api.adminRequest).mock.calls.some(([path]) => path === "/api/admin/topic-briefs")).toBe(true);
    screen.getByRole("button", { name: "Open AI live log" }).click();
    expect(open).toHaveBeenCalledWith("/admin/ai-log", "_blank", "noopener,noreferrer");
  });
});
