import type { FinalAnswer, Message, Room } from "./types";

export type ParticipantSocketEvent =
  | { type: "message"; message: Message }
  | { type: "room_state"; room: Room }
  | { type: "initial_opinion"; participant: string; updated_at: string }
  | { type: "final_answer"; final_answer: FinalAnswer | null }
  | { type: "error" | "ai_error"; message: string };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isMessage(value: unknown): value is Message {
  return isRecord(value)
    && Number.isInteger(value.sequence)
    && typeof value.sender_label === "string"
    && typeof value.content === "string"
    && typeof value.created_at === "string";
}

function isRoom(value: unknown): value is Room {
  return isRecord(value)
    && typeof value.code === "string"
    && typeof value.topic === "string"
    && (value.status === "waiting" || value.status === "active" || value.status === "closed");
}

function isFinalAnswer(value: unknown): value is FinalAnswer {
  return isRecord(value)
    && typeof value.content === "string"
    && typeof value.version === "number"
    && (value.status === "draft" || value.status === "finalized" || value.status === "draft_unconfirmed")
    && Array.isArray(value.required_confirmations)
    && Array.isArray(value.confirmations);
}

export function parseParticipantSocketEvent(raw: unknown): ParticipantSocketEvent | null {
  try {
    const value = typeof raw === "string" ? JSON.parse(raw) : raw;
    if (!isRecord(value) || typeof value.type !== "string") return null;
    if (value.type === "message" && isMessage(value.message)) {
      return { type: "message", message: value.message };
    }
    if (value.type === "room_state" && isRoom(value.room)) {
      return { type: "room_state", room: value.room };
    }
    if (value.type === "initial_opinion"
      && typeof value.participant === "string"
      && typeof value.updated_at === "string") {
      return { type: "initial_opinion", participant: value.participant, updated_at: value.updated_at };
    }
    if (value.type === "final_answer" && (value.final_answer === null || isFinalAnswer(value.final_answer))) {
      return { type: "final_answer", final_answer: value.final_answer };
    }
    if ((value.type === "error" || value.type === "ai_error") && typeof value.message === "string") {
      return { type: value.type, message: value.message };
    }
  } catch (parseError) {
    console.error("Ignored invalid participant WebSocket event.", parseError);
  }
  return null;
}
