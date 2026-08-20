import { describe, expect, it } from "vitest";
import { parseParticipantSocketEvent } from "./realtime";

describe("participant WebSocket event parsing", () => {
  it("accepts a valid message", () => {
    const event = parseParticipantSocketEvent(JSON.stringify({
      type: "message",
      message: { id: 1, sequence: 3, sender_label: "A", content: "hello", created_at: "2026-07-17T23:03:45+00:00" },
    }));
    expect(event).toMatchObject({ type: "message", message: { sequence: 3, content: "hello" } });
  });

  it("ignores malformed JSON and incomplete payloads", () => {
    expect(parseParticipantSocketEvent("{bad json")).toBeNull();
    expect(parseParticipantSocketEvent({ type: "message", message: { sequence: 1 } })).toBeNull();
    expect(parseParticipantSocketEvent({ type: "unknown" })).toBeNull();
  });

  it("accepts a valid room state transition", () => {
    const event = parseParticipantSocketEvent({
      type: "room_state",
      room: { code: "DEF456", topic: "Topic", status: "active" },
    });
    expect(event).toMatchObject({ type: "room_state", room: { status: "active" } });
  });
});
