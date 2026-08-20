import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import ParticipantPage from "./ParticipantPage";
import { navigate } from "./navigation";
import type { Message, Participant, Room } from "./types";

vi.mock("./api", () => ({
  confirmFinalAnswer: vi.fn(),
  finalizeFinalAnswer: vi.fn(),
  joinGroup: vi.fn(),
  leaveRoom: vi.fn(),
  loadFinalAnswer: vi.fn(),
  loadInitialOpinion: vi.fn(),
  loadMessages: vi.fn(),
  loadNextRound: vi.fn(),
  loadPostOpinion: vi.fn(),
  loadQuestionnaire: vi.fn(),
  loadRoom: vi.fn(),
  submitFinalAnswer: vi.fn(),
  submitInitialOpinion: vi.fn(),
  submitPostOpinion: vi.fn(),
  submitQuestionnaire: vi.fn(),
  websocketUrl: vi.fn(() => "ws://test/ws/rooms/DEF456"),
}));

vi.mock("./navigation", () => ({ navigate: vi.fn() }));

class MockWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: MockWebSocket[] = [];

  readyState = MockWebSocket.CONNECTING;
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  send = vi.fn();

  constructor(public url: string) {
    MockWebSocket.instances.push(this);
  }

  open() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  receive(payload: unknown) {
    this.onmessage?.(new MessageEvent("message", { data: typeof payload === "string" ? payload : JSON.stringify(payload) }));
  }

  serverClose(code: number) {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.(new CloseEvent("close", { code }));
  }

  close(code = 1000) {
    this.serverClose(code);
  }
}

const participant: Participant = { public_id: "B", joined_at: "2026-07-17T22:59:00+00:00" };
const baseRoom: Room = {
  code: "DEF456",
  topic_id: "J2",
  topic: "Topic",
  condition: "human_only",
  status: "active",
  round_number: 1,
  discussion_duration_seconds: 900,
  started_at: "2026-07-17T23:02:26+00:00",
  participants: [
    { public_id: "A", joined_at: "2026-07-17T22:58:00+00:00" },
    participant,
    { public_id: "C", joined_at: "2026-07-17T23:00:00+00:00" },
  ],
};
const historyMessage: Message = {
  id: 1,
  sequence: 9,
  sender_label: "A",
  content: "restored history",
  created_at: "not-a-date",
  citations: [{ id: "J2-S1", title: "University event guide", url: "https://example.com/guide" }],
} as unknown as Message;

function mockRoom(room: Room, history: Message[] = [], currentParticipant = participant) {
  vi.mocked(api.loadRoom).mockResolvedValue({
    participant: currentParticipant,
    room,
    group: { code: "XG-TEST", experiment_name: "Test", counterbalance_cell: "G1" },
    rounds: [room],
  });
  vi.mocked(api.loadInitialOpinion).mockResolvedValue({
    initial_opinion: { content: "my opinion", created_at: "2026-07-17T22:59:00+00:00", updated_at: "2026-07-17T22:59:00+00:00" },
  });
  vi.mocked(api.loadFinalAnswer).mockResolvedValue({ final_answer: null });
  vi.mocked(api.loadMessages).mockImplementation(async (_code, afterSequence = 0) => {
    const messages = afterSequence === 0 ? history : [];
    const latest = history[history.length - 1]?.sequence ?? afterSequence;
    return { messages, next_after_sequence: latest, has_more: false };
  });
}

