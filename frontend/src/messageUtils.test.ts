import { describe, expect, it } from "vitest";
import { mergeMessages } from "./messageUtils";
import type { Message } from "./types";

function message(sequence: number, content: string): Message {
  return {
    id: sequence,
    sequence,
    content,
    sender_label: "A",
    created_at: "2026-06-15T00:00:00+00:00",
  };
}

describe("mergeMessages", () => {
  it("sorts messages and removes HTTP/WebSocket duplicates by sequence", () => {
    const result = mergeMessages(
      [message(2, "old"), message(3, "third")],
      [message(1, "first"), message(2, "new")],
    );
    expect(result.map((item) => item.sequence)).toEqual([1, 2, 3]);
    expect(result[1].content).toBe("new");
  });
});
