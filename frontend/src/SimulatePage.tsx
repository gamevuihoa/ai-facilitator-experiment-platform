import { FormEvent, useEffect, useRef, useState } from "react";
import { listSimulations, websocketUrl } from "./api";
import { navigate } from "./navigation";
import { MUCA_TOPIC_PRESETS } from "./topics";
import type { SimulationListItem, SimulationTranscriptItem } from "./types";

type RunStatus = "idle" | "running" | "done" | "error";

interface SummaryData {
  message_counts: Record<string, number>;
  interventions: {
    judge_calls: number;
    stay_silent: number;
    respond_decisions: number;
    delivered_responses: number;
    by_type: Record<string, number>;
  };
  turn_transitions: Record<string, number>;
}

const DEFAULT_PRESET = MUCA_TOPIC_PRESETS[5]; // JP Topic-J1

export default function SimulatePage() {
  const [view, setView] = useState<"config" | "run">("config");
  const [condition, setCondition] = useState<"facilitator" | "human_only">("facilitator");
  const [language, setLanguage] = useState<"en" | "ja">(DEFAULT_PRESET.language || "ja");
  const [topicPreset, setTopicPreset] = useState(DEFAULT_PRESET.id);
  const [topic, setTopic] = useState(DEFAULT_PRESET.topic);
  const [turns, setTurns] = useState(12);
  const [warmup, setWarmup] = useState(2);
  const [cooldown, setCooldown] = useState(3);
  const [minGap, setMinGap] = useState(0);

  const [status, setStatus] = useState<RunStatus>("idle");
  const [statusMessage, setStatusMessage] = useState("");
  const [transcript, setTranscript] = useState<SimulationTranscriptItem[]>([]);
  const [summary, setSummary] = useState<SummaryData | null>(null);
  const [simulations, setSimulations] = useState<SimulationListItem[]>([]);
  const socketRef = useRef<WebSocket | null>(null);
  const messagesRef = useRef<HTMLDivElement>(null);

  async function refreshList() {
    try {
      const data = await listSimulations();
      setSimulations(data.simulations);
    } catch (error) {
      if ((error as Error).message === "Admin login is required.") navigate("/admin/login");
    }
  }

  useEffect(() => {
    let disposed = false;
    (async () => {
      try {
        const data = await listSimulations();
        if (!disposed) setSimulations(data.simulations);
      } catch (error) {
        if ((error as Error).message === "Admin login is required.") navigate("/admin/login");
      }
    })();
    const socket = socketRef;
    return () => {
      disposed = true;
      socket.current?.close();
    };
  }, []);

  // Scroll only the transcript panel, never the whole page.
  useEffect(() => {
    const el = messagesRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [transcript, summary]);

  function chooseTopicPreset(presetId: string) {
    setTopicPreset(presetId);
    const preset = MUCA_TOPIC_PRESETS.find((item) => item.id === presetId);
    if (preset?.topic) setTopic(preset.topic);
    if (preset?.language) setLanguage(preset.language);
    else if (preset?.topic) setLanguage("en");
  }

  function appendTranscript(item: SimulationTranscriptItem) {
    setTranscript((current) => [...current, item]);
  }

  function runSimulation(event: FormEvent) {
    event.preventDefault();
    if (status === "running") return;
    setTranscript([]);
    setSummary(null);
    setStatus("running");
    setStatusMessage("Connecting...");
    setView("run");

    const socket = new WebSocket(websocketUrl("/ws/admin/simulate"));
    socketRef.current = socket;

    socket.onopen = () => {
      setStatusMessage("Starting simulation...");
      socket.send(JSON.stringify({
        condition,
        language,
        topic,
        turns,
        warmup_messages: warmup,
        cooldown_messages: cooldown,
        min_gap_messages: minGap,
      }));
    };

    socket.onmessage = (raw) => {
      const data = JSON.parse(raw.data);
      switch (data.event) {
        case "started":
        case "info":
          if (data.message?.startsWith("---")) break;
          setStatusMessage(data.message || "");
          break;
        case "room":
          setStatusMessage(data.message || `Room ${data.code} created.`);
          break;
        case "initial_opinion":
          appendTranscript({ kind: "opinion", label: data.label, content: data.content });
          break;
        case "message":
          appendTranscript({ kind: "message", label: data.sender, sequence: data.sequence, content: data.content });
          break;
        case "summary":
          setSummary(data.data);
          break;
        case "done":
          setStatusMessage(data.message || "Done.");
          break;
        case "error":
          setStatus("error");
          setStatusMessage(data.message || "Simulation error.");
          break;
        case "finished":
          setStatus((current) => (current === "error" ? current : "done"));
          void refreshList();
          break;
        default:
          break;
      }
    };

    socket.onerror = () => {
      setStatus("error");
      setStatusMessage("WebSocket connection failed.");
    };
    socket.onclose = () => {
      setStatus((current) => (current === "running" ? "done" : current));
    };
  }

  function stopSimulation() {
    socketRef.current?.close();
    setStatus("idle");
    setStatusMessage("Stopped.");
  }

  async function downloadSimulation(code: string, kind: "summary" | "export") {
    const path = kind === "summary" ? "summary.json" : "export.json";
    const response = await fetch(`/api/admin/simulations/${code}/${path}`, { credentials: "include" });
    if (response.status === 401) { navigate("/admin/login"); return; }
    if (!response.ok) return;
    const blob = await response.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `sim-${code}.${kind}.json`;
    link.click();
    URL.revokeObjectURL(link.href);
  }

  const running = status === "running";
  const warmupLabel = warmup === 0 ? "Off (C may speak immediately)" : `${warmup} messages`;
  const cooldownLabel = cooldown === 0 ? "Off (a move may repeat)" : `${cooldown} messages`;
  const gapLabel = minGap === 0 ? "Off (C may reply every turn)" : String(minGap);

  if (view === "config") {
    return (
      <section className="sim-config stack">
        <div className="card stack">
          <p className="eyebrow">Simulation</p>
          <h2>Simulate experiment</h2>
          <p className="hint">
            Two or three LLM personas discuss the topic through the real pipeline, so you can preview and
            tune the facilitator without real participants. Data is saved to a separate simulation database
            and never mixes with real experiments. Each run makes real OpenAI calls (a few cents).
          </p>
          <form onSubmit={runSimulation} className="stack">
            <div className="sim-field-row">
              <label>Condition
                <select value={condition} onChange={(event) => setCondition(event.target.value as "facilitator" | "human_only")}>
                  <option value="facilitator">AI-facilitated (2 sim humans + C)</option>
                  <option value="human_only">Human-only (3 sim humans)</option>
                </select>
              </label>
              <label>Chat language
                <select value={language} onChange={(event) => setLanguage(event.target.value as "en" | "ja")}>
                  <option value="en">English</option>
                  <option value="ja">Japanese (日本語)</option>
                </select>
              </label>
            </div>
            <label>Topic preset
              <select value={topicPreset} onChange={(event) => chooseTopicPreset(event.target.value)}>
                {MUCA_TOPIC_PRESETS.map((preset) => <option key={preset.id} value={preset.id}>{preset.label}</option>)}
              </select>
            </label>
            <label>Topic (full text)
              <textarea
                className="topic-full"
                value={topic}
                onChange={(event) => { setTopic(event.target.value); setTopicPreset("custom"); }}
              />
            </label>
            <label>Participant turns: <strong>{turns}</strong>
              <input type="range" min={2} max={30} value={turns} onChange={(event) => setTurns(Number(event.target.value))} />
            </label>
            {condition === "facilitator" && (
              <>
                <label>Warm-up before C first speaks: <strong>{warmupLabel}</strong>
                  <input type="range" min={0} max={10} value={warmup} onChange={(event) => setWarmup(Number(event.target.value))} />
                </label>
                <label>Cool-down before the same move repeats: <strong>{cooldownLabel}</strong>
                  <input type="range" min={0} max={10} value={cooldown} onChange={(event) => setCooldown(Number(event.target.value))} />
                </label>
                <label>Min participant messages between interventions: <strong>{gapLabel}</strong>
                  <input type="range" min={0} max={10} value={minGap} onChange={(event) => setMinGap(Number(event.target.value))} />
                </label>
                <p className="hint">MUCA-style pacing (no total cap): warm-up lets A and B start on their own, cool-down stops C from repeating the same facilitation move, and the gap spaces out C's turns. Set any to 0 to disable it.</p>
              </>
            )}
            <button className="primary">Run simulation</button>
            <button type="button" onClick={() => navigate("/admin")}>Back to admin</button>
          </form>
        </div>

        <div className="card stack">
          <div className="room-heading"><strong>Past simulations</strong><button type="button" onClick={() => void refreshList()}>Refresh</button></div>
          {simulations.length === 0 && <p className="muted">No simulations yet.</p>}
          {simulations.map((sim) => (
            <div key={sim.code} className="final-answer">
              <strong>{sim.code}</strong> · {sim.condition} · {sim.language} · {sim.status}
              <p className="muted">{sim.message_count} messages, {sim.judge_count} judge calls · {new Date(sim.created_at).toLocaleString()}</p>
              <div className="actions">
                <button type="button" onClick={() => void downloadSimulation(sim.code, "summary")}>Summary</button>
                <button type="button" onClick={() => void downloadSimulation(sim.code, "export")}>Export</button>
              </div>
            </div>
          ))}
        </div>
      </section>
    );
  }

  return (
    <section className="sim-run">
      <div className="card sim-run-header">
        <div>
          <p className="eyebrow">Simulation · {condition} · {language} · {turns} turns
            {condition === "facilitator" ? ` · warmup ${warmup} · cooldown ${cooldown} · gap ${minGap}` : ""}</p>
          <p className={`connection ${running ? "reconnecting" : status === "error" ? "disconnected" : "connected"}`}>{statusMessage || status}</p>
        </div>
        <div className="actions">
          {running && <button type="button" onClick={stopSimulation}>Stop</button>}
          {!running && <button type="button" onClick={() => { setView("config"); void refreshList(); }}>New simulation</button>}
        </div>
      </div>
      <div className="card chat sim-transcript">
        <div className="messages" ref={messagesRef}>
          {transcript.length === 0 && running && <p className="muted">Waiting for the first messages...</p>}
          {transcript.map((item, index) => (
            item.kind === "info" ? (
              <p key={index} className="muted">{item.content}</p>
            ) : (
              <article key={index} className={item.label === "C" ? "moderator" : ""}>
                <div>
                  <strong>{item.label}{item.kind === "opinion" ? " (initial opinion)" : ""}</strong>
                  {item.sequence !== undefined && <time>#{item.sequence}</time>}
                </div>
                <p>{item.content}</p>
              </article>
            )
          ))}
          {summary && (
            <div className="preview">
              <strong>Summary</strong>
              <p>Messages: {Object.entries(summary.message_counts).map(([k, v]) => `${k}=${v}`).join(", ")}</p>
              <p>Judge calls: {summary.interventions.judge_calls} (silent {summary.interventions.stay_silent}, respond {summary.interventions.respond_decisions}, delivered {summary.interventions.delivered_responses})</p>
              <p>Intervention types: {Object.entries(summary.interventions.by_type).map(([k, v]) => `${k}=${v}`).join(", ") || "none"}</p>
              <p>Turn transitions: {Object.entries(summary.turn_transitions).map(([k, v]) => `${k}:${v}`).join(", ")}</p>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