describe("ParticipantPage LAN recovery", () => {
  beforeEach(() => {
    MockWebSocket.instances = [];
    vi.clearAllMocks();
    vi.stubGlobal("WebSocket", MockWebSocket);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("hydrates an active room before opening the socket and catches up from the latest sequence", async () => {
    mockRoom(baseRoom, [historyMessage]);
    render(<ParticipantPage routeCode="DEF456" />);

    expect(screen.getByText("Restoring your session...")).toBeInTheDocument();
    expect(await screen.findByText("restored history")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "[J2-S1] University event guide" })).not.toBeInTheDocument();
    expect(screen.getByText("--:--")).toBeInTheDocument();
    expect(api.loadMessages).toHaveBeenCalledTimes(1);
    expect(api.loadMessages).toHaveBeenNthCalledWith(1, "DEF456", 0);

    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await act(async () => MockWebSocket.instances[0].open());
    await waitFor(() => expect(api.loadMessages).toHaveBeenCalledTimes(2));
    expect(api.loadMessages).toHaveBeenNthCalledWith(2, "DEF456", 9);
  });

  it("keeps the UI mounted through room activation, malformed frames, and a network close", async () => {
    mockRoom({ ...baseRoom, status: "waiting", started_at: null });
    render(<ParticipantPage routeCode="DEF456" />);
    await screen.findByText("Waiting for the admin to start");
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    const socket = MockWebSocket.instances[0];
    await act(async () => socket.open());
    await act(async () => socket.receive({ type: "room_state", room: baseRoom }));
    expect(screen.getByText("Discussion active")).toBeInTheDocument();

    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    await act(async () => socket.receive("{bad json"));
    consoleSpy.mockRestore();
    expect(screen.getByText("Discussion active")).toBeInTheDocument();
    await act(async () => socket.serverClose(1006));
    expect(screen.getByText("Reconnecting")).toBeInTheDocument();
  });

  it("stops reconnecting and returns to join when the session is rejected", async () => {
    mockRoom(baseRoom);
    render(<ParticipantPage routeCode="DEF456" />);
    await screen.findByText("Discussion active");
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(1));
    await act(async () => MockWebSocket.instances[0].serverClose(1008));
    expect(navigate).toHaveBeenCalledWith("/participant");
    expect(screen.getByText("Join a discussion")).toBeInTheDocument();
  });

  it("keeps chat and final-answer controls locked during the opening phase", async () => {
    mockRoom({
      ...baseRoom,
      discussion_phase: "opening",
      started_at: null,
    }, [{
      id: 2, sequence: 1, sender_label: "Moderator",
      content: "Opening instruction", created_at: "2026-07-19T00:00:05+00:00",
    }]);
    render(<ParticipantPage routeCode="DEF456" />);

    expect(await screen.findByText("Opening the discussion")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Opening messages are being delivered")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    expect(screen.queryByRole("heading", { name: "Final answer" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Time remaining:/)).not.toBeInTheDocument();
  });

  it("assigns stable A, B, and C role classes in the transcript", async () => {
    const roleMessages: Message[] = (["A", "B", "C"] as const).map((role, index) => ({
      id: index + 10,
      sequence: index + 1,
      sender_label: role,
      content: `${role} message`,
      created_at: "2026-07-19T00:00:10+00:00",
    }));
    mockRoom({ ...baseRoom, discussion_phase: "discussion" }, roleMessages);
    render(<ParticipantPage routeCode="DEF456" />);

    for (const role of ["A", "B", "C"] as const) {
      const messageText = await screen.findByText(`${role} message`);
      expect(messageText.closest("article")).toHaveClass(`role-${role.toLowerCase()}`);
    }
    expect(screen.queryByText(/Alice|Bob|Carol/)).not.toBeInTheDocument();
  });

  it("shows C only the human-only questionnaire after the post-opinion", async () => {
    const participantC: Participant = {
      public_id: "C", joined_at: "2026-07-19T00:00:00+00:00",
    };
    mockRoom({ ...baseRoom, status: "closed", round_number: 1 }, [], participantC);
    vi.mocked(api.loadPostOpinion).mockResolvedValue({
      post_opinion: { content: "My post opinion", created_at: "2026-07-19T00:10:00+00:00", updated_at: "2026-07-19T00:10:00+00:00" },
    });
    vi.mocked(api.loadNextRound).mockResolvedValue({ next_room: null, questionnaire_available: true, complete: false });
    vi.mocked(api.loadQuestionnaire).mockResolvedValue({
      questionnaire_version: "2026-07-19.v5",
      participant_role: "C",
      response_scope: "human_only",
      scale: { min: 1, max: 5 },
      blocks: {
        human_only: [{
          id: "q01", construct: "reflection", reverse: false, original: true,
          source: "test", en: "My opinion was reflected.", ja: "意見が反映された。",
        }],
        ai: [],
      },
      preference: null,
      response: null,
    });
    vi.mocked(api.submitQuestionnaire).mockResolvedValue({ response: {} as never });

    render(<ParticipantPage routeCode="DEF456" />);

    expect(await screen.findByText(/human-only round you just completed/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Human-only round" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "AI round" })).not.toBeInTheDocument();
    expect(screen.queryByText(/which facilitator would you prefer/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("5"));
    fireEvent.click(screen.getByRole("button", { name: "Submit questionnaire" }));
    await waitFor(() => expect(api.submitQuestionnaire).toHaveBeenCalledWith(
      { q01: 5 }, {}, null, "",
    ));
  });
});
