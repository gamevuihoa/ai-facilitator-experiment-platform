import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import {
  confirmFinalAnswer, finalizeFinalAnswer, joinGroup, leaveRoom, loadFinalAnswer, loadInitialOpinion,
  loadMessages, loadNextRound, loadPostOpinion, loadQuestionnaire, loadRoom, submitFinalAnswer,
  submitInitialOpinion, submitPostOpinion, submitQuestionnaire, websocketUrl,
} from "./api";
import Countdown from "./Countdown";
import { useLanguage, useT } from "./i18n";
import { mergeMessages } from "./messageUtils";
import { navigate } from "./navigation";
import { parseParticipantSocketEvent } from "./realtime";
import { formatMessageTime } from "./time";
import type {
  ExperimentGroupSummary, FinalAnswer, InitialOpinion, Message, Participant, QuestionnaireItem, Room,
} from "./types";

interface ParticipantPageProps { routeCode?: string; }
type ConnectionStatus = "connected" | "reconnecting" | "disconnected";
type CompletionMode = "next" | "questionnaire" | "done" | null;

const connectionKey = {
  connected: "connection_connected",
  reconnecting: "connection_reconnecting",
  disconnected: "connection_disconnected",
} as const;

const emptyConsent = {
  purpose_understood: false,
  procedure_understood: false,
  ai_understood: false,
  data_understood: false,
  withdrawal_understood: false,
  consented: false,
};

function roleClass(label: string) {
  return ["A", "B", "C"].includes(label) ? `role-${label.toLowerCase()}` : "";
}

