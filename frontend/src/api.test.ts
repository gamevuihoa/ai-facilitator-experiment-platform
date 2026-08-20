import { afterEach, describe, expect, it, vi } from "vitest";
import { adminLogin, joinRoom, loadMessages, loadRoom } from "./api";

afterEach(() => {
  vi.restoreAllMocks();
});

function mockJson(body: unknown = {}) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
}

describe("cookie-authenticated API", () => {
  it("always includes browser credentials", async () => {
    const fetchMock = mockJson({ authenticated: true });
    await adminLogin("researcher", "password");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/admin/login",
      expect.objectContaining({ credentials: "include" }),
    );
  });

  it("never puts participant tokens in room or WebSocket-facing URLs", async () => {
    const fetchMock = mockJson({ room: {}, participant: {} });
    await loadRoom("ABC123");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/rooms/ABC123");
    expect(String(fetchMock.mock.calls[0][0])).not.toContain("token");
  });

  it("uses sequence pagination for missed messages", async () => {
    const fetchMock = mockJson({ messages: [], next_after_sequence: 42, has_more: false });
    await loadMessages("ABC123", 42, 100);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/rooms/ABC123/messages?after_sequence=42&limit=100");
  });

  it("join response does not require a token field", async () => {
    const fetchMock = mockJson({ participant: { public_id: "A" }, room: { code: "ABC123" } });
    const result = await joinRoom("ABC123", "Alice");
    expect(result).not.toHaveProperty("token");
    expect(String(fetchMock.mock.calls[0][1]?.body)).not.toContain("token");
    expect(String(fetchMock.mock.calls[0][1]?.body)).not.toContain("consented");
  });
});
