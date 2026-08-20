import { FormEvent, useEffect, useState } from "react";
import { adminLogout, adminRequest } from "./api";
import Countdown from "./Countdown";
import { navigate } from "./navigation";
import type { AIPreview, AdminRoom, ExperimentGroup, RoomStatus, TopicResearchBrief } from "./types";

interface AIStatus { ai_model: string; ai_ready: boolean; }

const statusLabel: Record<RoomStatus, string> = { waiting: "Waiting", active: "Active", closed: "Closed" };
const conditionLabel: Record<string, string> = {
  facilitator: "AI facilitator: A + B + C (AI)",
  human_only: "Human-only: A + B + C (human)",
};

function savedAtLabel(value: string | null) {
  if (!value) return "Not saved yet";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Not saved yet" : date.toLocaleString();
}

function previewText(preview: AIPreview) {
  const sentences = preview.response?.sentences;
  if (!sentences?.length) return preview.response_text;
  return sentences.map((sentence) => typeof sentence === "string" ? sentence : sentence.text).join(" ");
}

export default function AdminPage() {
  const [groups, setGroups] = useState<ExperimentGroup[]>([]);
  const [previews, setPreviews] = useState<Record<string, AIPreview | null>>({});
  const [aiStatus, setAIStatus] = useState<AIStatus | null>(null);
  const [topicBriefs, setTopicBriefs] = useState<TopicResearchBrief[]>([]);
  const [experimentName, setExperimentName] = useState("Main experiment");
  const [dataClassification, setDataClassification] = useState<"test" | "main">("test");
  const [aiMode, setAiMode] = useState<"oz_ai" | "muca_ai">("muca_ai");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busyRooms, setBusyRooms] = useState<string[]>([]);

  async function refresh() {
    try {
      const [groupData, statusData, briefData] = await Promise.all([
        adminRequest<ExperimentGroup[]>("/api/admin/groups"),
        adminRequest<AIStatus>("/api/health"),
        adminRequest<TopicResearchBrief[]>("/api/admin/topic-briefs"),
      ]);
      const aiRooms = groupData.flatMap((group) => group.rooms).filter((room) => room.ai_mode === "oz_ai");
      const previewEntries = await Promise.all(aiRooms.map(async (room) => [
        room.code,
        await adminRequest<AIPreview | null>(`/api/admin/rooms/${room.code}/ai-preview`),
      ] as const));
      setGroups(groupData);
      setPreviews(Object.fromEntries(previewEntries));
      setAIStatus(statusData);
      setTopicBriefs(briefData);
      setError("");
    } catch (refreshError) {
      if ((refreshError as Error).message === "Admin login is required.") {
        navigate("/admin/login");
        return;
      }
      setError((refreshError as Error).message);
    }
  }

  useEffect(() => {
    const initial = window.setTimeout(() => { void refresh(); }, 0);
    const interval = window.setInterval(() => { void refresh(); }, 2000);
    return () => { window.clearTimeout(initial); window.clearInterval(interval); };
  }, []);

  async function createGroup(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      const group = await adminRequest<ExperimentGroup>("/api/admin/groups", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          experiment_name: experimentName,
          data_classification: dataClassification,
          ai_mode: aiMode,
          language: "ja",
        }),
      });
      setNotice(`${group.code} created in ${group.counterbalance_cell}.`);
      await refresh();
    } catch (createError) {
      setError((createError as Error).message);
    }
  }

  async function prepareBrief(topicId: "J1" | "J2") {
    setError("");
    try {
      await adminRequest(`/api/admin/topic-briefs/${topicId}/prepare`, { method: "POST" });
      setNotice(`${topicId} research brief preparation started.`);
      await refresh();
    } catch (prepareError) {
      setError((prepareError as Error).message);
    }
  }

  async function runRoomAction(code: string, action: () => Promise<unknown>, success: string) {
    if (busyRooms.includes(code)) return;
    setBusyRooms((current) => [...current, code]);
    setError("");
    try {
      await action();
      setNotice(success);
    } catch (actionError) {
      setError((actionError as Error).message);
      throw actionError;
    } finally {
      setBusyRooms((current) => current.filter((item) => item !== code));
      await refresh();
    }
  }

  async function setStatus(room: AdminRoom, status: RoomStatus) {
    const requestStatus = (forceClose = false) => adminRequest(`/api/admin/rooms/${room.code}/status`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status, force_close: forceClose }),
    });
    try {
      await runRoomAction(room.code, () => requestStatus(false), `Round ${room.round_number} ${status}.`);
    } catch (statusError) {
      const message = (statusError as Error).message;
      if (status === "closed" && message.includes("not finalized") && window.confirm(
        "The shared final answer is not finalized. Close this round and preserve the current draft as draft_unconfirmed?",
      )) {
        await runRoomAction(room.code, () => requestStatus(true), `Round ${room.round_number} closed with an unconfirmed draft.`).catch(() => undefined);
      }
    }
  }

  async function logout() {
    await adminLogout().catch(() => undefined);
    navigate("/");
  }

  const briefsReady = topicBriefs.length === 2
    && topicBriefs.every((brief) => brief.status === "ready" || brief.status === "locked");


  return (
    <section className="admin-grid">
      <form onSubmit={createGroup} className="card stack">
        <p className="eyebrow">Admin controls</p>
        <h2>Create experiment group</h2>
        {aiStatus && <div className="ai-status real"><strong>OpenAI connected</strong><span>{aiStatus.ai_model}</span></div>}
        <label>Experiment name<input value={experimentName} onChange={(event) => setExperimentName(event.target.value)} required /></label>
        <label>Data classification<select value={dataClassification} onChange={(event) => setDataClassification(event.target.value as "test" | "main")}><option value="test">Test</option><option value="main">Main experiment</option></select></label>
        <label>AI mode<select value={aiMode} onChange={(event) => setAiMode(event.target.value as "oz_ai" | "muca_ai")}><option value="muca_ai">MUCA AI</option><option value="oz_ai">OZ AI</option></select></label>
        <section className="brief-controls" aria-label="Fixed web research briefs">
          <div><strong>Fixed web research briefs</strong><span className={`status ${briefsReady ? "ready" : "pending"}`}>{briefsReady ? "Ready" : "Required"}</span></div>
          <p className="hint">Prepare J1 and J2 once. New groups freeze the same snapshots, and C does not search the web during discussion.</p>
          {topicBriefs.map((brief) => (
            <div className="brief-row" key={brief.topic_id}>
              <div><strong>{brief.topic_id}</strong><span className={`status ${brief.status}`}>{brief.status}</span></div>
              {brief.brief?.facts.map((fact, factIndex) => (
                <div className="brief-fact" key={`${brief.topic_id}-fact-${factIndex}`}>
                  <p><span className="brief-context japan_practical">日本の実用情報</span>{fact.text}</p>
                  <div className="citation-links">
                    {brief.sources.filter((source) => fact.source_ids.includes(source.id)).map((source) => (
                      <a key={source.id || source.url} href={source.url} target="_blank" rel="noreferrer">
                        {source.id}
                      </a>
                    ))}
                  </div>
                </div>
              ))}
              {brief.sources.length > 0 && <div className="citation-links">{brief.sources.map((source) => <a key={source.id || source.url} href={source.url} target="_blank" rel="noreferrer">{source.title}</a>)}</div>}
              {brief.error && <p className="error">{brief.error}</p>}
              {(brief.status === "missing" || brief.status === "error" || brief.status === "ready") && !brief.locked_at && <button type="button" onClick={() => void prepareBrief(brief.topic_id)}>{brief.status === "missing" ? "Prepare" : "Retry"}</button>}
            </div>
          ))}
        </section>
        <button className="primary" disabled={!briefsReady}>Create group</button>
        <button type="button" onClick={() => void refresh()}>Refresh</button>
        <button type="button" onClick={() => window.open("/admin/ai-log", "_blank", "noopener,noreferrer")}>Open AI live log</button>
        <button type="button" onClick={() => navigate("/admin/simulate")}>Simulate experiment</button>
        <button type="button" onClick={() => void logout()}>Log out</button>
        {notice && <p className="success">{notice}</p>}
        {error && <p className="error">{error}</p>}
      </form>

      <div className="room-list">
        {groups.map((group) => (
          <article className="card group-card" key={group.code}>
            <div className="room-heading">
              <div><p className="eyebrow">{group.experiment_name} / {group.data_classification === "main" ? "MAIN" : "TEST"} / {group.counterbalance_cell}</p><h2>{group.code}</h2></div>
              <span className="status">{group.ai_mode === "muca_ai" ? "MUCA" : "OZ"}</span>
            </div>
            <section className="invite-strip" aria-label="Participant invite cards">
              {group.invite_cards.map((card) => (
                <div key={card.invite_code} className="invite-card">
                  <strong>Role {card.role}</strong><code>{card.invite_code}</code>
                  <small>{card.role === "A" ? "Both rounds / recorder" : card.role === "B" ? "Both rounds" : "Human-only round"}</small>
                  <span>{card.consented_at ? `Joined: ${card.display_name}` : "Not joined"}</span>
                </div>
              ))}
            </section>

            <div className="linked-rounds">
              {group.rooms.map((room) => {
                const preview = previews[room.code];
                const busy = busyRooms.includes(room.code) || room.ai_in_progress;
                const ready = preview?.status === "preview_ready";
                const previousRound = group.rooms.find((item) => item.round_number === 1);
                const rosterReady = room.participant_count === room.capacity
                  && room.initial_opinion_count === room.capacity;
                const orderReady = room.round_number === 1
                  || (previousRound?.status === "closed" && previousRound.post_opinion_count === previousRound.capacity);
                const readyToStart = rosterReady && orderReady;
                return (
                  <section className="round-row" key={room.code}>
                    <div className="round-main">
                      <div className="room-heading"><h3>Round {room.round_number}: {room.topic_id}</h3><span className={`status ${room.discussion_phase || room.status}`}>{room.discussion_phase === "opening" ? "Opening" : statusLabel[room.status]}</span></div>
                      <p>{conditionLabel[room.condition || "facilitator"]}</p>
                      <dl>
                        <dt>Room</dt><dd>{room.code}</dd>
                        <dt>Participants</dt><dd>{room.participant_count}/{room.capacity}</dd>
                        <dt>Initial opinions</dt><dd>{room.initial_opinion_count}/{room.capacity}</dd>
                        <dt>Post opinions</dt><dd>{room.post_opinion_count}/{room.capacity}</dd>
                        <dt>Final answer</dt><dd>{room.final_answer_status || "not started"}</dd>
                      </dl>
                      <Countdown startedAt={room.started_at} durationSeconds={room.discussion_duration_seconds || 900} status={room.status} />
                    </div>
                    {preview && <div className="preview"><strong>C preview</strong><p>{previewText(preview)}</p>{preview.citations?.length > 0 && <div className="citation-links">{preview.citations.map((citation) => <a key={citation.id} href={citation.url} target="_blank" rel="noreferrer">[{citation.id}] {citation.title}</a>)}</div>}{preview.error && <p className="error">{preview.error}</p>}<small>{preview.status}</small></div>}
                    <div className="actions">
                      <button disabled={room.status !== "waiting" || !readyToStart} onClick={() => void setStatus(room, "active")}>Start</button>
                      <button onClick={() => window.open(`/admin/room/${room.code}`, "_blank", "noopener")}>Monitor</button>
                      {room.ai_mode === "oz_ai" && <button disabled={room.discussion_phase !== "discussion" || !room.has_pending_participant_message || busy} onClick={() => void runRoomAction(room.code, () => adminRequest(`/api/admin/rooms/${room.code}/ai-preview`, { method: "POST" }), "C preview generated.").catch(() => undefined)}>Generate C Preview</button>}
                      {room.ai_mode === "oz_ai" && <button className="primary" disabled={!ready || busy} onClick={() => void runRoomAction(room.code, () => adminRequest(`/api/admin/rooms/${room.code}/ai-preview/${preview?.id}/approve`, { method: "POST" }), "C preview sent.").catch(() => undefined)}>Approve &amp; Send</button>}
                      <button disabled={room.status === "closed"} onClick={() => void setStatus(room, "closed")}>Close</button>
                    </div>
                  </section>
                );
              })}
            </div>
            <div className={`export-save ${group.export_status.state}`} aria-live="polite">
              <div>
                <strong>Data autosave</strong>
                <span className={`status ${group.export_status.state}`}>{group.export_status.state}</span>
              </div>
              <code>{group.export_status.directory}</code>
              <small>{savedAtLabel(group.export_status.last_saved_at)}</small>
              {group.export_status.last_error && <p className="error">{group.export_status.last_error}</p>}
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
