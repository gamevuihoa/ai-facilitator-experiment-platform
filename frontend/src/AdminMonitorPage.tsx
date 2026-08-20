import { FormEvent, useEffect, useRef, useState } from "react";
import { adminRequest, websocketUrl } from "./api";
import Countdown from "./Countdown";
import { mergeMessages } from "./messageUtils";
import { navigate } from "./navigation";
import { formatMessageTime } from "./time";
import type { AdminMessage, AdminRoom, RoomFinalAnswer, RoomInitialOpinion, RoomQuestionnaireResponse } from "./types";

interface AdminMonitorPageProps {
  routeCode: string;
}

type ConnectionStatus = "connected" | "reconnecting" | "disconnected";

const connectionLabel: Record<ConnectionStatus, string> = {
  connected: "Connected",
  reconnecting: "Reconnecting",
  disconnected: "Disconnected",
};

function roleClass(label: string) {
  return ["A", "B", "C"].includes(label) ? `role-${label.toLowerCase()}` : "";
}

export default function AdminMonitorPage({ routeCode }: AdminMonitorPageProps) {
  const [room, setRoom] = useState<AdminRoom | null>(null);
  const [finalAnswers, setFinalAnswers] = useState<RoomFinalAnswer[]>([]);
  const [initialOpinions, setInitialOpinions] = useState<RoomInitialOpinion[]>([]);
  const [postOpinions, setPostOpinions] = useState<RoomInitialOpinion[]>([]);
  const [questionnaires, setQuestionnaires] = useState<RoomQuestionnaireResponse[]>([]);
  const [messages, setMessages] = useState<AdminMessage[]>([]);
  const [reminder, setReminder] = useState("");
  const [error, setError] = useState("");
  const [connection, setConnection] = useState<ConnectionStatus>("disconnected");
  const socketRef = useRef<WebSocket | null>(null);
  const latestSequenceRef = useRef(0);
  const messagesRef = useRef<HTMLDivElement>(null);

  function addMessages(incoming: AdminMessage[]) {
    if (!incoming.length) return;
    latestSequenceRef.current = Math.max(latestSequenceRef.current, ...incoming.map((item) => item.sequence));
    setMessages((current) => mergeMessages(current, incoming));
  }

  async function syncMessages(roomCode: string, startSequence = latestSequenceRef.current) {
    let after = startSequence;
    let hasMore = true;
    while (hasMore) {
      const page = await adminRequest<{ messages: AdminMessage[]; next_after_sequence: number; has_more: boolean }>(
        `/api/admin/rooms/${roomCode}/messages?after_sequence=${after}&limit=200`,
      );
      addMessages(page.messages);
      after = page.next_after_sequence;
      hasMore = page.has_more;
    }
  }

  async function refreshMonitor(roomCode: string) {
    const data = await adminRequest<{
      room: AdminRoom;
      final_answers: RoomFinalAnswer[];
      initial_opinions: RoomInitialOpinion[];
      post_opinions: RoomInitialOpinion[];
      questionnaire_responses: RoomQuestionnaireResponse[];
    }>(`/api/admin/rooms/${roomCode}/monitor`);
    setRoom(data.room);
    setFinalAnswers(data.final_answers);
    setInitialOpinions(data.initial_opinions);
    setPostOpinions(data.post_opinions);
    setQuestionnaires(data.questionnaire_responses);
  }

  useEffect(() => {
    let disposed = false;
    latestSequenceRef.current = 0;
    (async () => {
      try {
        await refreshMonitor(routeCode);
        if (disposed) return;
        setMessages([]);
        await syncMessages(routeCode, 0);
      } catch (loadError) {
        if (disposed) return;
        if ((loadError as Error).message === "Admin login is required.") {
          navigate("/admin/login");
          return;
        }
        setError((loadError as Error).message);
      }
    })();
    const interval = window.setInterval(() => {
      if (!disposed) void refreshMonitor(routeCode).catch(() => undefined);
    }, 5000);
    return () => {
      disposed = true;
      window.clearInterval(interval);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeCode]);

  useEffect(() => {
    let disposed = false;
    let attempt = 0;
    let reconnectTimer: number | undefined;
    const delays = [1000, 2000, 4000, 8000, 10000];

    function connect() {
      if (disposed) return;
      setConnection(attempt === 0 ? "reconnecting" : "disconnected");
      const socket = new WebSocket(websocketUrl(`/ws/admin/rooms/${routeCode}`));
      socketRef.current = socket;
      socket.onopen = () => {
        attempt = 0;
        setConnection("connected");
        void syncMessages(routeCode);
      };
      socket.onmessage = (event) => {
        let data: { type?: string; message?: AdminMessage; room?: AdminRoom };
        try {
          data = JSON.parse(event.data) as typeof data;
        } catch {
          return;
        }
        if (data.type === "message" && data.message) addMessages([data.message]);
        if (data.type === "room_state" && data.room) setRoom(data.room);
        if (data.type && ["final_answer", "initial_opinion", "post_opinion", "questionnaire"].includes(data.type)) {
          void refreshMonitor(routeCode).catch(() => undefined);
        }
      };
      socket.onclose = () => {
        if (disposed) return;
        setConnection("reconnecting");
        const delay = delays[Math.min(attempt, delays.length - 1)];
        attempt += 1;
        reconnectTimer = window.setTimeout(connect, delay);
      };
      socket.onerror = () => socket.close();
    }

    connect();
    return () => {
      disposed = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      socketRef.current?.close();
      socketRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeCode]);

  useEffect(() => {
    const container = messagesRef.current;
    if (container) container.scrollTop = container.scrollHeight;
  }, [messages]);

  async function sendReminder(event: FormEvent) {
    event.preventDefault();
    if (!reminder.trim()) return;
    try {
      await adminRequest(`/api/admin/rooms/${routeCode}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: reminder.trim() }),
      });
      setReminder("");
      setError("");
    } catch (sendError) {
      setError((sendError as Error).message);
    }
  }

  if (!room) {
    return (
      <section className="card narrow">
        <p className="eyebrow">Admin monitor</p>
        <h2>Loading room {routeCode}...</h2>
        {error && <p className="error">{error}</p>}
      </section>
    );
  }

  const canSend = room.discussion_phase
    ? room.discussion_phase === "discussion"
    : room.status === "active" && Boolean(room.started_at);
  return (
    <section className="discussion-layout">
      <aside className="card room-panel">
        <p className="eyebrow">Admin monitor</p>
        <h2>Room {room.code}</h2>
        <p className={`connection ${connection}`}>{connectionLabel[connection]}</p>
        <p><span className={`status ${room.status}`}>{room.status}</span></p>
        <Countdown
          startedAt={room.started_at}
          durationSeconds={room.discussion_duration_seconds || 900}
          status={room.status}
        />
        <h3>Topic</h3><p>{room.topic}</p>
        <h3>Participants</h3>
        {room.participants?.map((item) => <p className={`participant-role ${roleClass(item.public_id)}`} key={item.public_id}>{item.public_id} ({item.display_name})</p>)}
        {room.condition === "facilitator" && <p className="participant-role role-c">C (AI)</p>}
        <h3>Initial opinions</h3>
        {initialOpinions.length === 0 && <p className="muted">No initial opinion has been submitted yet.</p>}
        {initialOpinions.map((opinion) => (
          <article key={`opinion-${opinion.public_id}`} className="final-answer">
            <strong>{opinion.public_id} ({opinion.display_name})</strong>
            <p>{opinion.content}</p>
            <small className="muted">Updated {new Date(opinion.updated_at).toLocaleTimeString("en-US")}</small>
          </article>
        ))}
        <h3>Post-discussion opinions</h3>
        {postOpinions.length === 0 && <p className="muted">No post-discussion opinion yet.</p>}
        {postOpinions.map((opinion) => (
          <article key={`post-${opinion.public_id}`} className="final-answer">
            <strong>{opinion.public_id} ({opinion.display_name})</strong>
            <p>{opinion.content}</p>
            <small className="muted">Updated {new Date(opinion.updated_at).toLocaleTimeString("en-US")}</small>
          </article>
        ))}
        <h3>Shared final answer</h3>
        {finalAnswers.length === 0 && <p className="muted">No final answer has been submitted yet.</p>}
        {finalAnswers.map((answer) => (
          <article key={answer.public_id} className="final-answer">
            <strong>{answer.public_id} ({answer.display_name})</strong>
            <p>{answer.content}</p>
            <p className="muted">Status: {answer.status} · version {answer.version}</p>
            <small className="muted">Updated {new Date(answer.updated_at).toLocaleTimeString("en-US")}</small>
          </article>
        ))}
        <h3>Questionnaires</h3>
        {questionnaires.length === 0 && <p className="muted">No questionnaire has been submitted yet.</p>}
        {questionnaires.map((response) => (
          <article key={`questionnaire-${response.public_id}`} className="final-answer">
            <strong>{response.public_id} ({response.display_name})</strong>
            <p>
              Human-only: {Object.entries(response.human_answers)
                .map(([item, value]) => `${item}: ${value}`)
                .join(", ")}
            </p>
            {Object.keys(response.ai_answers).length > 0 && <p>AI: {Object.entries(response.ai_answers).map(([item, value]) => `${item}: ${value}`).join(", ")}</p>}
            <p>Scope: {response.response_scope}</p>
            {response.facilitator_preference && <p>Preference: {response.facilitator_preference}</p>}
            {response.comment && <p className="muted">{response.comment}</p>}
            <small className="muted">Updated {new Date(response.updated_at).toLocaleTimeString("en-US")}</small>
          </article>
        ))}
        <button type="button" onClick={() => navigate("/admin")}>Back to admin</button>
      </aside>
      <div className="card chat">
        <div className="messages" ref={messagesRef}>
          {messages.map((item) => (
            <article
              key={item.sequence}
              className={[item.sender_label === "Moderator" ? "moderator" : "", roleClass(item.sender_label)].filter(Boolean).join(" ")}
            >
              <div>
                <strong>{item.sender_label}</strong>
                <time>{formatMessageTime(item.created_at, "en-US")}</time>
              </div>
              <p>{item.content}</p>
              {(item.citations?.length ?? 0) > 0 && <div className="citation-links">{item.citations?.map((citation) => <a key={`${citation.id}-${citation.url}`} href={citation.url} target="_blank" rel="noreferrer">[{citation.id}] {citation.title}</a>)}</div>}
            </article>
          ))}
        </div>
        <form onSubmit={sendReminder} className="composer">
          <input
            disabled={!canSend}
            value={reminder}
            onChange={(event) => setReminder(event.target.value)}
            placeholder={canSend ? "Send a reminder as Moderator..." : "This room is closed."}
          />
          <button className="primary" disabled={!canSend}>Send</button>
        </form>
        {error && <p className="error">{error}</p>}
      </div>
    </section>
  );
}
