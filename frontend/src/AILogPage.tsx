import { useEffect, useMemo, useRef, useState } from "react";
import { adminRequest, websocketUrl } from "./api";
import { navigate } from "./navigation";
import { formatMessageTime } from "./time";
import type { AILogEntry } from "./types";

type ConnectionState = "connected" | "reconnecting" | "disconnected";

function mergeEntries(current: AILogEntry[], incoming: AILogEntry[]) {
  const bySequence = new Map(current.map((entry) => [entry.sequence, entry]));
  incoming.forEach((entry) => bySequence.set(entry.sequence, entry));
  return [...bySequence.values()].sort((a, b) => a.sequence - b.sequence).slice(-1000);
}

function hasDetails(entry: AILogEntry) {
  return Object.keys(entry.details || {}).length > 0;
}

export default function AILogPage() {
  const [entries, setEntries] = useState<AILogEntry[]>([]);
  const [connection, setConnection] = useState<ConnectionState>("reconnecting");
  const [error, setError] = useState("");
  const [authRequired, setAuthRequired] = useState(false);
  const [roomFilter, setRoomFilter] = useState("");
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const logRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const previousTitle = document.title;
    document.title = "AI Live Log";
    let disposed = false;
    let socket: WebSocket | null = null;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (disposed) return;
      setConnection("reconnecting");
      socket = new WebSocket(websocketUrl("/ws/admin/ai-log"));
      socket.onopen = () => {
        if (disposed) return;
        setConnection("connected");
        setError("");
        setAuthRequired(false);
      };
      socket.onmessage = (event) => {
        try {
          const payload = JSON.parse(String(event.data)) as {
            type?: string;
            entries?: AILogEntry[];
            entry?: AILogEntry;
          };
          if (payload.type === "snapshot" && Array.isArray(payload.entries)) {
            setEntries((current) => mergeEntries(current, payload.entries || []));
          } else if (payload.type === "ai_log" && payload.entry) {
            setEntries((current) => mergeEntries(current, [payload.entry as AILogEntry]));
          }
        } catch (parseError) {
          console.warn("Ignored malformed AI log frame.", parseError);
        }
      };
      socket.onerror = () => {
        if (!disposed) setError("AI log connection failed.");
      };
      socket.onclose = (event) => {
        if (disposed) return;
        if (event.code === 1008) {
          setConnection("disconnected");
          setError("Admin login is required. Log in again from the admin page.");
          setAuthRequired(true);
          return;
        }
        setConnection("reconnecting");
        reconnectTimer = window.setTimeout(connect, 1000);
      };
    };

    void adminRequest("/api/admin/session")
      .then(() => {
        if (!disposed) connect();
      })
      .catch(() => {
        if (disposed) return;
        setConnection("disconnected");
        setError("Admin login is required. Log in again from the admin page.");
        setAuthRequired(true);
      });
    return () => {
      disposed = true;
      document.title = previousTitle;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, []);

  const visibleEntries = useMemo(() => {
    const room = roomFilter.trim().toUpperCase();
    return entries.filter((entry) => (
      (!room || (entry.room_code || "GLOBAL").toUpperCase().includes(room))
      && (!errorsOnly || entry.level === "error")
    ));
  }, [entries, errorsOnly, roomFilter]);

  useEffect(() => {
    if (!autoScroll || !logRef.current) return;
    logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [autoScroll, visibleEntries]);

  return (
    <section className="ai-log-page">
      <div className="ai-log-heading">
        <div>
          <p className="eyebrow">Admin diagnostics</p>
          <h1>AI live log</h1>
          <p className="muted">Opening, MUCA Judge, fixed-brief loading, response generation, delivery, and errors.</p>
        </div>
        <span className={`connection ${connection}`}>{connection}</span>
      </div>

      <div className="ai-log-toolbar">
        <label>Room filter<input value={roomFilter} onChange={(event) => setRoomFilter(event.target.value)} placeholder="ABC123" /></label>
        <label className="check-row"><input type="checkbox" checked={errorsOnly} onChange={(event) => setErrorsOnly(event.target.checked)} />Errors only</label>
        <label className="check-row"><input type="checkbox" checked={autoScroll} onChange={(event) => setAutoScroll(event.target.checked)} />Follow latest</label>
        <button type="button" onClick={() => setEntries([])}>Clear view</button>
      </div>

      {error && <p className="error">{error}</p>}
      {authRequired && (
        <button type="button" onClick={() => navigate("/admin/login")}>
          Open Admin login
        </button>
      )}
      <div className="ai-log-stream" ref={logRef} aria-live="polite">
        {visibleEntries.length === 0 && <p className="ai-log-empty">Waiting for AI activity...</p>}
        {visibleEntries.map((entry) => (
          <article className={`ai-log-entry ${entry.level}`} key={entry.sequence}>
            <div className="ai-log-meta">
              <time>{formatMessageTime(entry.created_at, "en-US")}</time>
              <code>{entry.room_code || "GLOBAL"}</code>
              <strong>{entry.stage}</strong>
              {entry.ai_event_id && <span>event #{entry.ai_event_id}</span>}
            </div>
            <p>{entry.message}</p>
            {hasDetails(entry) && <details><summary>Details</summary><pre>{JSON.stringify(entry.details, null, 2)}</pre></details>}
          </article>
        ))}
      </div>
    </section>
  );
}
