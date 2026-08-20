import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import AILogPage from "./AILogPage";

vi.mock("./api", () => ({
  adminRequest: vi.fn(async () => ({ authenticated: true })),
  websocketUrl: vi.fn(() => "ws://test/ws/admin/ai-log"),
}));

vi.mock("./navigation", () => ({ navigate: vi.fn() }));

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  constructor(public url: string) {
    MockWebSocket.instances.push(this);
  }

  open() {
    this.onopen?.(new Event("open"));
  }

  receive(payload: unknown) {
    const data = typeof payload === "string" ? payload : JSON.stringify(payload);
    this.onmessage?.(new MessageEvent("message", { data }));
  }

  close() {
    this.onclose?.(new CloseEvent("close", { code: 1000 }));
  }

  serverClose(code: number) {
    this.onclose?.(new CloseEvent("close", { code }));
  }
}

describe("AILogPage", () => {
  beforeEach(() => {
    MockWebSocket.instances = [];
    vi.mocked(api.adminRequest).mockResolvedValue({ authenticated: true });
    vi.stubGlobal("WebSocket", MockWebSocket);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("renders snapshot and live MUCA stages without crashing on malformed frames", async () => {
    render(<AILogPage />);
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = MockWebSocket.instances[0];
    expect(socket.url).toBe("ws://test/ws/admin/ai-log");

    act(() => {
      socket.open();
      socket.receive({
        type: "snapshot",
        entries: [{
          sequence: 1,
          created_at: "2026-07-19T05:00:00+00:00",
          level: "info",
          stage: "judge_started",
          message: "Intervention Judge started.",
          room_id: 11,
          room_code: "ABC123",
          ai_event_id: 34,
          details: { trigger_sequence: 12 },
        }],
      });
      socket.receive("not-json");
      socket.receive({
        type: "ai_log",
        entry: {
          sequence: 2,
          created_at: "2026-07-19T05:00:01+00:00",
          level: "info",
          stage: "brief_loaded",
          message: "Frozen J1 research brief loaded.",
          room_id: 11,
          room_code: "ABC123",
          ai_event_id: 34,
          details: { source_count: 8 },
        },
      });
    });

    expect(await screen.findByText("Intervention Judge started.")).toBeInTheDocument();
    expect(screen.getByText("Frozen J1 research brief loaded.")).toBeInTheDocument();
    expect(screen.getByText("connected")).toBeInTheDocument();
  });

  it("does not open or reconnect the socket when the admin session is missing", async () => {
    vi.mocked(api.adminRequest).mockRejectedValueOnce(new Error("Admin login is required."));
    render(<AILogPage />);
    expect(await screen.findByRole("button", { name: "Open Admin login" })).toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(0);
  });

  it("stops reconnecting after a policy close", async () => {
    render(<AILogPage />);
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    act(() => {
      MockWebSocket.instances[0].open();
      MockWebSocket.instances[0].serverClose(1008);
    });
    expect(await screen.findByRole("button", { name: "Open Admin login" })).toBeInTheDocument();
    expect(screen.getByText("disconnected")).toBeInTheDocument();
    expect(MockWebSocket.instances).toHaveLength(1);
  });
});