export default function ParticipantPage({ routeCode }: ParticipantPageProps) {
  const t = useT();
  const { language } = useLanguage();
  const [joined, setJoined] = useState(false);
  const [inviteCode, setInviteCode] = useState("");
  const [code, setCode] = useState(routeCode || "");
  const [name, setName] = useState("");
  const [consent, setConsent] = useState(emptyConsent);
  const [room, setRoom] = useState<Room | null>(null);
  const [group, setGroup] = useState<ExperimentGroupSummary | null>(null);
  const [participant, setParticipant] = useState<Participant | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [message, setMessage] = useState("");
  const [replyTo, setReplyTo] = useState<Message | null>(null);
  const [opinionDraft, setOpinionDraft] = useState("");
  const [submittedOpinion, setSubmittedOpinion] = useState<InitialOpinion | null>(null);
  const [readyBy, setReadyBy] = useState<Record<string, string>>({});
  const [finalDraft, setFinalDraft] = useState("");
  const [sharedAnswer, setSharedAnswer] = useState<FinalAnswer | null>(null);
  const [postDraft, setPostDraft] = useState("");
  const [postDone, setPostDone] = useState(false);
  const [completionMode, setCompletionMode] = useState<CompletionMode>(null);
  const [nextRoom, setNextRoom] = useState<Room | null>(null);
  const [qBlocks, setQBlocks] = useState<{ human_only: QuestionnaireItem[]; ai: QuestionnaireItem[] }>({ human_only: [], ai: [] });
  const [qScale, setQScale] = useState({ min: 1, max: 5 });
  const [qScope, setQScope] = useState<"paired" | "human_only">("paired");
  const [humanAnswers, setHumanAnswers] = useState<Record<string, number>>({});
  const [aiAnswers, setAiAnswers] = useState<Record<string, number>>({});
  const [preference, setPreference] = useState<"none" | "human" | "ai" | "">("");
  const [qComment, setQComment] = useState("");
  const [qDone, setQDone] = useState(false);
  const [error, setError] = useState("");
  const [connection, setConnection] = useState<ConnectionStatus>("disconnected");
  const [restoring, setRestoring] = useState(Boolean(routeCode));
  const socketRef = useRef<WebSocket | null>(null);
  const latestSequenceRef = useRef(0);
  const messagesRef = useRef<HTMLDivElement>(null);

  const allConsent = Object.values(consent).every(Boolean);
  const myConfirmation = sharedAnswer?.confirmations?.some((item) => item.public_id === participant?.public_id);

  function addMessages(incoming: Message[]) {
    if (!incoming.length) return;
    latestSequenceRef.current = Math.max(latestSequenceRef.current, ...incoming.map((item) => item.sequence));
    setMessages((current) => mergeMessages(current, incoming));
  }

  async function syncMessages(roomCode: string, startSequence = latestSequenceRef.current) {
    const incoming = await collectMessages(roomCode, startSequence);
    addMessages(incoming);
  }

  async function collectMessages(roomCode: string, startSequence = 0) {
    let after = startSequence;
    let hasMore = true;
    let collected: Message[] = [];
    while (hasMore) {
      const page = await loadMessages(roomCode, after);
      collected = mergeMessages(collected, page.messages);
      if (page.has_more && page.next_after_sequence <= after) {
        throw new Error("Message pagination did not advance.");
      }
      after = page.next_after_sequence;
      hasMore = page.has_more;
    }
    return collected;
  }

  function resetRoundState() {
    setMessages([]);
    setReplyTo(null);
    setOpinionDraft("");
    setSubmittedOpinion(null);
    setReadyBy({});
    setFinalDraft("");
    setSharedAnswer(null);
    setPostDraft("");
    setPostDone(false);
    setCompletionMode(null);
    setNextRoom(null);
    setQBlocks({ human_only: [], ai: [] });
    setQScope("paired");
    setHumanAnswers({});
    setAiAnswers({});
    setPreference("");
    setQComment("");
    setQDone(false);
    latestSequenceRef.current = 0;
  }

  useEffect(() => {
    if (!routeCode) return;
    let cancelled = false;
    void (async () => {
      try {
        const data = await loadRoom(routeCode);
        if (cancelled) return;
        const [opinion, answer, history] = await Promise.all([
          loadInitialOpinion(routeCode), loadFinalAnswer(routeCode), collectMessages(routeCode, 0),
        ]);
        if (cancelled) return;
        const latestMessage = history[history.length - 1];
        latestSequenceRef.current = latestMessage?.sequence ?? 0;
        setCode(routeCode);
        setRoom(data.room);
        setGroup(data.group);
        setParticipant(data.participant);
        setMessages(history);
        if (opinion.initial_opinion) {
          setSubmittedOpinion(opinion.initial_opinion);
          setOpinionDraft(opinion.initial_opinion.content);
        }
        if (answer.final_answer) {
          setSharedAnswer(answer.final_answer);
          setFinalDraft(answer.final_answer.content);
        }
        setJoined(true);
        setRestoring(false);
      } catch (restoreError) {
        if (cancelled) return;
        setError((restoreError as Error).message);
        setJoined(false);
        setRestoring(false);
        navigate("/participant");
      }
    })();
    return () => { cancelled = true; };
  }, [routeCode]);

  useEffect(() => {
    if (!joined || !code) return;
    let disposed = false;
    let attempt = 0;
    let reconnectTimer: number | undefined;
    const delays = [1000, 2000, 4000, 8000, 10000];
    function connect() {
      if (disposed) return;
      setConnection("reconnecting");
      const socket = new WebSocket(websocketUrl(`/ws/rooms/${code}`));
      socketRef.current = socket;
      socket.onopen = () => {
        attempt = 0;
        setConnection("connected");
        setError("");
        void syncMessages(code).catch((syncError) => setError((syncError as Error).message));
      };
      socket.onmessage = (event) => {
        const data = parseParticipantSocketEvent(event.data);
        if (!data) return;
        if (data.type === "message") addMessages([data.message]);
        if (data.type === "room_state") setRoom(data.room);
        if (data.type === "initial_opinion") setReadyBy((current) => ({ ...current, [data.participant]: data.updated_at }));
        if (data.type === "final_answer") {
          setSharedAnswer(data.final_answer);
          setFinalDraft(data.final_answer?.content || "");
        }
        if (data.type === "error" || data.type === "ai_error") setError(data.message);
      };
      socket.onclose = (event) => {
        if (socketRef.current === socket) socketRef.current = null;
        if (disposed) return;
        if (event.code === 1008) {
          setConnection("disconnected");
          setError("セッションの有効期限が切れました。もう一度参加してください。 / Session expired. Please join again.");
          setJoined(false);
          setRoom(null);
          setGroup(null);
          setParticipant(null);
          setCode("");
          setRestoring(false);
          resetRoundState();
          navigate("/participant");
          return;
        }
        setConnection("reconnecting");
        reconnectTimer = window.setTimeout(connect, delays[Math.min(attempt++, delays.length - 1)]);
      };
      socket.onerror = () => setConnection("reconnecting");
    }
    connect();
    return () => {
      disposed = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      socketRef.current?.close();
      socketRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [code, joined]);

  useEffect(() => {
    const container = messagesRef.current;
    if (container) container.scrollTop = container.scrollHeight;
  }, [messages]);

  useEffect(() => {
    if (!joined || room?.status !== "closed" || !code) return;
    let cancelled = false;
    loadPostOpinion(code).then((data) => {
      if (cancelled || !data.post_opinion) return;
      setPostDraft(data.post_opinion.content);
      setPostDone(true);
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [joined, room?.status, code]);

  useEffect(() => {
    if (!postDone || !room?.round_number) return;
    let cancelled = false;
    loadNextRound(room.round_number).then(async (result) => {
      if (cancelled) return;
      if (result.next_room) {
        setNextRoom(result.next_room);
        setCompletionMode("next");
      } else if (result.questionnaire_available) {
        setCompletionMode("questionnaire");
        const form = await loadQuestionnaire();
        if (cancelled) return;
        setQBlocks(form.blocks);
        setQScale(form.scale);
        setQScope(form.response_scope);
        if (form.response) {
          setHumanAnswers(form.response.human_answers);
          setAiAnswers(form.response.ai_answers);
          setPreference(form.response.facilitator_preference || "");
          setQComment(form.response.comment || "");
          setQDone(true);
        }
      } else {
        setCompletionMode("done");
      }
    }).catch((continuationError) => setError((continuationError as Error).message));
    return () => { cancelled = true; };
  }, [postDone, room?.round_number]);

  async function handleJoin(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      const data = await joinGroup(inviteCode.trim().toUpperCase(), name.trim(), consent);
      setRestoring(true);
      navigate(`/room/${data.room.code}`);
    } catch (joinError) {
      setError((joinError as Error).message);
    }
  }

  async function handleLeave() {
    await leaveRoom().catch(() => undefined);
    socketRef.current?.close();
    setJoined(false); setRoom(null); setParticipant(null); setCode("");
    setRestoring(false);
    resetRoundState();
    navigate("/participant");
  }

  async function handleSubmitOpinion(event: FormEvent) {
    event.preventDefault();
    if (!opinionDraft.trim()) return;
    try {
      const data = await submitInitialOpinion(code, opinionDraft.trim());
      setSubmittedOpinion(data.initial_opinion); setError("");
    } catch (submitError) { setError((submitError as Error).message); }
  }

  async function handleSaveFinal(event: FormEvent) {
    event.preventDefault();
    if (!finalDraft.trim()) return;
    try {
      const data = await submitFinalAnswer(code, finalDraft.trim());
      setSharedAnswer(data.final_answer); setError("");
    } catch (submitError) { setError((submitError as Error).message); }
  }

  async function handleConfirmFinal() {
    if (!sharedAnswer) return;
    try { setSharedAnswer((await confirmFinalAnswer(code, sharedAnswer.version)).final_answer); }
    catch (confirmError) { setError((confirmError as Error).message); }
  }

  async function handleFinalize() {
    if (!sharedAnswer) return;
    try { setSharedAnswer((await finalizeFinalAnswer(code, sharedAnswer.version)).final_answer); }
    catch (finalizeError) { setError((finalizeError as Error).message); }
  }

  async function handleSubmitPost(event: FormEvent) {
    event.preventDefault();
    if (!postDraft.trim()) return;
    try { await submitPostOpinion(code, postDraft.trim()); setPostDone(true); setError(""); }
    catch (submitError) { setError((submitError as Error).message); }
  }

  async function handleSubmitQuestionnaire(event: FormEvent) {
    event.preventDefault();
    const complete = qBlocks.human_only.every((item) => humanAnswers[item.id])
      && qBlocks.ai.every((item) => aiAnswers[item.id])
      && (qScope === "human_only" || Boolean(preference));
    if (!complete) { setError(t("questionnaire_incomplete")); return; }
    try {
      await submitQuestionnaire(
        humanAnswers,
        aiAnswers,
        qScope === "paired" ? preference || null : null,
        qComment.trim(),
      );
      setQDone(true); setError("");
    } catch (submitError) { setError((submitError as Error).message); }
  }

  function sendMessage(event: FormEvent) {
    event.preventDefault();
    if (!message.trim() || connection !== "connected" || socketRef.current?.readyState !== WebSocket.OPEN) return;
    socketRef.current.send(JSON.stringify({
      type: "message", content: message.trim(), reply_to_sequence: replyTo?.sequence ?? null,
    }));
    setMessage(""); setReplyTo(null);
  }

  function displayLabel(publicId: string) {
    return publicId;
  }

  function renderLikertBlock(title: string, items: QuestionnaireItem[], answers: Record<string, number>, setter: React.Dispatch<React.SetStateAction<Record<string, number>>>) {
    return (
      <section className="questionnaire-block">
        <h3>{title}</h3>
        {items.map((item) => (
          <div key={item.id} className="likert-item">
            <p>{language === "ja" ? item.ja : item.en}</p>
            <div className="likert-ends"><span>{t("scale_low")}</span><span>{t("scale_high")}</span></div>
            <div className="likert-scale">
              {Array.from({ length: qScale.max - qScale.min + 1 }, (_, index) => qScale.min + index).map((value) => (
                <label key={value}><input type="radio" name={`${title}-${item.id}`} checked={answers[item.id] === value} onChange={() => setter((current) => ({ ...current, [item.id]: value }))} />{value}</label>
              ))}
            </div>
          </div>
        ))}
      </section>
    );
  }

  const repliesBySequence = useMemo(() => new Map(messages.map((item) => [item.sequence, item])), [messages]);

  if (restoring) {
    return <section className="card narrow"><p className="muted">{t("session_restoring")}</p></section>;
  }

  if (!joined || !room || !participant) {
    const consentRows: Array<[keyof typeof emptyConsent, string]> = [
      ["purpose_understood", t("consent_purpose")],
      ["procedure_understood", t("consent_procedure")],
      ["ai_understood", t("consent_ai")],
      ["data_understood", t("consent_data")],
      ["withdrawal_understood", t("consent_withdrawal")],
      ["consented", t("consent_agree")],
    ];
    return (
      <section className="card narrow join-card">
        <h2>{t("join_title")}</h2>
        <form onSubmit={handleJoin} className="stack">
          <label>{t("join_invite_code")}<input value={inviteCode} onChange={(event) => setInviteCode(event.target.value)} required autoCapitalize="characters" /></label>
          <label>{t("join_name")}<input value={name} onChange={(event) => setName(event.target.value)} required /></label>
          <fieldset className="consent-list"><legend>{t("consent_title")}</legend>{consentRows.map(([key, label]) => <label key={key} className="check-row"><input type="checkbox" checked={consent[key]} onChange={(event) => setConsent((current) => ({ ...current, [key]: event.target.checked }))} /><span>{label}</span></label>)}</fieldset>
          <button className="primary" disabled={!allConsent}>{t("join_submit")}</button>
          <button type="button" onClick={() => navigate("/participant/about")}>{t("join_back")}</button>
          {error && <p className="error">{error}</p>}
        </form>
      </section>
    );
  }

  if (room.status === "closed") {
    if (!postDone) {
      return <section className="card narrow"><p className="eyebrow">Round {room.round_number} closed</p><h2>{t("post_opinion_title")}</h2><p className="muted">{t("post_opinion_intro")}</p><form onSubmit={handleSubmitPost} className="stack"><textarea value={postDraft} onChange={(event) => setPostDraft(event.target.value)} placeholder={t("post_opinion_placeholder")} /><button className="primary" disabled={!postDraft.trim()}>{t("post_opinion_submit")}</button></form>{error && <p className="error">{error}</p>}</section>;
    }
    if (completionMode === "next" && nextRoom) {
      return <section className="card narrow"><p className="eyebrow">Round {room.round_number} complete</p><h2>次のラウンドへ</h2><p>{nextRoom.topic_id} · {nextRoom.condition === "facilitator" ? "AIファシリテーター条件" : "人間のみ条件"}</p><button className="primary" onClick={() => navigate(`/room/${nextRoom.code}`)}>Round {nextRoom.round_number} を開く</button></section>;
    }
    if (completionMode === "questionnaire") {
      if (qDone) return <section className="card narrow"><h2>{t("closed_title")}</h2><p className="success">{t("questionnaire_saved")}</p><button onClick={() => void handleLeave()}>{t("leave")}</button></section>;
      return (
        <section className="card questionnaire-page">
          <p className="eyebrow">Final step</p><h2>{t("questionnaire_title")}</h2><p className="muted">{t(qScope === "human_only" ? "questionnaire_intro_c" : "questionnaire_intro")}</p>
          <form onSubmit={handleSubmitQuestionnaire} className="stack">
            {renderLikertBlock(t("questionnaire_human_block"), qBlocks.human_only, humanAnswers, setHumanAnswers)}
            {qBlocks.ai.length > 0 && renderLikertBlock(t("questionnaire_ai_block"), qBlocks.ai, aiAnswers, setAiAnswers)}
            {qScope === "paired" && <fieldset><legend>{t("questionnaire_preference")}</legend><div className="preference-row">{(["none", "human", "ai"] as const).map((value) => <label key={value}><input type="radio" name="preference" checked={preference === value} onChange={() => setPreference(value)} />{t(value === "none" ? "questionnaire_preference_none" : value === "human" ? "questionnaire_preference_human" : "questionnaire_preference_ai")}</label>)}</div></fieldset>}
            <label>{t("questionnaire_comment")}<textarea value={qComment} onChange={(event) => setQComment(event.target.value)} placeholder={t("questionnaire_comment_placeholder")} /></label>
            <button className="primary">{t("questionnaire_submit")}</button>{error && <p className="error">{error}</p>}
          </form>
        </section>
      );
    }
    return <section className="card narrow"><h2>{t("closed_title")}</h2><p className="muted">ご協力ありがとうございました。</p><button onClick={() => void handleLeave()}>{t("leave")}</button>{error && <p className="error">{error}</p>}</section>;
  }

  const opinionPhase = !submittedOpinion || room.status === "waiting";
  const discussionStarted = room.discussion_phase
    ? room.discussion_phase === "discussion"
    : room.status === "active" && Boolean(room.started_at);
  const canSend = discussionStarted && connection === "connected" && Boolean(submittedOpinion);

  return (
    <section className="discussion-layout">
      <aside className="card room-panel">
        <p className="eyebrow">{group?.code} · Round {room.round_number}/2 · {room.topic_id}</p>
        <h2>{room.discussion_phase === "opening" ? t("discussion_opening") : room.status === "active" ? t("discussion_active") : t("waiting_for_admin")}</h2>
        <p className={`connection ${connection}`}>{t(connectionKey[connection])}</p>
        <Countdown startedAt={room.started_at} durationSeconds={room.discussion_duration_seconds || 900} status={room.status} />
        <h3>{t("topic")}</h3><p className="topic-text">{room.topic}</p>
        <h3>{t("participants")}</h3>{room.participants?.map((item) => <p className={`participant-role ${roleClass(item.public_id)}`} key={item.public_id}>{displayLabel(item.public_id)}{item.public_id === participant.public_id ? t("you_suffix") : ""}</p>)}
        {room.condition === "facilitator" && <p className="participant-role role-c">{t("ai_member")}</p>}
        {Object.keys(readyBy).filter((role) => role !== participant.public_id).map((role) => <p key={role} className="muted">{t("participant_ready", { name: displayLabel(role) })}</p>)}
        {discussionStarted && submittedOpinion && (
          <section className="shared-answer">
            <h3>{t("final_answer_title")}</h3>
            {participant.public_id === "A" ? <form onSubmit={handleSaveFinal} className="stack"><textarea value={finalDraft} onChange={(event) => setFinalDraft(event.target.value)} disabled={sharedAnswer?.status === "finalized"} placeholder="結論と、その理由を書いてください。" /><button disabled={!finalDraft.trim() || sharedAnswer?.status === "finalized"}>共有下書きを保存</button></form> : <p className="final-preview">{sharedAnswer?.content || "Aが共有下書きを作成中です。"}</p>}
            {sharedAnswer && <><p className="muted">Version {sharedAnswer.version} · {sharedAnswer.status}</p><p className="muted">確認: {(sharedAnswer.confirmations || []).map((item) => item.public_id).join(", ") || "なし"}</p></>}
            {participant.public_id !== "A" && sharedAnswer?.status === "draft" && (sharedAnswer.required_confirmations || []).includes(participant.public_id) && <button className="primary" disabled={Boolean(myConfirmation)} onClick={() => void handleConfirmFinal()}>{myConfirmation ? "確認済み" : "この内容を確認する"}</button>}
            {participant.public_id === "A" && sharedAnswer?.status === "draft" && <button className="primary" disabled={!sharedAnswer.can_finalize} onClick={() => void handleFinalize()}>最終回答として確定</button>}
          </section>
        )}
        <button type="button" onClick={() => void handleLeave()}>{t("leave_room")}</button>
      </aside>

      {opinionPhase ? (
        <div className="card opinion-card"><p className="eyebrow">{t("initial_opinion_title")}</p><p className="muted">{t("initial_opinion_intro")}</p><form onSubmit={handleSubmitOpinion} className="stack"><textarea value={opinionDraft} onChange={(event) => setOpinionDraft(event.target.value)} placeholder={t("initial_opinion_placeholder")} disabled={room.status === "active" && Boolean(submittedOpinion)} /><button className="primary" disabled={!opinionDraft.trim() || (room.status === "active" && Boolean(submittedOpinion))}>{submittedOpinion ? t("initial_opinion_update") : t("initial_opinion_submit")}</button></form>{submittedOpinion && room.status === "waiting" && <p className="success">{t("initial_opinion_saved")}</p>}{error && <p className="error">{error}</p>}</div>
      ) : (
        <div className="card chat">
          <div className="messages" ref={messagesRef}>{messages.map((item) => { const target = item.reply_to_sequence ? repliesBySequence.get(item.reply_to_sequence) : null; const classes = [item.sender_label === participant.public_id ? "mine" : "", item.sender_label === "Moderator" ? "moderator" : "", roleClass(item.sender_label)].filter(Boolean).join(" "); return <article key={item.sequence} className={classes}><div><strong>{displayLabel(item.sender_label)}</strong><time>{formatMessageTime(item.created_at, language === "ja" ? "ja-JP" : "en-US")}</time></div>{target && <small className="reply-context">↳ #{target.sequence} {displayLabel(target.sender_label)}: {target.content}</small>}<p>{item.content}</p>{discussionStarted && item.sender_label !== participant.public_id && item.sender_label !== "Moderator" && <button className="reply-button" onClick={() => setReplyTo(item)}>Reply</button>}</article>; })}</div>
          <form onSubmit={sendMessage} className="composer-wrap">{replyTo && <div className="replying"><span>Replying to #{replyTo.sequence} {displayLabel(replyTo.sender_label)}</span><button type="button" aria-label="Cancel reply" onClick={() => setReplyTo(null)}>×</button></div>}<div className="composer"><input disabled={!canSend} value={message} onChange={(event) => setMessage(event.target.value)} placeholder={canSend ? t("composer_placeholder") : room.discussion_phase === "opening" ? t("composer_opening") : t("composer_waiting")} /><button className="primary" disabled={!canSend}>{t("send")}</button></div></form>{error && <p className="error">{error}</p>}
        </div>
      )}
    </section>
  );
}
