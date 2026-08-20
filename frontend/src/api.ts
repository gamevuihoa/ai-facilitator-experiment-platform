import type {
  ExperimentGroupSummary, FinalAnswer, InitialOpinion, Message, Participant, QuestionnaireItem,
  QuestionnaireResponse, Room,
} from "./types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { ...init, credentials: "include" });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail || "The request failed.");
  }
  return response.json() as Promise<T>;
}

export function websocketUrl(path: string) {
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  const host = location.port === "5173" ? `${location.hostname}:8100` : location.host;
  return `${protocol}://${host}${path}`;
}

export interface ConsentChecks {
  purpose_understood: boolean;
  procedure_understood: boolean;
  ai_understood: boolean;
  data_understood: boolean;
  withdrawal_understood: boolean;
  consented: boolean;
}

interface ParticipantContext {
  participant: Participant;
  room: Room;
  group: ExperimentGroupSummary | null;
  rounds: Room[];
}

export function joinGroup(inviteCode: string, displayName: string, consent: ConsentChecks) {
  return request<ParticipantContext>("/api/join", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ invite_code: inviteCode, display_name: displayName, ...consent }),
  });
}

export function joinRoom(roomCode: string, displayName: string) {
  return request<ParticipantContext>("/api/join", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room_code: roomCode, display_name: displayName }),
  });
}

export function loadRoom(code: string) {
  return request<ParticipantContext>(`/api/rooms/${code}`);
}

export function loadMessages(code: string, afterSequence = 0, limit = 200) {
  return request<{ messages: Message[]; next_after_sequence: number; has_more: boolean }>(
    `/api/rooms/${code}/messages?after_sequence=${afterSequence}&limit=${limit}`,
  );
}

export function loadInitialOpinion(code: string) {
  return request<{ initial_opinion: InitialOpinion | null }>(`/api/rooms/${code}/initial-opinion`);
}

export function submitInitialOpinion(code: string, content: string) {
  return request<{ initial_opinion: InitialOpinion }>(`/api/rooms/${code}/initial-opinion`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content }),
  });
}

export function loadPostOpinion(code: string) {
  return request<{ post_opinion: InitialOpinion | null }>(`/api/rooms/${code}/post-opinion`);
}

export function submitPostOpinion(code: string, content: string) {
  return request<{ post_opinion: InitialOpinion }>(`/api/rooms/${code}/post-opinion`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content }),
  });
}

export function loadFinalAnswer(code: string) {
  return request<{ final_answer: FinalAnswer | null }>(`/api/rooms/${code}/final-answer`);
}

export function submitFinalAnswer(code: string, content: string) {
  return request<{ final_answer: FinalAnswer }>(`/api/rooms/${code}/final-answer`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content }),
  });
}

export function confirmFinalAnswer(code: string, version: number) {
  return request<{ final_answer: FinalAnswer }>(`/api/rooms/${code}/final-answer/confirm`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ version }),
  });
}

export function finalizeFinalAnswer(code: string, version: number) {
  return request<{ final_answer: FinalAnswer }>(`/api/rooms/${code}/final-answer/finalize`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ version }),
  });
}

export function loadQuestionnaire() {
  return request<{
    questionnaire_version: string;
    participant_role: "A" | "B" | "C";
    response_scope: "paired" | "human_only";
    scale: { min: number; max: number };
    blocks: { human_only: QuestionnaireItem[]; ai: QuestionnaireItem[] };
    preference: { ja: string; en: string; options: Array<"none" | "human" | "ai">; source: string } | null;
    response: QuestionnaireResponse | null;
  }>("/api/participant/questionnaire");
}

export function submitQuestionnaire(
  humanAnswers: Record<string, number>,
  aiAnswers: Record<string, number>,
  facilitatorPreference: "none" | "human" | "ai" | null,
  comment: string,
) {
  return request<{ response: QuestionnaireResponse }>("/api/participant/questionnaire", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      human_answers: humanAnswers,
      ai_answers: aiAnswers,
      facilitator_preference: facilitatorPreference,
      comment,
    }),
  });
}

export function loadNextRound(afterRound: number) {
  return request<{ next_room: Room | null; questionnaire_available: boolean; complete: boolean }>(
    `/api/participant/next-round?after_round=${afterRound}`,
  );
}

export function leaveRoom() {
  return request<{ status: string }>("/api/participant/leave", { method: "POST" });
}

export function adminLogin(username: string, password: string) {
  return request<{ authenticated: boolean }>("/api/admin/login", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username, password }),
  });
}

export function adminRequest<T>(path: string, init?: RequestInit) {
  return request<T>(path, init);
}

export function adminLogout() {
  return adminRequest<{ status: string }>("/api/admin/logout", { method: "POST" });
}

export function listSimulations() {
  return adminRequest<{ running: boolean; simulations: import("./types").SimulationListItem[] }>(
    "/api/admin/simulations",
  );
}
