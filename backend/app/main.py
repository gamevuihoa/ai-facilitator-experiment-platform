import asyncio
import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import string
import sys
import threading
import unicodedata
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Awaitable, Callable, Coroutine, Literal

from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .ai_provider import (
    AIRequestError,
    AIProvider,
    AIResult,
    InterventionDecision,
    StructuredOutputError,
    WebSearchResult,
    clean_ai_sentence,
    sanitize_participant_ai_text,
)
from .config import settings
from .database import Database, utc_now
from .prompts import (
    PROMPT_VERSION,
    build_intervention_context,
    build_intervention_judge_prompt,
    build_room_prompt_snapshot,
)
from .questionnaire import (
    CONSENT_VERSION,
    LIKERT_MAX,
    LIKERT_MIN,
    QUESTIONNAIRE_VERSION,
    blocks_for_role,
    items_for_block,
    questionnaire_includes_c,
    required_item_ids,
)
from .topics import COUNTERBALANCE, TOPICS, TOPIC_VERSION

ADMIN_COOKIE = "experiment_admin_session"
PARTICIPANT_COOKIE = "experiment_participant_session"
logger = logging.getLogger("uvicorn.error")

MODERATOR_OPENING = (
    "ディスカッションを始めます。最初の発言では、実名を使わず、A・B・Cとして"
    "簡単な挨拶をしてから自分の案を共有してください。ディスカッション中は、"
    "インターネット検索よりもグループ内の会話と意見交換に集中してください。"
)
AI_OPENING = "こんにちは。まずAさんとBさん、それぞれ簡単に挨拶をして、このテーマについて今考えている案を一つずつ教えてください。"
LIVE_WEB_PROMPT_VERSION = "2026-07-19.enja.live-web.v4"
BRIEF_CONTEXT = "japan_practical"
BRIEF_DECISION_PATTERN = re.compile(
    r"(?:私たち|本グループ|このグループ|この班)(?:では|は|が)?.{0,30}"
    r"(?:選ぶ|選択する|決定する|販売する|実施する)"
    r"|(?:最終回答|最終案|完成案)"
    r"|(?:総費用|合計費用|目標売上|売上目標|予想利益|利益見込み)\s*(?:は|が|[:：])?\s*[¥￥]?\d"
    r"|(?:当日の予定|スケジュール|タイムテーブル).{0,40}\d{1,2}:\d{2}"
    r"|\d{1,2}:\d{2}\s*(?:開始).{0,30}\d{1,2}:\d{2}\s*(?:終了)"
    r"|\d+\s*(?:個|食|杯|人分).{0,20}[×x＊*]\s*[¥￥]?\d"
)

settings.ensure_directories()
settings.validate()
db = Database(settings.database_path)
sim_db = Database(settings.simulation_database_path)
ai_provider = AIProvider(settings)

SIMULATION_SCRIPT = Path(__file__).resolve().parents[1] / "simulate_participants.py"
simulation_state: dict[str, Any] = {"process": None, "running": False}


class ConnectionManager:
    def __init__(self) -> None:
        self.rooms: dict[int, dict[WebSocket, str]] = {}

    async def connect(self, room_id: int, websocket: WebSocket, audience: str = "participant") -> None:
        await websocket.accept()
        self.rooms.setdefault(room_id, {})[websocket] = audience

    def disconnect(self, room_id: int, websocket: WebSocket) -> None:
        self.rooms.get(room_id, {}).pop(websocket, None)

    async def broadcast(
        self,
        room_id: int,
        event: dict[str, Any],
        *,
        admin_event: dict[str, Any] | None = None,
    ) -> None:
        dead: list[WebSocket] = []
        for websocket, audience in self.rooms.get(room_id, {}).items():
            try:
                await websocket.send_json(admin_event if audience == "admin" and admin_event else event)
            except Exception:
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(room_id, websocket)


class AILogHub:
    def __init__(self, max_entries: int = 500) -> None:
        self.entries: deque[dict[str, Any]] = deque(maxlen=max_entries)
        self.sockets: set[WebSocket] = set()
        self.next_sequence = 1

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.sockets.add(websocket)
        await websocket.send_json({"type": "snapshot", "entries": list(self.entries)})

    def disconnect(self, websocket: WebSocket) -> None:
        self.sockets.discard(websocket)

    def clear(self) -> None:
        self.entries.clear()
        self.next_sequence = 1

    async def emit(
        self,
        *,
        stage: str,
        message: str,
        room_id: int | None = None,
        ai_event_id: int | None = None,
        level: str = "info",
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        room = db.fetch_one("SELECT code FROM rooms WHERE id = ?", (room_id,)) if room_id else None
        entry = {
            "sequence": self.next_sequence,
            "created_at": utc_now(),
            "level": level,
            "stage": stage,
            "message": message,
            "room_id": room_id,
            "room_code": room.get("code") if room else None,
            "ai_event_id": ai_event_id,
            "details": details or {},
        }
        self.next_sequence += 1
        self.entries.append(entry)
        dead: list[WebSocket] = []
        for websocket in list(self.sockets):
            try:
                await websocket.send_json({"type": "ai_log", "entry": entry})
            except Exception:
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(websocket)
        return entry


manager = ConnectionManager()
ai_log_hub = AILogHub()
room_tasks: dict[int, tuple[int | None, asyncio.Task[dict[str, str]]]] = {}
opening_tasks: dict[int, asyncio.Task[None]] = {}
topic_brief_tasks: dict[str, asyncio.Task[None]] = {}
pending_muca_rooms: set[int] = set()


StrippedText = Annotated[str, StringConstraints(strip_whitespace=True)]


class CreateGroupRequest(BaseModel):
    experiment_name: StrippedText = Field(min_length=1, max_length=120)
    data_classification: str = Field(default="test", pattern="^(test|main)$")
    ai_mode: str = Field(default="muca_ai", pattern="^(oz_ai|muca_ai)$")
    language: str = Field(default="ja", pattern="^ja$")


class CreateStandaloneRoomRequest(BaseModel):
    experiment_name: StrippedText = Field(min_length=1, max_length=120)
    topic: StrippedText = Field(min_length=1, max_length=5000)
    condition: str = Field(default="facilitator", pattern="^(facilitator|human_only)$")
    ai_mode: str = Field(default="muca_ai", pattern="^(oz_ai|muca_ai|none)$")
    language: str = Field(default="en", pattern="^(en|ja)$")


class JoinRequest(BaseModel):
    invite_code: str | None = None
    room_code: str | None = None
    display_name: StrippedText = Field(min_length=1, max_length=40)
    purpose_understood: bool = False
    procedure_understood: bool = False
    ai_understood: bool = False
    data_understood: bool = False
    withdrawal_understood: bool = False
    consented: bool = False


class StatusRequest(BaseModel):
    status: str = Field(pattern="^(waiting|active|closed)$")
    force_close: bool = False


class AdminMessageRequest(BaseModel):
    content: StrippedText = Field(min_length=1, max_length=3000)


class FinalAnswerRequest(BaseModel):
    content: StrippedText = Field(min_length=1, max_length=5000)


class FinalAnswerVersionRequest(BaseModel):
    version: int = Field(ge=1)


class InitialOpinionRequest(BaseModel):
    content: StrippedText = Field(min_length=1, max_length=5000)


class PostOpinionRequest(BaseModel):
    content: StrippedText = Field(min_length=1, max_length=5000)


class QuestionnaireRequest(BaseModel):
    human_answers: dict[str, int]
    ai_answers: dict[str, int]
    facilitator_preference: Literal["none", "human", "ai"] | None = None
    comment: str = Field(default="", max_length=2000)


class SimulationRequest(BaseModel):
    condition: str = Field(default="facilitator", pattern="^(facilitator|human_only)$")
    language: str = Field(default="en", pattern="^(en|ja)$")
    topic: StrippedText = Field(min_length=1, max_length=1000)
    turns: int = Field(default=10, ge=1, le=30)
    warmup_messages: int = Field(default=2, ge=0, le=10)  # C stays silent until this many A/B messages
    cooldown_messages: int = Field(default=3, ge=0, le=10)  # same move can't repeat within this many
    min_gap_messages: int = Field(default=0, ge=0, le=10)  # 0 = off


class AdminLoginRequest(BaseModel):
    username: str
    password: str


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def expires_at(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def set_session_cookie(response: Response, name: str, token: str, max_age: int) -> None:
    response.set_cookie(
        name, token, max_age=max_age, httponly=True, secure=settings.cookie_secure,
        samesite="strict", path="/",
    )


def clear_session_cookie(response: Response, name: str) -> None:
    response.delete_cookie(name, httponly=True, secure=settings.cookie_secure, samesite="strict", path="/")


async def reject_websocket(websocket: WebSocket, code: int = 1008) -> None:
    """Complete the handshake so browsers receive a policy close code instead of HTTP 403."""
    await websocket.accept()
    await websocket.close(code=code)


def require_admin_session(admin_token: str | None = Cookie(default=None, alias=ADMIN_COOKIE)) -> None:
    if not admin_token or not db.session_subject(token_hash(admin_token), "admin"):
        raise HTTPException(status_code=401, detail="Admin login is required.")


def participant_from_token(raw_token: str | None) -> dict[str, Any]:
    participant = db.session_subject(token_hash(raw_token), "participant") if raw_token else None
    if not participant:
        raise HTTPException(status_code=401, detail="Participant login is required.")
    return participant


def participant_from_cookie(
    participant_token: str | None = Cookie(default=None, alias=PARTICIPANT_COOKIE),
) -> dict[str, Any]:
    return participant_from_token(participant_token)


def room_by_code(code: str, database: Database | None = None) -> dict[str, Any]:
    room = (database or db).fetch_one("SELECT * FROM rooms WHERE code = ?", (code.upper(),))
    if not room:
        raise HTTPException(status_code=404, detail="Room not found.")
    return room


def group_by_code(code: str, database: Database | None = None) -> dict[str, Any]:
    group = (database or db).fetch_one(
        """SELECT eg.*, e.name AS experiment_name
        FROM experiment_groups eg JOIN experiments e ON e.id = eg.experiment_id
        WHERE eg.code = ?""",
        (code.upper(),),
    )
    if not group:
        raise HTTPException(status_code=404, detail="Experiment group not found.")
    return group


def make_room_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(6))
        if not db.fetch_one("SELECT id FROM rooms WHERE code = ?", (code,)):
            return code


def make_group_code() -> str:
    while True:
        code = f"XG-{secrets.token_hex(3).upper()}"
        if not db.fetch_one("SELECT id FROM experiment_groups WHERE code = ?", (code,)):
            return code


def make_invite_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(8))
        if not db.fetch_one("SELECT id FROM group_participants WHERE invite_code = ?", (code,)):
            return code


def public_participant(participant: dict[str, Any]) -> dict[str, Any]:
    return {
        "public_id": participant.get("public_id") or participant.get("role"),
        "joined_at": participant.get("joined_at"),
    }


def room_membership(participant: dict[str, Any], room: dict[str, Any]) -> dict[str, Any]:
    if participant.get("room_id") == room["id"] and not participant.get("experiment_group_id"):
        return participant
    membership = db.fetch_one(
        "SELECT * FROM participants WHERE room_id = ? AND group_participant_id = ?",
        (room["id"], participant["id"]),
    )
    if not membership:
        raise HTTPException(status_code=403, detail="This participant does not belong to the requested round.")
    return membership


def room_state(room: dict[str, Any], *, include_display_names: bool) -> dict[str, Any]:
    participant_columns = "public_id, display_name, joined_at" if include_display_names else "public_id, joined_at"
    participants = db.fetch_all(
        f"SELECT {participant_columns} FROM participants WHERE room_id = ? ORDER BY id",
        (room["id"],),
    )
    if room["status"] == "waiting":
        discussion_phase = "waiting"
    elif room["status"] == "closed":
        discussion_phase = "closed"
    elif room.get("started_at"):
        discussion_phase = "discussion"
    else:
        discussion_phase = "opening"
    return {
        "code": room["code"], "topic_id": room.get("topic_id"), "topic_version": room.get("topic_version"),
        "topic": room["topic"], "status": room["status"],
        "condition": room["condition"], "capacity": room["capacity"], "language": room["language"],
        "round_number": room.get("round_number"), "experiment_group_id": room.get("experiment_group_id"),
        "discussion_phase": discussion_phase,
        "opening_scheduled_at": room.get("opening_scheduled_at"),
        "started_at": room["started_at"],
        "ended_at": room.get("ended_at"),
        "discussion_duration_seconds": room.get("discussion_duration_seconds") or settings.discussion_duration_seconds,
        "participants": participants,
    }


def public_room_state(room: dict[str, Any]) -> dict[str, Any]:
    return room_state(room, include_display_names=True)


def participant_room_state(room: dict[str, Any]) -> dict[str, Any]:
    return room_state(room, include_display_names=False)


def participant_group_state(participant: dict[str, Any]) -> dict[str, Any]:
    if not participant.get("experiment_group_id"):
        room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (participant["room_id"],))
        return {"group": None, "rounds": [participant_room_state(room)] if room else []}
    group = db.fetch_one(
        """SELECT eg.*, e.name AS experiment_name
        FROM experiment_groups eg JOIN experiments e ON e.id = eg.experiment_id
        WHERE eg.id = ?""",
        (participant["experiment_group_id"],),
    )
    rooms = db.fetch_all(
        """SELECT r.* FROM rooms r
        JOIN participants p ON p.room_id = r.id
        WHERE r.experiment_group_id = ? AND p.group_participant_id = ?
        ORDER BY r.round_number""",
        (participant["experiment_group_id"], participant["id"]),
    )
    return {
        "group": {
            "code": group["code"],
            "experiment_name": group["experiment_name"],
            "counterbalance_cell": group["counterbalance_cell"],
        } if group else None,
        "rounds": [participant_room_state(room) for room in rooms],
    }


def message_payload(message: dict[str, Any], *, include_citations: bool) -> dict[str, Any]:
    reply_sequences = json.loads(message["reply_to_sequences_json"]) if message.get("reply_to_sequences_json") else []
    payload = {
        "id": message["id"], "sender_label": message["sender_label"], "content": message["content"],
        "sequence": message["sequence"], "created_at": message["created_at"],
        "reply_to_sequence": reply_sequences[0] if reply_sequences else None,
    }
    if include_citations:
        payload["citations"] = json.loads(message["citations_json"]) if message.get("citations_json") else []
    return payload


def participant_message(message: dict[str, Any]) -> dict[str, Any]:
    payload = message_payload(message, include_citations=False)
    if message.get("sender_type") == "ai":
        payload["content"] = sanitize_participant_ai_text(payload["content"])
    return payload


def admin_message(message: dict[str, Any]) -> dict[str, Any]:
    return message_payload(message, include_citations=True)


def latest_room_message(room_id: int) -> dict[str, Any] | None:
    return db.fetch_one(
        "SELECT * FROM messages WHERE room_id = ? AND sender_type != 'system' ORDER BY sequence DESC LIMIT 1",
        (room_id,),
    )


def latest_published_trigger_sequence(room_id: int) -> int:
    row = db.fetch_one(
        """SELECT COALESCE(MAX(trigger_sequence), 0) AS sequence FROM ai_events
        WHERE room_id = ? AND status IN (
            'judge_generating', 'web_searching', 'web_search_error',
            'auto_generating', 'judge_stay_silent', 'sending', 'completed',
            'interrupted_delivery'
        )""",
        (room_id,),
    )
    return int(row["sequence"]) if row else 0


def preview_payload(event: dict[str, Any] | None) -> dict[str, Any] | None:
    if not event:
        return None
    response = json.loads(event["response_json"]) if event.get("response_json") else None
    return {
        "id": event["id"],
        "status": event["status"],
        "trigger_sequence": event["trigger_sequence"],
        "response_text": event["response_text"],
        "response": response,
        "citations": json.loads(event["citations_json"]) if event.get("citations_json") else [],
        "web_searches": [
            {
                "attempt": search["attempt"],
                "query": search["query"],
                "model": search["model"],
                "status": search["status"],
                "sources": json.loads(search["sources_json"]) if search.get("sources_json") else [],
                "latency_ms": search.get("latency_ms"),
                "error": search.get("error"),
                "started_at": search["started_at"],
                "completed_at": search.get("completed_at"),
            }
            for search in db.web_searches_for_event(int(event["id"]))
        ],
        "dialogue_act": event["dialogue_act"],
        "ai_mode": event.get("ai_mode"),
        "intervention_decision": event.get("intervention_decision"),
        "intervention_type": event.get("intervention_type"),
        "intervention_reason": event.get("intervention_reason"),
        "judge_response_json": event.get("judge_response_json"),
        "model": event["model"],
        "reasoning_effort": event.get("reasoning_effort"),
        "max_output_tokens": event.get("max_output_tokens"),
        "error": event["error"],
        "created_at": event["created_at"],
        "approved_at": event.get("approved_at"),
        "discarded_at": event.get("discarded_at"),
        "stale_at": event.get("stale_at"),
    }


def interruption_status(event_status: str, event_id: int) -> str | None:
    if event_status in {"preview_generating", "preview_ready"}:
        return "preview_stale"
    if event_status == "web_searching":
        event = db.fetch_one("SELECT ai_mode FROM ai_events WHERE id = ?", (event_id,))
        return "preview_stale" if event and event.get("ai_mode") == "oz_ai" else "generation_interrupted"
    if event_status == "judge_generating":
        return "judge_interrupted"
    if event_status == "auto_generating":
        return "generation_interrupted"
    if event_status == "sending":
        delivered = db.fetch_one("SELECT 1 FROM messages WHERE ai_event_id = ? LIMIT 1", (event_id,))
        return "interrupted_delivery" if delivered else "generation_interrupted"
    return None


def room_task_is_committed(room_id: int) -> bool:
    active = room_tasks.get(room_id)
    if not active or active[0] is None:
        return False
    event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (active[0],))
    room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
    if not event or not room or not live_web_search_enabled(room):
        return False
    if event["status"] in {"web_searching", "auto_generating", "sending"}:
        return True
    if event["status"] == "preview_generating":
        return bool(db.fetch_one("SELECT 1 FROM ai_web_searches WHERE ai_event_id = ?", (event["id"],)))
    return False


def cancel_room_task(room_id: int) -> bool:
    active = room_tasks.get(room_id)
    if not active:
        return False
    event_id, task = active
    event = db.fetch_one("SELECT status FROM ai_events WHERE id = ?", (event_id,)) if event_id else None
    if event:
        status = interruption_status(event["status"], event_id)
        if status:
            db.execute(
                """UPDATE ai_events SET status = ?, stale_at = CASE WHEN ? = 'preview_stale' THEN ? ELSE stale_at END
                WHERE id = ? AND status = ?""",
                (status, status, utc_now(), event_id, event["status"]),
            )
    task.cancel()
    return True


def cancel_opening_task(room_id: int) -> bool:
    task = opening_tasks.get(room_id)
    if not task:
        return False
    task.cancel()
    return True


def _parse_timestamp(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def _sleep_until(moment: datetime) -> None:
    remaining = (moment - datetime.now(timezone.utc)).total_seconds()
    if remaining > 0:
        await asyncio.sleep(remaining)


async def run_room_opening(room_id: int) -> None:
    try:
        room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
        if not room or room["status"] != "active" or room.get("started_at"):
            return
        scheduled_at = room.get("opening_scheduled_at") or utc_now()
        if not room.get("opening_scheduled_at"):
            db.execute(
                "UPDATE rooms SET opening_scheduled_at = ? WHERE id = ? AND opening_scheduled_at IS NULL",
                (scheduled_at, room_id),
            )
        scheduled = _parse_timestamp(scheduled_at)
        moderator_due = scheduled + timedelta(seconds=settings.moderator_opening_delay_seconds)
        await _sleep_until(moderator_due)

        room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
        if not room or room["status"] != "active" or room.get("started_at"):
            return
        moderator = db.ensure_moderator_opening_message(room_id, MODERATOR_OPENING)
        if moderator:
            await ai_log_hub.emit(
                room_id=room_id,
                stage="moderator_opening",
                message="Moderator opening message was delivered.",
            )
            payload = {"type": "message", "message": participant_message(moderator)}
            await manager.broadcast(
                room_id,
                payload,
                admin_event={"type": "message", "message": admin_message(moderator)},
            )
            autosave_group_for_room_id(room_id)

        include_ai_greeting = room["condition"] == "facilitator" and room.get("ai_mode") != "none"
        if include_ai_greeting:
            ai_due = moderator_due + timedelta(seconds=settings.ai_opening_delay_seconds)
            await _sleep_until(ai_due)
            room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
            if not room or room["status"] != "active" or room.get("started_at"):
                return
            ai_message = db.ensure_ai_opening_message(
                room_id,
                prompt_version=room["prompt_version"],
                ai_mode=room.get("ai_mode") or "none",
                model=room.get("model") or settings.openai_model,
                reasoning_effort=room.get("reasoning_effort") or settings.openai_reasoning_effort,
                max_output_tokens=room.get("max_output_tokens") or settings.ai_max_output_tokens,
                ai_text=AI_OPENING,
            )
            if ai_message:
                await ai_log_hub.emit(
                    room_id=room_id,
                    stage="ai_opening",
                    ai_event_id=ai_message.get("ai_event_id"),
                    message="Fixed C greeting was delivered.",
                    details={"content": AI_OPENING},
                )
                payload = {"type": "message", "message": participant_message(ai_message)}
                await manager.broadcast(
                    room_id,
                    payload,
                    admin_event={"type": "message", "message": admin_message(ai_message)},
                )
                autosave_group_for_room_id(room_id)

        db.execute(
            "UPDATE rooms SET started_at = COALESCE(started_at, ?) WHERE id = ? AND status = 'active'",
            (utc_now(), room_id),
        )
        updated = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
        if updated and updated.get("started_at"):
            await ai_log_hub.emit(
                room_id=room_id,
                stage="discussion_started",
                message=f"The {updated['discussion_duration_seconds']}-second discussion timer started.",
                details={
                    "prompt_version": updated.get("prompt_version"),
                    "brief_loaded": bool(updated.get("research_brief_snapshot_json")),
                },
            )
            await manager.broadcast(
                room_id,
                {"type": "room_state", "room": participant_room_state(updated)},
                admin_event={"type": "room_state", "room": public_room_state(updated)},
            )
            autosave_group_for_room_id(room_id)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        logger.exception("Room opening task failed room_id=%s", room_id)
        await ai_log_hub.emit(
            room_id=room_id,
            stage="opening_error",
            level="error",
            message=f"Room opening failed: {str(error) or type(error).__name__}",
        )
    finally:
        if opening_tasks.get(room_id) is asyncio.current_task():
            opening_tasks.pop(room_id, None)


def schedule_room_opening(room_id: int) -> None:
    active = opening_tasks.get(room_id)
    if active and not active.done():
        return
    opening_tasks[room_id] = asyncio.create_task(run_room_opening(room_id))


async def recover_room_openings() -> None:
    for room in db.fetch_all(
        """SELECT id FROM rooms WHERE experiment_group_id IS NOT NULL
        AND status = 'active' AND started_at IS NULL"""
    ):
        schedule_room_opening(int(room["id"]))


def normalized_result(
    result: AIResult,
    event: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str], list[int], str]:
    sentences: list[dict[str, Any]] = []
    for sentence in result.sentences:
        # Keep test doubles and historical in-process providers readable; the
        # real Responses API path still rejects the legacy string schema.
        text = sentence if isinstance(sentence, str) else sentence.text
        cleaned = sanitize_participant_ai_text(text)
        if cleaned:
            sentences.append({
                "text": cleaned,
                "source_ids": [] if isinstance(sentence, str) else sentence.source_ids,
            })
        if len(sentences) == 3:
            break
    if not sentences:
        raise RuntimeError("The AI response did not contain a usable sentence.")
    targets = [target for target in result.target_participants if target in {"A", "B", "group"}] or ["group"]
    valid_sequences = {
        item["sequence"] for item in db.fetch_all(
            "SELECT sequence FROM messages WHERE room_id = ? AND sender_type = 'participant'",
            (event["room_id"],),
        )
    }
    replies = [sequence for sequence in result.reply_to_sequences if sequence in valid_sequences]
    if event["trigger_sequence"] not in replies:
        replies.append(event["trigger_sequence"])
    return sentences, targets, replies, result.dialogue_act


def parsed_research_brief(room: dict[str, Any]) -> dict[str, Any] | None:
    raw = room.get("research_brief_snapshot_json")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def room_source_catalog(room: dict[str, Any]) -> dict[str, dict[str, str]]:
    brief = parsed_research_brief(room) or {}
    return {
        source["id"]: source
        for source in brief.get("sources", [])
        if isinstance(source, dict) and isinstance(source.get("id"), str)
    }


def live_web_search_enabled(room: dict[str, Any]) -> bool:
    return (
        not room.get("research_brief_snapshot_json")
        and room.get("condition") == "facilitator"
        and (
            room.get("experiment_group_id") is None
            or room.get("prompt_version") == LIVE_WEB_PROMPT_VERSION
        )
    )


def event_source_catalog(event_id: int, room: dict[str, Any]) -> dict[str, dict[str, str]]:
    search = db.fetch_one(
        """SELECT sources_json FROM ai_web_searches
        WHERE ai_event_id = ? AND status = 'completed' ORDER BY attempt DESC LIMIT 1""",
        (event_id,),
    )
    if search and search.get("sources_json"):
        try:
            sources = json.loads(search["sources_json"])
        except (json.JSONDecodeError, TypeError):
            sources = []
        return {
            source["id"]: source
            for source in sources
            if isinstance(source, dict) and isinstance(source.get("id"), str)
        }
    return room_source_catalog(room)


def build_live_web_query(room_id: int, room: dict[str, Any]) -> str:
    recent = db.fetch_all(
        """SELECT sender_label, content, sequence FROM messages
        WHERE room_id = ? AND sender_type = 'participant' AND sender_label IN ('A', 'B')
        ORDER BY sequence DESC LIMIT 12""",
        (room_id,),
    )[::-1]
    transcript = "\n".join(
        f"#{message['sequence']} {message['sender_label']}: {message['content']}"
        for message in recent
    )
    if room.get("language") == "ja":
        return (
            "次の大学グループ課題について、日本国内の現在の情報をWeb検索してください。"
            "A/Bの提案を独立に評価できる具体的な事実、費用の目安、実行上の制約、"
            "反対材料またはトレードオフを調べてください。完成した最終回答や選択肢一覧は作らず、"
            "少なくとも2つの信頼できるURLに基づいて日本語で簡潔にまとめてください。\n\n"
            f"課題:\n{room['topic']}\n\n直近のA/B発言:\n{transcript or '(まだ発言なし)'}"
        )
    return (
        "Search current sources relevant to the following university group task. Find concrete facts, "
        "cost context, practical constraints, counter-evidence, or trade-offs that can independently "
        "evaluate A and B's proposals. Do not produce a finished answer or a menu of answers. Summarize "
        "briefly using at least two credible URLs.\n\n"
        f"Task:\n{room['topic']}\n\nRecent A/B messages:\n{transcript or '(no messages yet)'}"
    )


def live_web_evidence_prompt(
    result: WebSearchResult,
    source_catalog: dict[str, dict[str, str]],
    language: str,
) -> str:
    sources = "\n".join(
        f"- {source_id}: {source.get('title') or source['url']} ({source['url']})"
        for source_id, source in source_catalog.items()
    )
    if language == "ja":
        instruction = (
            "以下はこの介入専用の内部Web調査結果です。A/Bの案を独立に検討し、支持できる場合だけ"
            "具体的な理由を示して同意してください。不確実な点・反対材料・トレードオフがあれば一つ示してください。"
            "事実を使う文には対応するsource IDをメタデータとして付けてください。参加者向け本文にはURL、"
            "source ID、引用記号、出典名を一切書かないでください。"
        )
    else:
        instruction = (
            "The following is internal live-web evidence for this intervention. Independently evaluate A/B's "
            "proposal and agree only when you can give a concrete reason. Surface one uncertainty, counterpoint, "
            "or trade-off when useful. Attach the relevant source ID as metadata to every sentence using a factual "
            "claim. Never put URLs, source IDs, citation markers, or source titles in participant-facing text."
        )
    return f"{instruction}\n\nWeb synthesis:\n{result.text}\n\nInternal source catalog:\n{sources}"


def _web_error_raw_json(error: Exception) -> str | None:
    raw_text = getattr(error, "raw_text", "")
    if not raw_text:
        return None
    try:
        parsed = json.loads(raw_text)
    except (json.JSONDecodeError, TypeError):
        parsed = {"raw_text": str(raw_text)}
    return json.dumps(parsed, ensure_ascii=False)


async def run_live_web_search(
    event_id: int,
    room: dict[str, Any],
) -> tuple[WebSearchResult, dict[str, dict[str, str]]] | None:
    query = build_live_web_query(int(room["id"]), room)
    model = room.get("model") or settings.openai_model
    last_error: Exception | None = None
    for attempt in (1, 2):
        search_id = db.start_web_search_attempt(event_id, attempt, query, model)
        autosave_group_for_room_id(int(room["id"]))
        started = asyncio.get_running_loop().time()
        try:
            result = await ai_provider.web_search(
                query,
                model=model,
                timeout_seconds=settings.live_web_search_timeout_seconds,
            )
        except asyncio.CancelledError:
            db.fail_web_search_attempt(
                search_id,
                error="Web search was cancelled.",
                raw_response_json=None,
                latency_ms=int((asyncio.get_running_loop().time() - started) * 1000),
            )
            autosave_group_for_room_id(int(room["id"]))
            raise
        except Exception as error:
            last_error = error
            latency_ms = getattr(error, "latency_ms", None)
            if latency_ms is None:
                latency_ms = int((asyncio.get_running_loop().time() - started) * 1000)
            db.fail_web_search_attempt(
                search_id,
                error=str(error),
                raw_response_json=_web_error_raw_json(error),
                latency_ms=latency_ms,
            )
            autosave_group_for_room_id(int(room["id"]))
            retryable = isinstance(error, StructuredOutputError) or (
                isinstance(error, AIRequestError) and error.retryable
            )
            if attempt == 1 and retryable:
                await asyncio.sleep(settings.live_web_search_retry_delay_seconds)
                continue
            break
        sources = [
            {**source, "id": f"E{event_id}-S{index}"}
            for index, source in enumerate(result.sources[:8], start=1)
        ]
        db.finish_web_search_attempt(
            search_id,
            response_text=result.text,
            actions_json=json.dumps(result.actions, ensure_ascii=False),
            sources_json=json.dumps(sources, ensure_ascii=False),
            raw_response_json=json.dumps(result.raw_response, ensure_ascii=False),
            latency_ms=result.latency_ms,
        )
        autosave_group_for_room_id(int(room["id"]))
        return result, {source["id"]: source for source in sources}
    error_text = str(last_error or RuntimeError("Live web search failed."))
    db.execute(
        "UPDATE ai_events SET status = 'web_search_error', error = ? WHERE id = ?",
        (error_text[:2000], event_id),
    )
    autosave_group_for_room_id(int(room["id"]))
    return None


def brief_prompt_text(brief: dict[str, Any]) -> str:
    facts = "\n".join(
        f"- {fact['text']} [sources: {', '.join(fact['source_ids'])}]"
        for fact in brief.get("facts", [])
    )
    considerations = "\n".join(
        f"- {item}" for item in brief.get("planning_considerations", [])
    )
    sources = "\n".join(
        f"- {source['id']}: {source['title']} ({source['url']})"
        for source in brief.get("sources", [])
    )
    return f"Facts:\n{facts}\n\nPlanning considerations:\n{considerations}\n\nSources:\n{sources}"


def room_history_input(room_id: int) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    history = db.fetch_all(
        """SELECT m.sender_type, m.sender_label, m.content, m.sequence
        FROM messages m WHERE m.room_id = ? ORDER BY m.sequence DESC LIMIT 60""",
        (room_id,),
    )[::-1]
    input_items: list[dict[str, str]] = []
    for item in history:
        if item["sender_type"] == "participant":
            input_items.append({
                "role": "user",
                "content": f'#{item["sequence"]} {item["sender_label"]}: {item["content"]}',
            })
        elif item["sender_type"] == "ai":
            input_items.append({
                "role": "assistant",
                "content": f'#{item["sequence"]} {sanitize_participant_ai_text(item["content"])}',
            })
    return history, input_items


def normalized_judge(
    decision: InterventionDecision,
    event: dict[str, Any],
) -> tuple[str, str, list[str], list[int], str]:
    final_decision = decision.decision if decision.decision in {"stay_silent", "respond"} else "stay_silent"
    intervention_type = decision.intervention_type or "clarify_decision_point"
    targets = [target for target in decision.target_participants if target in {"A", "B", "group"}] or ["group"]
    valid_sequences = {
        item["sequence"] for item in db.fetch_all(
            "SELECT sequence FROM messages WHERE room_id = ? AND sender_type = 'participant'",
            (event["room_id"],),
        )
    }
    replies = [sequence for sequence in decision.reply_to_sequences if sequence in valid_sequences]
    if event["trigger_sequence"] not in replies:
        replies.append(event["trigger_sequence"])
    reason = decision.reason.strip() or "No reason provided."
    return final_decision, intervention_type, targets, replies, reason


def record_generation_attempt(
    event_id: int,
    *,
    stage: str,
    attempt: int,
    outcome: str,
    raw_text: str,
    latency_ms: int | None,
    error: str | None,
) -> None:
    event = db.fetch_one(
        "SELECT room_id, generation_attempts_json FROM ai_events WHERE id = ?", (event_id,),
    )
    if not event:
        return
    try:
        attempts = json.loads(event["generation_attempts_json"] or "[]")
    except (json.JSONDecodeError, TypeError):
        attempts = []
    attempts.append({
        "stage": stage,
        "attempt": attempt,
        "outcome": outcome,
        "latency_ms": latency_ms,
        "raw_text": raw_text,
        "error": error,
        "completed_at": utc_now(),
    })
    db.execute(
        "UPDATE ai_events SET generation_attempts_json = ? WHERE id = ?",
        (json.dumps(attempts, ensure_ascii=False), event_id),
    )
    autosave_group_for_room_id(int(event["room_id"]))


async def call_ai_with_structured_retry(
    event_id: int,
    stage: str,
    operation: Callable[[], Awaitable[Any]],
) -> Any:
    for attempt in (1, 2):
        try:
            result = await operation()
        except StructuredOutputError as error:
            record_generation_attempt(
                event_id,
                stage=stage,
                attempt=attempt,
                outcome="structured_output_error",
                raw_text=error.raw_text,
                latency_ms=error.latency_ms,
                error=str(error),
            )
            if attempt == 2:
                raise
        else:
            record_generation_attempt(
                event_id,
                stage=stage,
                attempt=attempt,
                outcome="success",
                raw_text=result.raw_text,
                latency_ms=result.latency_ms,
                error=None,
            )
            return result
    raise RuntimeError("Structured output retry did not return a result.")


async def generate_preview_event(event_id: int) -> dict[str, str]:
    event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (event_id,))
    if not event:
        return {"status": "error", "reason": "Preview event not found."}
    room_id = int(event["room_id"])
    room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,)) or {}
    try:
        request_payload = json.loads(event["request_messages_json"])
        instructions = request_payload["instructions"]
        input_items = request_payload["input"]
        source_catalog = room_source_catalog(room)
        search_latency_ms = 0
        if live_web_search_enabled(room):
            search_result = await run_live_web_search(event_id, room)
            if search_result is None:
                return {"status": "web_search_error", "reason": "Live web search failed; C stayed silent."}
            search, source_catalog = search_result
            trigger = db.fetch_one(
                """SELECT * FROM messages WHERE room_id = ? AND sender_type = 'participant'
                ORDER BY sequence DESC LIMIT 1""",
                (room_id,),
            )
            history, input_items = room_history_input(room_id)
            if not trigger:
                db.execute(
                    "UPDATE ai_events SET status = 'preview_stale', stale_at = ? WHERE id = ?",
                    (utc_now(), event_id),
                )
                return {"status": "skipped", "reason": "No participant message remained for the preview."}
            instructions = (
                f"{room['prompt_content']}\n\n"
                f"{live_web_evidence_prompt(search, source_catalog, room.get('language') or 'en')}"
            )
            request_payload = {
                "instructions": instructions,
                "input": input_items,
                "web_search_query": (
                    db.fetch_one(
                        """SELECT query FROM ai_web_searches WHERE ai_event_id = ?
                        ORDER BY attempt LIMIT 1""",
                        (event_id,),
                    ) or {}
                ).get("query"),
            }
            db.execute(
                """UPDATE ai_events SET status = 'preview_generating', trigger_message_id = ?,
                trigger_sequence = ?, responded_through_sequence = ?, request_messages_json = ?, error = NULL
                WHERE id = ? AND status = 'web_searching'""",
                (
                    trigger["id"], trigger["sequence"], history[-1]["sequence"] if history else None,
                    json.dumps(request_payload, ensure_ascii=False), event_id,
                ),
            )
            search_latency_ms = sum(
                int(attempt.get("latency_ms") or 0) for attempt in db.web_searches_for_event(event_id)
            )
            event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (event_id,)) or event
            if event["status"] != "preview_generating":
                return {"status": "skipped", "reason": "The preview became stale."}
        result = await call_ai_with_structured_retry(
            event_id,
            "preview_response",
            lambda: ai_provider.complete(
                instructions, input_items, model=event["model"],
                reasoning_effort=event["reasoning_effort"], max_output_tokens=event["max_output_tokens"],
                allowed_source_ids=set(source_catalog),
                require_source=live_web_search_enabled(room),
            ),
        )
        event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (event_id,)) or event
        if event["status"] != "preview_generating":
            return {"status": "skipped", "reason": "The preview became stale."}
        latest_participant = db.fetch_one(
            """SELECT sequence FROM messages WHERE room_id = ? AND sender_type = 'participant'
            ORDER BY sequence DESC LIMIT 1""",
            (room_id,),
        )
        if (
            latest_participant
            and int(latest_participant["sequence"]) != int(event["trigger_sequence"])
        ):
            db.execute(
                """UPDATE ai_events SET status = 'preview_stale', stale_at = ?
                WHERE id = ? AND status = 'preview_generating'""",
                (utc_now(), event_id),
            )
            return {"status": "skipped", "reason": "The preview became stale after a newer message."}
        sentences, targets, replies, dialogue_act = normalized_result(result, event)
        response_json = json.dumps(
            {
                "dialogue_act": dialogue_act, "target_participants": targets,
                "reply_to_sequences": replies, "sentences": sentences,
            },
            ensure_ascii=False,
        )
        cited_ids = list(dict.fromkeys(
            source_id for sentence in sentences for source_id in sentence["source_ids"]
        ))
        citations = [source_catalog[source_id] for source_id in cited_ids]
        response_text = " ".join(sentence["text"] for sentence in sentences)
        db.execute(
            """UPDATE ai_events SET response_text = ?, response_json = ?, target_participants_json = ?,
            reply_to_sequences_json = ?, dialogue_act = ?, latency_ms = ?, error = NULL,
            citations_json = ?, status = 'preview_ready'
            WHERE id = ? AND status = 'preview_generating'""",
            (
                response_text, response_json, json.dumps(targets), json.dumps(replies),
                dialogue_act, search_latency_ms + result.latency_ms,
                json.dumps(citations, ensure_ascii=False), event_id,
            ),
        )
        return {"status": "preview_ready", "message": response_text}
    except asyncio.CancelledError:
        raise
    except Exception as error:
        db.execute("UPDATE ai_events SET status = 'error', error = ? WHERE id = ?", (str(error), event_id))
        return {"status": "error", "reason": str(error)}
    finally:
        autosave_group_for_room_id(room_id)
        active = room_tasks.get(room_id)
        if active and active[0] == event_id and active[1] is asyncio.current_task():
            room_tasks.pop(room_id, None)


async def deliver_approved_event(event_id: int) -> dict[str, str]:
    event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (event_id,))
    if not event or not event["response_json"]:
        return {"status": "error", "reason": "The approved preview has no stored response."}
    room_id = int(event["room_id"])
    is_muca = event.get("ai_mode") == "muca_ai"
    response = json.loads(event["response_json"])
    emitted_indexes = {
        row["sentence_index"] for row in db.fetch_all(
            "SELECT sentence_index FROM messages WHERE ai_event_id = ? AND sentence_index IS NOT NULL", (event_id,)
        )
    }
    try:
        room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,)) or {}
        source_catalog = event_source_catalog(event_id, room)
        for index, sentence_value in enumerate(response["sentences"]):
            if index in emitted_indexes:
                continue
            active = room_tasks.get(room_id)
            if not active or active[0] != event_id:
                status = interruption_status("sending", event_id) or "interrupted_delivery"
                db.execute(
                    "UPDATE ai_events SET status = ? WHERE id = ? AND status = 'sending'",
                    (status, event_id),
                )
                return {"status": "skipped", "reason": "C response delivery was interrupted."}
            if isinstance(sentence_value, str):
                sentence = {"text": sentence_value, "source_ids": []}
            else:
                sentence = sentence_value
            safe_text = sanitize_participant_ai_text(sentence["text"])
            if not safe_text:
                db.execute(
                    "UPDATE ai_events SET status = 'error', error = ? WHERE id = ?",
                    ("C response became empty after removing participant-facing source metadata.", event_id),
                )
                return {"status": "error", "reason": "C response did not contain participant-safe text."}
            citations = [
                source_catalog[source_id]
                for source_id in sentence.get("source_ids", [])
                if source_id in source_catalog
            ]
            message = db.add_message(
                room_id, "ai", "C", safe_text, ai_event_id=event_id,
                reply_to_sequences_json=event["reply_to_sequences_json"],
                target_participants_json=event["target_participants_json"], sentence_index=index,
                citations_json=json.dumps(citations, ensure_ascii=False),
            )
            autosave_group_for_room_id(room_id)
            if is_muca:
                await ai_log_hub.emit(
                    room_id=room_id,
                    ai_event_id=event_id,
                    stage="c_message_delivered",
                    message=f"C sentence {index + 1} was delivered to participants.",
                    details={"content": safe_text, "source_ids": sentence.get("source_ids", [])},
                )
            await manager.broadcast(
                room_id,
                {"type": "message", "message": participant_message(message)},
                admin_event={"type": "message", "message": admin_message(message)},
            )
            if index < len(response["sentences"]) - 1:
                await asyncio.sleep(settings.ai_sentence_delay_seconds)
        db.execute("UPDATE ai_events SET status = 'completed' WHERE id = ? AND status = 'sending'", (event_id,))
        if is_muca:
            await ai_log_hub.emit(
                room_id=room_id,
                ai_event_id=event_id,
                stage="intervention_completed",
                message="MUCA intervention completed.",
            )
        return {"status": "completed", "message": event["response_text"]}
    except asyncio.CancelledError:
        raise
    except Exception as error:
        db.execute("UPDATE ai_events SET status = 'error', error = ? WHERE id = ?", (str(error), event_id))
        if is_muca:
            await ai_log_hub.emit(
                room_id=room_id,
                ai_event_id=event_id,
                stage="delivery_error",
                level="error",
                message=f"C delivery failed: {str(error) or type(error).__name__}",
            )
        return {"status": "error", "reason": str(error)}
    finally:
        autosave_group_for_room_id(room_id)
        active = room_tasks.get(room_id)
        if active and active[0] == event_id and active[1] is asyncio.current_task():
            room_tasks.pop(room_id, None)


async def run_room_task(
    room_id: int, event_id: int, coroutine: Coroutine[Any, Any, dict[str, str]]
) -> dict[str, str]:
    task = asyncio.create_task(coroutine)
    room_tasks[room_id] = (event_id, task)
    try:
        return await task
    except asyncio.CancelledError:
        return {"status": "skipped", "reason": "The C task was interrupted by a new participant message."}


async def generate_preview(room_id: int) -> dict[str, str]:
    room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
    if not room or room["status"] != "active" or not room.get("started_at"):
        return {"status": "skipped", "reason": "The room is not active."}
    if room.get("ai_mode") != "oz_ai":
        return {"status": "skipped", "reason": "Manual preview is only available in OZ AI rooms."}
    if room_id in room_tasks:
        return {"status": "skipped", "reason": "A C preview or delivery is already in progress."}
    trigger = latest_room_message(room_id)
    if not trigger or trigger["sender_type"] != "participant" or trigger["sequence"] <= latest_published_trigger_sequence(room_id):
        return {"status": "skipped", "reason": "C must wait for a new message from A or B."}
    history, input_items = room_history_input(room_id)
    event_id = db.create_preview_event(
        room_id=room_id, trigger_message_id=trigger["id"], trigger_sequence=trigger["sequence"],
        trigger_reason="manual_admin_preview", prompt_version=room["prompt_version"], provider="openai",
        model=room["model"] or settings.openai_model,
        reasoning_effort=room["reasoning_effort"] or settings.openai_reasoning_effort,
        max_output_tokens=room["max_output_tokens"] or settings.ai_max_output_tokens,
        request_messages_json=json.dumps(
            {"instructions": room["prompt_content"], "input": input_items}, ensure_ascii=False
        ),
        responded_through_sequence=history[-1]["sequence"] if history else None,
    )
    if event_id is None:
        return {"status": "skipped", "reason": "C must wait for a new message from A or B."}
    autosave_group_for_room_id(room_id)
    return await run_room_task(room_id, event_id, generate_preview_event(event_id))


def schedule_muca_intervention(room_id: int) -> None:
    task = asyncio.create_task(run_muca_intervention(room_id))
    room_tasks[room_id] = (None, task)


def schedule_pending_muca_intervention(room_id: int) -> None:
    if room_id not in pending_muca_rooms or room_id in room_tasks:
        return
    pending_muca_rooms.discard(room_id)
    room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
    trigger = db.fetch_one(
        """SELECT sequence FROM messages WHERE room_id = ? AND sender_type = 'participant'
        ORDER BY sequence DESC LIMIT 1""",
        (room_id,),
    )
    if (
        room
        and room["status"] == "active"
        and room.get("started_at")
        and room.get("ai_mode") == "muca_ai"
        and trigger
        and int(trigger["sequence"]) > latest_published_trigger_sequence(room_id)
    ):
        schedule_muca_intervention(room_id)


async def run_muca_intervention(room_id: int) -> dict[str, str]:
    try:
        await asyncio.sleep(settings.muca_debounce_seconds)
        return await generate_muca_response(room_id)
    except asyncio.CancelledError:
        return {"status": "skipped", "reason": "The MUCA intervention was interrupted by a new participant message."}
    finally:
        active = room_tasks.get(room_id)
        if active and active[1] is asyncio.current_task():
            room_tasks.pop(room_id, None)
        schedule_pending_muca_intervention(room_id)


def intervention_type_on_cooldown(room_id: int, intervention_type: str, cooldown: int | None) -> bool:
    if not cooldown or not intervention_type:
        return False
    last = db.fetch_one(
        """SELECT MAX(m.sequence) AS seq FROM messages m JOIN ai_events e ON e.id = m.ai_event_id
        WHERE m.room_id = ? AND m.sender_type = 'ai' AND e.intervention_type = ?""",
        (room_id, intervention_type),
    )
    if not last or not last["seq"]:
        return False
    since = db.fetch_one(
        "SELECT COUNT(*) AS count FROM messages WHERE room_id = ? AND sender_type = 'participant' AND sequence > ?",
        (room_id, last["seq"]),
    )
    return bool(since and since["count"] < cooldown)


async def generate_muca_response(room_id: int) -> dict[str, str]:
    event_id: int | None = None
    room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
    if (
        not room or room["status"] != "active" or not room.get("started_at")
        or room.get("ai_mode") != "muca_ai"
    ):
        return {"status": "skipped", "reason": "The room is not an active MUCA AI room."}
    warmup = room.get("muca_warmup_messages")
    if warmup:
        participant_total = db.fetch_one(
            "SELECT COUNT(*) AS count FROM messages WHERE room_id = ? AND sender_type = 'participant'",
            (room_id,),
        )
        if participant_total and participant_total["count"] < warmup:
            await ai_log_hub.emit(
                room_id=room_id,
                stage="warmup_wait",
                message=f"C is waiting for warm-up messages ({participant_total['count']}/{warmup}).",
            )
            return {"status": "skipped", "reason": "C is warming up while A and B start the discussion."}
    min_gap = room.get("muca_min_gap_messages")
    if min_gap:
        last_ai = db.fetch_one(
            """SELECT MAX(m.sequence) AS seq FROM messages m
            JOIN ai_events e ON e.id = m.ai_event_id
            WHERE m.room_id = ? AND m.sender_type = 'ai' AND e.trigger_reason != 'room_opening'""",
            (room_id,),
        )
        if last_ai and last_ai["seq"]:
            since = db.fetch_one(
                "SELECT COUNT(*) AS count FROM messages WHERE room_id = ? AND sender_type = 'participant' AND sequence > ?",
                (room_id, last_ai["seq"]),
            )
            if since and since["count"] < min_gap:
                await ai_log_hub.emit(
                    room_id=room_id,
                    stage="minimum_gap_wait",
                    message=f"C is waiting for more A/B messages ({since['count']}/{min_gap}).",
                )
                return {"status": "skipped", "reason": "C is waiting for more discussion before intervening again."}
    trigger = latest_room_message(room_id)
    if not trigger or trigger["sender_type"] != "participant" or trigger["sequence"] <= latest_published_trigger_sequence(room_id):
        await ai_log_hub.emit(
            room_id=room_id,
            stage="no_new_trigger",
            message="No new A/B message is available for C to evaluate.",
        )
        return {"status": "skipped", "reason": "C must wait for a new message from A or B."}
    history, input_items = room_history_input(room_id)
    judge_instructions = build_intervention_judge_prompt(room["topic"], room.get("language") or "en")
    judge_request = {"instructions": judge_instructions, "input": input_items}
    event_id = db.create_muca_event(
        room_id=room_id, trigger_message_id=trigger["id"], trigger_sequence=trigger["sequence"],
        prompt_version=room["prompt_version"], provider="openai", model=room["model"] or settings.openai_model,
        reasoning_effort=room["reasoning_effort"] or settings.openai_reasoning_effort,
        max_output_tokens=room["max_output_tokens"] or settings.ai_max_output_tokens,
        request_messages_json=json.dumps({"judge": judge_request}, ensure_ascii=False),
        responded_through_sequence=history[-1]["sequence"] if history else None,
    )
    if event_id is None:
        return {"status": "skipped", "reason": "C must wait for a new message from A or B."}
    await ai_log_hub.emit(
        room_id=room_id,
        ai_event_id=event_id,
        stage="judge_started",
        message=f"Intervention Judge started for participant message #{trigger['sequence']}.",
        details={"trigger_sequence": trigger["sequence"]},
    )
    autosave_group_for_room_id(room_id)
    current_task = asyncio.current_task()
    if current_task:
        room_tasks[room_id] = (event_id, current_task)
    try:
        judge = await call_ai_with_structured_retry(
            event_id,
            "judge",
            lambda: ai_provider.judge_intervention(
                judge_instructions, input_items, model=room["model"] or settings.openai_model,
                reasoning_effort=room["reasoning_effort"] or settings.openai_reasoning_effort,
                max_output_tokens=512,
            ),
        )
        event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (event_id,))
        if not event or event["status"] != "judge_generating":
            return {"status": "skipped", "reason": "The MUCA judge event was interrupted."}
        decision, intervention_type, targets, replies, reason = normalized_judge(judge, event)
        # MUCA-style per-type cool-down: a facilitation move cannot repeat until a few
        # participant messages have passed, so C does not lean on the same move twice in a row.
        if decision == "respond" and intervention_type_on_cooldown(
            room_id, intervention_type, room.get("muca_cooldown_messages")
        ):
            decision = "stay_silent"
            reason = f"[cooldown] '{intervention_type}' was used recently. {reason}"
        await ai_log_hub.emit(
            room_id=room_id,
            ai_event_id=event_id,
            stage="judge_completed",
            message=f"Judge decision: {decision} ({intervention_type}).",
            details={
                "decision": decision,
                "intervention_type": intervention_type,
                "targets": targets,
                "reply_to_sequences": replies,
                "reason": reason,
                "latency_ms": judge.latency_ms,
            },
        )
        judge_json = json.dumps(
            {
                "decision": decision, "intervention_type": intervention_type,
                "target_participants": targets, "reply_to_sequences": replies, "reason": reason,
            },
            ensure_ascii=False,
        )
        if decision == "stay_silent":
            db.execute(
                """UPDATE ai_events SET status = 'judge_stay_silent', intervention_decision = ?,
                intervention_type = ?, intervention_reason = ?, target_participants_json = ?,
                reply_to_sequences_json = ?, judge_response_json = ?, latency_ms = ?, error = NULL
                WHERE id = ? AND status = 'judge_generating'""",
                (
                    decision, intervention_type, reason, json.dumps(targets), json.dumps(replies),
                    judge_json, judge.latency_ms, event_id,
                ),
            )
            await ai_log_hub.emit(
                room_id=room_id,
                ai_event_id=event_id,
                stage="c_stayed_silent",
                message="C stayed silent after the Judge decision.",
                details={"reason": reason},
            )
            return {"status": "judge_stay_silent", "message": reason}

        source_catalog = room_source_catalog(room)
        search_latency_ms = 0
        evidence_prompt = ""
        if room.get("research_brief_snapshot_json"):
            brief = parsed_research_brief(room) or {}
            await ai_log_hub.emit(
                room_id=room_id,
                ai_event_id=event_id,
                stage="brief_loaded",
                message=f"Frozen {brief.get('topic_id') or room.get('topic_id')} research brief loaded.",
                details={
                    "topic_version": brief.get("topic_version"),
                    "source_count": len(source_catalog),
                    "retrieved_at": brief.get("retrieved_at"),
                },
            )
        if live_web_search_enabled(room):
            db.execute(
                """UPDATE ai_events SET intervention_decision = ?, intervention_type = ?,
                intervention_reason = ?, target_participants_json = ?, reply_to_sequences_json = ?,
                judge_response_json = ?, latency_ms = ?, error = NULL
                WHERE id = ? AND status = 'judge_generating'""",
                (
                    decision, intervention_type, reason, json.dumps(targets), json.dumps(replies),
                    judge_json, judge.latency_ms, event_id,
                ),
            )
            search_result = await run_live_web_search(event_id, room)
            if search_result is None:
                return {"status": "web_search_error", "reason": "Live web search failed; C stayed silent."}
            search, source_catalog = search_result
            history, input_items = room_history_input(room_id)
            trigger = db.fetch_one(
                """SELECT * FROM messages WHERE room_id = ? AND sender_type = 'participant'
                ORDER BY sequence DESC LIMIT 1""",
                (room_id,),
            )
            if not trigger:
                db.execute(
                    "UPDATE ai_events SET status = 'generation_interrupted', error = ? WHERE id = ?",
                    ("No participant message remained after live web search.", event_id),
                )
                return {"status": "skipped", "reason": "No participant message remained."}
            evidence_prompt = live_web_evidence_prompt(
                search, source_catalog, room.get("language") or "en",
            )
            search_latency_ms = sum(
                int(attempt.get("latency_ms") or 0) for attempt in db.web_searches_for_event(event_id)
            )
            event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (event_id,)) or event
            event["trigger_sequence"] = trigger["sequence"]
            event["trigger_message_id"] = trigger["id"]
        intervention_context = build_intervention_context(intervention_type, reason, targets, replies)
        final_instructions = f"{room['prompt_content']}\n\n{intervention_context}"
        if evidence_prompt:
            final_instructions = f"{final_instructions}\n\n{evidence_prompt}"
        final_request = {"instructions": final_instructions, "input": input_items}
        if live_web_search_enabled(room):
            final_request["web_search_query"] = (
                db.fetch_one(
                    """SELECT query FROM ai_web_searches WHERE ai_event_id = ?
                    ORDER BY attempt LIMIT 1""",
                    (event_id,),
                ) or {}
            ).get("query")
        status_before_generation = "web_searching" if live_web_search_enabled(room) else "judge_generating"
        db.execute(
            """UPDATE ai_events SET status = 'auto_generating', intervention_decision = ?,
            intervention_type = ?, intervention_reason = ?, target_participants_json = ?,
            reply_to_sequences_json = ?, judge_response_json = ?, request_messages_json = ?,
            trigger_message_id = ?, trigger_sequence = ?, responded_through_sequence = ?,
            latency_ms = ?, error = NULL WHERE id = ? AND status = ?""",
            (
                decision, intervention_type, reason, json.dumps(targets), json.dumps(replies),
                judge_json, json.dumps({"judge": judge_request, "final": final_request}, ensure_ascii=False),
                event.get("trigger_message_id"), event["trigger_sequence"],
                history[-1]["sequence"] if history else None,
                judge.latency_ms + search_latency_ms, event_id, status_before_generation,
            ),
        )
        event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (event_id,)) or event
        if event["status"] != "auto_generating":
            return {"status": "skipped", "reason": "The MUCA response event was interrupted."}
        await ai_log_hub.emit(
            room_id=room_id,
            ai_event_id=event_id,
            stage="response_started",
            message="C response generation started.",
            details={"source_count": len(source_catalog)},
        )
        result = await call_ai_with_structured_retry(
            event_id,
            "response",
            lambda: ai_provider.complete(
                final_instructions, input_items, model=room["model"] or settings.openai_model,
                reasoning_effort=room["reasoning_effort"] or settings.openai_reasoning_effort,
                max_output_tokens=room["max_output_tokens"] or settings.ai_max_output_tokens,
                allowed_source_ids=set(source_catalog),
                require_source=live_web_search_enabled(room),
            ),
        )
        event = db.fetch_one("SELECT * FROM ai_events WHERE id = ?", (event_id,))
        if not event or event["status"] != "auto_generating":
            return {"status": "skipped", "reason": "The MUCA response event was interrupted."}
        sentences, result_targets, result_replies, dialogue_act = normalized_result(result, event)
        response_json = json.dumps(
            {
                "dialogue_act": dialogue_act, "target_participants": result_targets,
                "reply_to_sequences": result_replies, "sentences": sentences,
            },
            ensure_ascii=False,
        )
        cited_ids = list(dict.fromkeys(
            source_id for sentence in sentences for source_id in sentence["source_ids"]
        ))
        citations = [source_catalog[source_id] for source_id in cited_ids]
        response_text = " ".join(sentence["text"] for sentence in sentences)
        await ai_log_hub.emit(
            room_id=room_id,
            ai_event_id=event_id,
            stage="response_ready",
            message="C response generation completed.",
            details={
                "content": response_text,
                "dialogue_act": dialogue_act,
                "source_ids": cited_ids,
                "latency_ms": result.latency_ms,
            },
        )
        db.execute(
            """UPDATE ai_events SET response_text = ?, response_json = ?, target_participants_json = ?,
            reply_to_sequences_json = ?, dialogue_act = ?, latency_ms = ?, error = NULL,
            citations_json = ?, status = 'sending', approved_at = ?
            WHERE id = ? AND status = 'auto_generating'""",
            (
                response_text, response_json, json.dumps(result_targets), json.dumps(result_replies),
                dialogue_act, judge.latency_ms + search_latency_ms + result.latency_ms,
                json.dumps(citations, ensure_ascii=False), utc_now(), event_id,
            ),
        )
        return await deliver_approved_event(event_id)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        if event_id is not None:
            db.execute(
                """UPDATE ai_events SET status = 'error', error = ?
                WHERE id = ? AND status != 'web_search_error'""",
                (str(error), event_id),
            )
        await ai_log_hub.emit(
            room_id=room_id,
            ai_event_id=event_id,
            stage="ai_error",
            level="error",
            message=f"MUCA AI task failed: {str(error) or type(error).__name__}",
        )
        return {"status": "error", "reason": str(error)}
    finally:
        autosave_group_for_room_id(room_id)


async def recover_ai_events() -> None:
    now = utc_now()
    db.execute(
        """UPDATE ai_web_searches SET status = 'error', error = COALESCE(error, ?), completed_at = ?
        WHERE status = 'searching'""",
        ("Backend restarted before the web search completed.", now),
    )
    db.execute(
        "UPDATE ai_events SET status = 'preview_stale', stale_at = ? WHERE status = 'preview_generating'",
        (now,),
    )
    db.execute(
        """UPDATE ai_events SET status = 'preview_stale', stale_at = ?, error = COALESCE(error, ?)
        WHERE status = 'web_searching' AND ai_mode = 'oz_ai'""",
        (now, "Backend restarted before the OZ web search completed."),
    )
    db.execute(
        """UPDATE ai_events SET status = 'web_search_error', error = COALESCE(error, ?)
        WHERE status = 'web_searching' AND ai_mode = 'muca_ai'""",
        ("Backend restarted before the MUCA web search completed.",),
    )
    db.execute(
        """UPDATE ai_events SET status = 'error', error = COALESCE(error, ?)
        WHERE status IN ('judge_generating', 'auto_generating')""",
        ("Backend restarted before the MUCA AI task completed.",),
    )
    db.execute(
        """UPDATE ai_events SET status = CASE WHEN EXISTS (
            SELECT 1 FROM messages WHERE messages.ai_event_id = ai_events.id
        ) THEN 'interrupted_delivery' ELSE 'generation_interrupted' END
        WHERE status = 'sending'""",
    )


async def stop_background_tasks() -> None:
    tasks = (
        [task for _, task in room_tasks.values()]
        + list(opening_tasks.values())
        + list(topic_brief_tasks.values())
    )
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    room_tasks.clear()
    opening_tasks.clear()
    topic_brief_tasks.clear()
    pending_muca_rooms.clear()


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.initialize(PROMPT_VERSION)
    sim_db.initialize(PROMPT_VERSION)
    await recover_ai_events()
    await recover_room_openings()
    autosave_all_groups()
    yield
    await stop_simulation()
    await stop_background_tasks()


app = FastAPI(title="Group Discussion Study", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=[settings.frontend_origin], allow_credentials=True,
    allow_methods=["*"], allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str | bool]:
    return {
        "status": "ok", "ai_model": settings.openai_model, "ai_ready": True,
        "prompt_version": PROMPT_VERSION,
    }


@app.post("/api/admin/login")
def admin_login(payload: AdminLoginRequest, request: Request, response: Response) -> dict[str, bool]:
    ip_address = request.client.host if request.client else "unknown"
    since = (datetime.now(timezone.utc) - timedelta(seconds=settings.admin_login_window_seconds)).isoformat()
    if db.count_login_attempts(ip_address, since) >= settings.admin_login_attempts:
        raise HTTPException(status_code=429, detail="Too many login attempts. Please try again later.")
    if not (
        secrets.compare_digest(payload.username, settings.admin_username)
        and secrets.compare_digest(payload.password, settings.admin_password)
    ):
        db.record_login_failure(ip_address, since)
        raise HTTPException(status_code=401, detail="Incorrect username or password.")
    db.clear_login_failures(ip_address)
    raw_token = secrets.token_urlsafe(32)
    db.create_session(token_hash(raw_token), "admin", expires_at(settings.admin_session_seconds))
    set_session_cookie(response, ADMIN_COOKIE, raw_token, settings.admin_session_seconds)
    return {"authenticated": True}


@app.get("/api/admin/session", dependencies=[Depends(require_admin_session)])
def admin_session() -> dict[str, bool]:
    return {"authenticated": True}


@app.post("/api/admin/logout", dependencies=[Depends(require_admin_session)])
def admin_logout(response: Response, admin_token: str | None = Cookie(default=None, alias=ADMIN_COOKIE)) -> dict[str, str]:
    if admin_token:
        db.revoke_session(token_hash(admin_token))
    clear_session_cookie(response, ADMIN_COOKIE)
    return {"status": "logged_out"}


def admin_group_payload(group_id: int) -> dict[str, Any]:
    group = db.fetch_one(
        """SELECT eg.*, e.name AS experiment_name
        FROM experiment_groups eg JOIN experiments e ON e.id = eg.experiment_id
        WHERE eg.id = ?""",
        (group_id,),
    )
    if not group:
        raise HTTPException(status_code=404, detail="Experiment group not found.")
    rooms = db.fetch_all(
        """SELECT r.*,
        (SELECT COUNT(*) FROM participants p WHERE p.room_id = r.id) AS participant_count,
        (SELECT COUNT(*) FROM initial_opinions o WHERE o.room_id = r.id) AS initial_opinion_count,
        (SELECT COUNT(*) FROM post_opinions o WHERE o.room_id = r.id) AS post_opinion_count,
        (SELECT status FROM final_answers f WHERE f.room_id = r.id) AS final_answer_status,
        (SELECT COUNT(*) FROM ai_events a WHERE a.room_id = r.id) AS ai_event_count,
        (SELECT error FROM ai_events a WHERE a.room_id = r.id ORDER BY a.id DESC LIMIT 1) AS latest_ai_error,
        EXISTS(
            SELECT 1 FROM messages latest WHERE latest.room_id = r.id
            AND latest.sequence = (SELECT MAX(sequence) FROM messages WHERE room_id = r.id)
            AND latest.sender_type = 'participant'
            AND latest.sequence > COALESCE((
                SELECT MAX(trigger_sequence) FROM ai_events WHERE room_id = r.id
                AND status IN ('judge_generating', 'web_searching', 'web_search_error',
                'auto_generating', 'judge_stay_silent', 'sending', 'completed', 'interrupted_delivery')
            ), 0)
        ) AS has_pending_participant_message,
        EXISTS(
            SELECT 1 FROM ai_events WHERE room_id = r.id
            AND status IN ('preview_generating', 'judge_generating', 'web_searching',
            'auto_generating', 'sending')
        ) AS ai_in_progress
        FROM rooms r WHERE r.experiment_group_id = ? ORDER BY r.round_number""",
        (group_id,),
    )
    for room in rooms:
        room["has_pending_participant_message"] = bool(room["has_pending_participant_message"])
        room["ai_in_progress"] = bool(room["ai_in_progress"])
        room["discussion_phase"] = (
            "waiting" if room["status"] == "waiting"
            else "closed" if room["status"] == "closed"
            else "discussion" if room.get("started_at")
            else "opening"
        )
    invite_cards = db.fetch_all(
        """SELECT role, invite_code, stable_id, display_name, consent_version, consented_at, joined_at
        FROM group_participants WHERE experiment_group_id = ? ORDER BY invite_order""",
        (group_id,),
    )
    return {
        **group,
        "rooms": rooms,
        "invite_cards": invite_cards,
        "export_status": group_export_status(group["code"]),
    }


def least_used_counterbalance_cell(data_classification: str) -> str:
    counts = {cell: 0 for cell in COUNTERBALANCE}
    for row in db.fetch_all(
        """SELECT counterbalance_cell, COUNT(*) AS count FROM experiment_groups
        WHERE data_classification = ? GROUP BY counterbalance_cell""",
        (data_classification,),
    ):
        counts[row["counterbalance_cell"]] = int(row["count"])
    return min(COUNTERBALANCE, key=lambda cell: (counts[cell], cell))


def topic_brief_search_query(topic_id: str) -> str:
    return (
        "次の大学グループ課題について、日本国内の現在の情報をWeb検索し、"
        "参加者の提案を独立に評価するための調査メモを作成してください。"
        "実行上の制約、費用の目安、計算に使える事実、反対材料、トレードオフを優先し、"
        "公的機関、大学、事業者などの信頼できる情報を複数参照してください。"
        "完成した最終回答や選択肢一覧は作らず、商品や活動を選ばないでください。"
        "具体的な時刻表、販売目標数、総費用、売上、利益を組み合わせた完成案も作らないで"
        "ください。各情報は引用元が分かる独立した事実として記述してください。\n\n"
        f"Topic {topic_id}:\n{TOPICS[topic_id]}"
    )


def parsed_json_value(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return fallback


def topic_brief_payload(topic_id: str, row: dict[str, Any] | None = None) -> dict[str, Any]:
    if not row:
        return {
            "topic_id": topic_id,
            "topic_version": TOPIC_VERSION,
            "status": "missing",
            "model": settings.openai_model,
            "search_query": topic_brief_search_query(topic_id),
            "brief": None,
            "sources": [],
            "updated_at": None,
            "completed_at": None,
            "locked_at": None,
            "error": None,
        }
    return {
        "id": row["id"],
        "topic_id": topic_id,
        "topic_version": row["topic_version"],
        "status": "locked" if row.get("locked_at") else row["status"],
        "model": row["model"],
        "search_query": row["search_query"],
        "brief": parsed_json_value(row.get("brief_json"), None),
        "sources": parsed_json_value(row.get("sources_json"), []),
        "updated_at": row.get("updated_at"),
        "completed_at": row.get("completed_at"),
        "locked_at": row.get("locked_at"),
        "error": row.get("error"),
    }


def current_topic_brief_rows() -> dict[str, dict[str, Any]]:
    return {
        row["topic_id"]: row
        for row in db.fetch_all(
            "SELECT * FROM topic_research_briefs WHERE topic_version = ? ORDER BY topic_id",
            (TOPIC_VERSION,),
        )
    }


def frozen_topic_brief(row: dict[str, Any]) -> dict[str, Any]:
    normalized = parsed_json_value(row.get("brief_json"), None)
    sources = parsed_json_value(row.get("sources_json"), [])
    if row.get("status") != "ready" or not isinstance(normalized, dict) or len(sources) < 2:
        raise ValueError("J1 and J2 research briefs must both be ready before creating a group.")
    if row.get("topic_version") == TOPIC_VERSION:
        evidence = normalized.get("evidence", [])
        facts = normalized.get("facts", [])
        source_ids = {source.get("id") for source in sources}
        evidence_by_id = {item.get("id"): item for item in evidence}
        if (
            len(evidence) < 2
            or not facts
            or any(source.get("context") != BRIEF_CONTEXT for source in sources)
            or any(
                item.get("context") != BRIEF_CONTEXT
                or not item.get("source_ids")
                or any(source_id not in source_ids for source_id in item.get("source_ids", []))
                for item in evidence
            )
            or any(fact.get("context") != BRIEF_CONTEXT for fact in facts)
            or any(
                not fact.get("evidence_ids")
                or any(evidence_id not in evidence_by_id for evidence_id in fact.get("evidence_ids", []))
                or not fact.get("source_ids")
                or any(source_id not in source_ids for source_id in fact.get("source_ids", []))
                for fact in facts
            )
        ):
            raise ValueError(
                "Current research briefs require valid Japanese evidence from at least two cited sources."
            )
    return {
        "topic_id": row["topic_id"],
        "topic_version": row["topic_version"],
        "model": row["model"],
        "query": row["search_query"],
        "retrieved_at": row.get("completed_at"),
        "facts": normalized.get("facts", []),
        "planning_considerations": normalized.get("planning_considerations", []),
        "evidence": normalized.get("evidence", []),
        "sources": sources,
    }


def indexed_brief_evidence(
    search: WebSearchResult,
    sources: list[dict[str, str]],
    *,
    id_prefix: str,
) -> list[dict[str, Any]]:
    source_id_by_url = {source["url"]: source["id"] for source in sources}
    evidence: list[dict[str, Any]] = []
    for item in search.evidence or []:
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        source_ids = list(dict.fromkeys(
            source_id_by_url[url]
            for url in item.get("urls", [])
            if url in source_id_by_url
        ))
        if not source_ids:
            continue
        evidence.append({
            "id": f"{id_prefix}{len(evidence) + 1}",
            "text": text.strip(),
            "source_ids": source_ids,
            "context": BRIEF_CONTEXT,
        })
    cited_source_ids = {
        source_id for item in evidence for source_id in item["source_ids"]
    }
    if len(evidence) < 2 or len(cited_source_ids) < 2:
        raise StructuredOutputError(
            "Research brief evidence must contain at least two cited sources.",
            raw_text=json.dumps(search.raw_response, ensure_ascii=False),
        )
    return evidence


def materialize_brief_sources(
    normalized: dict[str, Any],
    evidence: list[dict[str, Any]],
) -> dict[str, Any]:
    evidence_by_id = {item["id"]: item for item in evidence}
    facts: list[dict[str, Any]] = []
    for fact in normalized.get("facts", []):
        if fact.get("context") != BRIEF_CONTEXT:
            raise StructuredOutputError("A normalized research fact has an invalid context.")
        evidence_ids = list(dict.fromkeys(fact.get("evidence_ids", [])))
        if not evidence_ids or any(evidence_id not in evidence_by_id for evidence_id in evidence_ids):
            raise StructuredOutputError("A normalized research fact cited unknown evidence.")
        if any(
            evidence_by_id[evidence_id].get("context") != BRIEF_CONTEXT
            for evidence_id in evidence_ids
        ):
            raise StructuredOutputError("A normalized research fact used evidence from another context.")
        source_ids = list(dict.fromkeys(
            source_id
            for evidence_id in evidence_ids
            for source_id in evidence_by_id[evidence_id]["source_ids"]
        ))
        if not source_ids:
            raise StructuredOutputError("A normalized research fact has no cited source.")
        fact_text = fact["text"].strip()
        if BRIEF_DECISION_PATTERN.search(fact_text):
            raise StructuredOutputError(
                "A normalized research fact contained a ready-made group decision or calculation: "
                f"{fact_text[:240]}"
            )
        evidence_text = " ".join(evidence_by_id[evidence_id]["text"] for evidence_id in evidence_ids)
        fact_numbers = re.findall(r"\d+(?:[.,]\d+)*", fact_text)
        evidence_numbers = re.findall(r"\d+(?:[.,]\d+)*", evidence_text)
        if any(
            not _brief_number_is_supported(number, evidence_numbers)
            for number in fact_numbers
        ):
            raise StructuredOutputError(
                "A normalized research fact contains a number not present in its evidence."
            )
        fact_tokens = _brief_support_tokens(fact_text)
        evidence_tokens = _brief_support_tokens(evidence_text)
        required_overlap = 1 if len(fact_tokens) < 5 else 2
        if len(fact_tokens & evidence_tokens) < required_overlap:
            raise StructuredOutputError(
                "A normalized research fact is not meaningfully supported by its evidence."
            )
        facts.append({
            "text": fact_text,
            "context": BRIEF_CONTEXT,
            "evidence_ids": evidence_ids,
            "source_ids": source_ids,
        })
    if not facts:
        raise StructuredOutputError("The research brief did not contain usable facts.")
    return {
        "facts": facts,
        "planning_considerations": normalized.get("planning_considerations", []),
        "evidence": evidence,
    }


def _brief_support_tokens(text: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", text).lower()
    latin_tokens = set(re.findall(r"[a-z]{3,}", normalized))
    japanese_tokens: set[str] = set()
    for sequence in re.findall(r"[一-龯々ぁ-んァ-ヶー]{2,}", normalized):
        japanese_tokens.update(sequence[index:index + 2] for index in range(len(sequence) - 1))
    stopwords = {
        "する", "して", "した", "こと", "ため", "また", "では", "には", "から",
        "いる", "ある", "この", "その", "必要", "場合", "情報", "大学",
    }
    return (latin_tokens | japanese_tokens) - stopwords


def _brief_number_is_supported(number: str, evidence_numbers: list[str]) -> bool:
    canonical = number.replace(",", "").replace(".", "")
    for evidence_number in evidence_numbers:
        if canonical == evidence_number.replace(",", "").replace(".", ""):
            return True
        if number.isdigit() and re.match(rf"^{re.escape(number)}[.,]\d+$", evidence_number):
            return True
    return False


async def prepare_topic_brief_task(brief_id: int, topic_id: str, query: str) -> None:
    try:
        await ai_log_hub.emit(
            stage="brief_preparing",
            message=f"Preparing fixed web research brief for {topic_id}.",
            details={"topic_id": topic_id, "topic_version": TOPIC_VERSION},
        )
        search: WebSearchResult | None = None
        last_error: Exception | None = None
        for attempt in (1, 2):
            try:
                search = await ai_provider.web_search(
                    query,
                    model=settings.openai_model,
                    timeout_seconds=settings.topic_brief_search_timeout_seconds,
                    country="JP",
                    timezone="Asia/Tokyo",
                )
                break
            except asyncio.CancelledError:
                raise
            except Exception as error:
                last_error = error
                retryable = isinstance(error, StructuredOutputError) or (
                    isinstance(error, AIRequestError) and error.retryable
                )
                if attempt == 1 and retryable:
                    await asyncio.sleep(settings.live_web_search_retry_delay_seconds)
                    continue
                raise
        if search is None:
            raise last_error or RuntimeError("Web research did not return a result.")
        sources = [
            {**source, "id": f"{topic_id}-S{index}", "context": BRIEF_CONTEXT}
            for index, source in enumerate(search.sources, start=1)
        ]
        evidence = indexed_brief_evidence(search, sources, id_prefix=f"{topic_id}-E")
        normalized: dict[str, Any] | None = None
        for attempt in (1, 2):
            try:
                normalized = await ai_provider.normalize_research_brief(
                    TOPICS[topic_id], search.text, sources, evidence,
                    model=settings.openai_model,
                )
                normalized = materialize_brief_sources(normalized, evidence)
                break
            except StructuredOutputError:
                if attempt == 2:
                    raise
        if normalized is None:
            raise RuntimeError("Research brief normalization did not return a result.")
        db.finish_topic_brief(
            brief_id,
            brief_json=json.dumps(normalized, ensure_ascii=False),
            sources_json=json.dumps(sources, ensure_ascii=False),
            search_actions_json=json.dumps(search.actions, ensure_ascii=False),
            raw_response_json=json.dumps(search.raw_response, ensure_ascii=False),
        )
        await ai_log_hub.emit(
            stage="brief_ready",
            message=f"Fixed web research brief for {topic_id} is ready.",
            details={"topic_id": topic_id, "source_count": len(sources)},
        )
    except asyncio.CancelledError:
        db.fail_topic_brief(brief_id, "Research brief preparation was cancelled.")
        raise
    except Exception as error:
        logger.exception("Topic research brief failed topic_id=%s", topic_id)
        db.fail_topic_brief(brief_id, str(error) or type(error).__name__)
        await ai_log_hub.emit(
            stage="brief_error",
            level="error",
            message=f"Fixed web research brief for {topic_id} failed: {str(error) or type(error).__name__}",
            details={"topic_id": topic_id},
        )
    finally:
        if topic_brief_tasks.get(topic_id) is asyncio.current_task():
            topic_brief_tasks.pop(topic_id, None)


@app.get("/api/admin/topic-briefs", dependencies=[Depends(require_admin_session)])
def list_topic_briefs() -> list[dict[str, Any]]:
    rows = current_topic_brief_rows()
    return [topic_brief_payload(topic_id, rows.get(topic_id)) for topic_id in ("J1", "J2")]


@app.post(
    "/api/admin/topic-briefs/{topic_id}/prepare",
    dependencies=[Depends(require_admin_session)],
    status_code=202,
)
async def prepare_topic_brief(topic_id: str) -> dict[str, Any]:
    topic_id = topic_id.upper()
    if topic_id not in {"J1", "J2"}:
        raise HTTPException(status_code=404, detail="Topic research brief not found.")
    active = topic_brief_tasks.get(topic_id)
    if active and not active.done():
        raise HTTPException(status_code=409, detail="This topic brief is already being prepared.")
    query = topic_brief_search_query(topic_id)
    try:
        row = db.begin_topic_brief(
            TOPIC_VERSION, topic_id, "ja", settings.openai_model, query,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    topic_brief_tasks[topic_id] = asyncio.create_task(
        prepare_topic_brief_task(int(row["id"]), topic_id, query)
    )
    return topic_brief_payload(topic_id, row)


@app.post("/api/admin/rooms", dependencies=[Depends(require_admin_session)], include_in_schema=False)
def create_standalone_room(payload: CreateStandaloneRoomRequest) -> dict[str, Any]:
    """Standalone rooms remain available for MUCA/OZ simulation and regression tests."""
    is_ai = payload.condition == "facilitator"
    if is_ai and payload.ai_mode == "none":
        raise HTTPException(status_code=400, detail="Facilitator rooms require oz_ai or muca_ai.")
    experiment_id = db.execute(
        "INSERT INTO experiments (name, created_at) VALUES (?, ?)",
        (payload.experiment_name, utc_now()),
    )
    ai_mode = payload.ai_mode if is_ai else "none"
    room_id = db.execute(
        """INSERT INTO rooms
        (experiment_id, code, topic, condition, ai_mode, prompt_version, prompt_content, model,
         reasoning_effort, max_output_tokens, capacity, language, discussion_duration_seconds,
         muca_warmup_messages, muca_cooldown_messages, muca_min_gap_messages, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            experiment_id, make_room_code(), payload.topic, payload.condition, ai_mode, PROMPT_VERSION,
            build_room_prompt_snapshot(payload.condition, payload.topic, payload.language) if is_ai else None,
            settings.openai_model if is_ai else None,
            settings.openai_reasoning_effort if is_ai else None,
            settings.ai_max_output_tokens if is_ai else None,
            2 if is_ai else 3, payload.language, settings.discussion_duration_seconds,
            settings.muca_warmup_messages if is_ai else None,
            settings.muca_cooldown_messages if is_ai else None,
            settings.muca_min_gap_messages if is_ai else None, utc_now(),
        ),
    )
    return db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,)) or {}


@app.post("/api/admin/groups", dependencies=[Depends(require_admin_session)])
def create_group(payload: CreateGroupRequest) -> dict[str, Any]:
    brief_rows = current_topic_brief_rows()
    if any(
        topic_id not in brief_rows or brief_rows[topic_id].get("status") != "ready"
        for topic_id in ("J1", "J2")
    ):
        raise HTTPException(
            status_code=409,
            detail="Prepare both J1 and J2 fixed web research briefs before creating a group.",
        )
    try:
        brief_snapshots = {
            topic_id: frozen_topic_brief(brief_rows[topic_id]) for topic_id in ("J1", "J2")
        }
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    cell = least_used_counterbalance_cell(payload.data_classification)
    group_code = make_group_code()
    invite_rows = [
        (role, f"P-{secrets.token_hex(6).upper()}", make_invite_code())
        for role in ("A", "B", "C")
    ]
    secrets.SystemRandom().shuffle(invite_rows)
    room_rows: list[dict[str, Any]] = []
    for round_number, (topic_id, condition) in enumerate(COUNTERBALANCE[cell], start=1):
        topic = TOPICS[topic_id]
        is_ai = condition == "facilitator"
        brief_snapshot = brief_snapshots[topic_id]
        brief_snapshot_json = json.dumps(brief_snapshot, ensure_ascii=False)
        room_rows.append({
            "round_number": round_number,
            "code": make_room_code(),
            "topic_id": topic_id,
            "topic_version": TOPIC_VERSION,
            "topic": topic,
            "condition": condition,
            "ai_mode": payload.ai_mode if is_ai else "none",
            "prompt_version": PROMPT_VERSION,
            "prompt_content": build_room_prompt_snapshot(
                condition, topic, payload.language, brief_prompt_text(brief_snapshot),
            ) if is_ai else None,
            "research_brief_id": brief_rows[topic_id]["id"],
            "research_brief_snapshot_json": brief_snapshot_json,
            "model": settings.openai_model if is_ai else None,
            "reasoning_effort": settings.openai_reasoning_effort if is_ai else None,
            "max_output_tokens": settings.ai_max_output_tokens if is_ai else None,
            "capacity": 2 if is_ai else 3,
            "discussion_duration_seconds": settings.discussion_duration_seconds,
            "muca_warmup_messages": settings.muca_warmup_messages if is_ai else None,
            "muca_cooldown_messages": settings.muca_cooldown_messages if is_ai else None,
            "muca_min_gap_messages": settings.muca_min_gap_messages if is_ai else None,
        })
    try:
        group_id = db.create_experiment_group(
            payload.experiment_name, group_code, cell, payload.data_classification,
            payload.ai_mode, payload.language,
            QUESTIONNAIRE_VERSION, invite_rows, room_rows,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    autosave_group(group_code)
    return admin_group_payload(group_id)


@app.get("/api/admin/groups", dependencies=[Depends(require_admin_session)])
def list_groups() -> list[dict[str, Any]]:
    rows = db.fetch_all("SELECT id FROM experiment_groups ORDER BY id DESC")
    return [admin_group_payload(row["id"]) for row in rows]


@app.get("/api/admin/groups/{code}", dependencies=[Depends(require_admin_session)])
def get_admin_group(code: str) -> dict[str, Any]:
    return admin_group_payload(group_by_code(code)["id"])


@app.get("/api/admin/rooms", dependencies=[Depends(require_admin_session)])
def list_rooms() -> list[dict[str, Any]]:
    rooms = db.fetch_all(
        """SELECT rooms.*, experiments.name AS experiment_name,
        (SELECT COUNT(*) FROM participants WHERE participants.room_id = rooms.id) AS participant_count,
        (SELECT COUNT(*) FROM ai_events WHERE ai_events.room_id = rooms.id) AS ai_event_count,
        (SELECT error FROM ai_events WHERE ai_events.room_id = rooms.id ORDER BY id DESC LIMIT 1) AS latest_ai_error,
        (SELECT id FROM ai_events WHERE ai_events.room_id = rooms.id ORDER BY id DESC LIMIT 1) AS latest_preview_id,
        (SELECT status FROM ai_events WHERE ai_events.room_id = rooms.id ORDER BY id DESC LIMIT 1) AS latest_preview_status,
        EXISTS(
            SELECT 1 FROM messages latest WHERE latest.room_id = rooms.id
            AND latest.sequence = (SELECT MAX(sequence) FROM messages WHERE room_id = rooms.id)
            AND latest.sender_type = 'participant'
            AND latest.sequence > COALESCE((
                SELECT MAX(trigger_sequence) FROM ai_events WHERE room_id = rooms.id
                AND status IN ('judge_generating', 'web_searching', 'web_search_error',
                'auto_generating', 'judge_stay_silent', 'sending', 'completed', 'interrupted_delivery')
            ), 0)
        ) AS has_pending_participant_message,
        EXISTS(
            SELECT 1 FROM ai_events WHERE ai_events.room_id = rooms.id
            AND ai_events.status IN ('preview_generating', 'judge_generating', 'web_searching',
            'auto_generating', 'sending')
        ) AS ai_in_progress
        FROM rooms JOIN experiments ON experiments.id = rooms.experiment_id ORDER BY rooms.id DESC"""
    )
    for room in rooms:
        room["has_pending_participant_message"] = bool(room["has_pending_participant_message"])
        room["ai_in_progress"] = bool(room["ai_in_progress"])
        room["discussion_phase"] = (
            "waiting" if room["status"] == "waiting"
            else "closed" if room["status"] == "closed"
            else "discussion" if room.get("started_at")
            else "opening"
        )
    return rooms


@app.post("/api/admin/rooms/{code}/status", dependencies=[Depends(require_admin_session)])
async def update_status(code: str, payload: StatusRequest) -> dict[str, Any]:
    room = room_by_code(code)
    if room["status"] == "closed" and payload.status != "closed":
        raise HTTPException(status_code=409, detail="A closed round cannot be reopened.")
    if payload.status == "active" and room["status"] == "active":
        if room.get("experiment_group_id") and not room.get("started_at"):
            schedule_room_opening(int(room["id"]))
        return room
    if payload.status == "active":
        if room.get("experiment_group_id"):
            readiness = db.fetch_one(
                """SELECT COUNT(*) AS participant_count,
                SUM(CASE WHEN p.consented = 1 AND gp.consented_at IS NOT NULL THEN 1 ELSE 0 END) AS consent_count,
                (SELECT COUNT(*) FROM initial_opinions o WHERE o.room_id = ?) AS opinion_count
                FROM participants p
                LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
                WHERE p.room_id = ?""",
                (room["id"], room["id"]),
            ) or {}
            required_fields = (
                ("participant_count", "participants"),
                ("consent_count", "consents"),
                ("opinion_count", "initial opinions"),
            )
        else:
            readiness = db.fetch_one(
                "SELECT COUNT(*) AS participant_count FROM participants WHERE room_id = ?",
                (room["id"],),
            ) or {}
            required_fields = (("participant_count", "participants"),)
        for field, label in required_fields:
            if int(readiness.get(field) or 0) != int(room["capacity"]):
                raise HTTPException(
                    status_code=400,
                    detail=f"Exactly {room['capacity']} {label} are required to start.",
                )
        if room.get("round_number") == 2:
            first = db.fetch_one(
                "SELECT * FROM rooms WHERE experiment_group_id = ? AND round_number = 1",
                (room["experiment_group_id"],),
            )
            post_count = db.fetch_one(
                "SELECT COUNT(*) AS count FROM post_opinions WHERE room_id = ?",
                (first["id"],),
            ) if first else None
            if not first or first["status"] != "closed" or int(post_count["count"] if post_count else 0) != int(first["capacity"]):
                raise HTTPException(
                    status_code=409,
                    detail="Round 2 starts only after round 1 is closed and everyone has submitted a post-opinion.",
                )
    if payload.status == "closed" and room.get("experiment_group_id") and not payload.force_close:
        final = db.fetch_one("SELECT status FROM final_answers WHERE room_id = ?", (room["id"],))
        if not final or final["status"] != "finalized":
            raise HTTPException(
                status_code=409,
                detail="The shared final answer is not finalized. Close again with force_close=true to preserve it as draft_unconfirmed.",
            )
    now = utc_now()
    if payload.status == "active":
        if room.get("experiment_group_id"):
            db.execute(
                """UPDATE rooms SET status = 'active', opening_scheduled_at = COALESCE(opening_scheduled_at, ?),
                ended_at = NULL WHERE id = ?""",
                (now, room["id"]),
            )
        else:
            db.execute(
                """UPDATE rooms SET status = 'active', started_at = COALESCE(started_at, ?),
                ended_at = NULL WHERE id = ?""",
                (now, room["id"]),
            )
    else:
        db.execute(
            "UPDATE rooms SET status = ?, ended_at = ? WHERE id = ?",
            (payload.status, now if payload.status == "closed" else room["ended_at"], room["id"]),
        )
    if payload.status != "active":
        pending_muca_rooms.discard(int(room["id"]))
        cancel_room_task(room["id"])
        cancel_opening_task(room["id"])
        db.stale_room_previews(room["id"])
    # Participant sessions stay valid after close so the group can answer
    # the post-discussion questionnaire; leaving or expiry revokes them.
    updated = room_by_code(code)
    await manager.broadcast(
        room["id"],
        {"type": "room_state", "room": participant_room_state(updated)},
        admin_event={"type": "room_state", "room": public_room_state(updated)},
    )
    if payload.status == "active" and room.get("experiment_group_id"):
        await ai_log_hub.emit(
            room_id=int(room["id"]),
            stage="opening_scheduled",
            message="Room entered opening phase; Moderator and C greetings are scheduled.",
            details={
                "moderator_delay_seconds": settings.moderator_opening_delay_seconds,
                "ai_delay_seconds": settings.ai_opening_delay_seconds if room["condition"] == "facilitator" else 0,
            },
        )
        schedule_room_opening(int(room["id"]))
    autosave_group_for_room_id(room["id"])
    return updated


@app.get("/api/admin/rooms/{code}/ai-preview", dependencies=[Depends(require_admin_session)])
def get_ai_preview(code: str) -> dict[str, Any] | None:
    room = room_by_code(code)
    event = db.fetch_one("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id DESC LIMIT 1", (room["id"],))
    return preview_payload(event)


@app.post("/api/admin/rooms/{code}/ai-preview", dependencies=[Depends(require_admin_session)])
async def create_ai_preview(code: str) -> dict[str, Any]:
    room = room_by_code(code)
    if room.get("ai_mode") != "oz_ai":
        raise HTTPException(status_code=409, detail="Manual preview is only available in OZ AI rooms.")
    result = await generate_preview(room["id"])
    if result["status"] == "skipped":
        raise HTTPException(status_code=400, detail=result["reason"])
    if result["status"] == "error":
        raise HTTPException(status_code=502, detail=result["reason"])
    event = db.fetch_one("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id DESC LIMIT 1", (room["id"],))
    return preview_payload(event) or {}


@app.post("/api/admin/rooms/{code}/ai-preview/{event_id}/approve", dependencies=[Depends(require_admin_session)])
async def approve_ai_preview(code: str, event_id: int) -> dict[str, str]:
    room = room_by_code(code)
    if room.get("ai_mode") != "oz_ai":
        raise HTTPException(status_code=409, detail="Manual approval is only available in OZ AI rooms.")
    event = db.approve_preview_event(room["id"], event_id)
    if not event:
        raise HTTPException(status_code=409, detail="This preview is stale, invalid, or already approved.")
    result = await run_room_task(room["id"], event_id, deliver_approved_event(event_id))
    if result["status"] == "error":
        raise HTTPException(status_code=502, detail=result["reason"])
    autosave_group_for_room_id(room["id"])
    return result


@app.post("/api/admin/rooms/{code}/ai-preview/{event_id}/discard", dependencies=[Depends(require_admin_session)])
def discard_ai_preview(code: str, event_id: int) -> dict[str, str]:
    room = room_by_code(code)
    if room.get("ai_mode") != "oz_ai":
        raise HTTPException(status_code=409, detail="Manual discard is only available in OZ AI rooms.")
    active = room_tasks.get(room["id"])
    if active and active[0] == event_id:
        cancel_room_task(room["id"])
    if not db.discard_preview_event(room["id"], event_id):
        raise HTTPException(status_code=409, detail="This preview cannot be discarded.")
    autosave_group_for_room_id(room["id"])
    return {"status": "preview_discarded"}


@app.post("/api/join")
def join(payload: JoinRequest, response: Response) -> dict[str, Any]:
    if payload.room_code and not payload.invite_code:
        room = room_by_code(payload.room_code)
        raw_token = secrets.token_urlsafe(32)
        try:
            participant = db.join_room(
                room["id"], payload.display_name, token_hash(raw_token),
                expires_at(settings.participant_session_seconds),
            )
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        set_session_cookie(response, PARTICIPANT_COOKIE, raw_token, settings.participant_session_seconds)
        participant_room = participant_room_state(room)
        return {
            "participant": public_participant(participant),
            "room": participant_room,
            "group": None,
            "rounds": [participant_room],
        }
    if not payload.invite_code:
        raise HTTPException(status_code=400, detail="An invite code is required.")
    consent_checks = (
        payload.purpose_understood,
        payload.procedure_understood,
        payload.ai_understood,
        payload.data_understood,
        payload.withdrawal_understood,
        payload.consented,
    )
    if not all(consent_checks):
        raise HTTPException(
            status_code=400,
            detail="All study explanations and consent confirmations are required to participate.",
        )
    raw_token = secrets.token_urlsafe(32)
    try:
        participant = db.join_group(
            payload.invite_code.strip().upper(), payload.display_name, CONSENT_VERSION, token_hash(raw_token),
            expires_at(settings.participant_session_seconds),
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    set_session_cookie(response, PARTICIPANT_COOKIE, raw_token, settings.participant_session_seconds)
    group_state = participant_group_state(participant)
    first_room = next((room for room in group_state["rounds"] if room["status"] != "closed"), group_state["rounds"][-1])
    if group_state["group"]:
        autosave_group(group_state["group"]["code"])
    return {"participant": public_participant(participant), "room": first_room, **group_state}


@app.post("/api/participant/leave")
def participant_leave(
    response: Response, participant_token: str | None = Cookie(default=None, alias=PARTICIPANT_COOKIE),
) -> dict[str, str]:
    if participant_token:
        db.revoke_session(token_hash(participant_token))
    clear_session_cookie(response, PARTICIPANT_COOKIE)
    return {"status": "left"}


@app.get("/api/rooms/{code}")
def get_room(code: str, participant: dict[str, Any] = Depends(participant_from_cookie)) -> dict[str, Any]:
    room = room_by_code(code)
    room_membership(participant, room)
    return {
        "room": participant_room_state(room),
        "participant": public_participant(participant),
        **participant_group_state(participant),
    }


def paged_messages(
    room_id: int,
    after_sequence: int,
    limit: int,
    *,
    include_citations: bool = False,
) -> dict[str, Any]:
    rows = db.fetch_all(
        "SELECT * FROM messages WHERE room_id = ? AND sequence > ? ORDER BY sequence LIMIT ?",
        (room_id, after_sequence, limit + 1),
    )
    messages = rows[:limit]
    return {
        "messages": [
            admin_message(message) if include_citations else participant_message(message)
            for message in messages
        ],
        "next_after_sequence": messages[-1]["sequence"] if messages else after_sequence,
        "has_more": len(rows) > limit,
    }


@app.get("/api/rooms/{code}/messages")
def get_messages(
    code: str, after_sequence: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=200),
    participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    room_membership(participant, room)
    return paged_messages(room["id"], after_sequence, limit)


def shared_final_answer_payload(room: dict[str, Any]) -> dict[str, Any] | None:
    answer = db.fetch_one(
        """SELECT f.*, p.public_id AS recorder_role, p.display_name AS recorder_name,
        gp.stable_id AS recorder_stable_id
        FROM final_answers f
        JOIN participants p ON p.id = f.recorder_participant_id
        LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
        WHERE f.room_id = ?""",
        (room["id"],),
    )
    if not answer:
        return None
    confirmations = db.fetch_all(
        """SELECT p.public_id, p.display_name, gp.stable_id, c.answer_version, c.confirmed_at
        FROM final_answer_confirmations c
        JOIN participants p ON p.id = c.participant_id
        LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
        WHERE c.room_id = ? AND c.answer_version = ? ORDER BY p.public_id""",
        (room["id"], answer["version"]),
    )
    required_roles = ["B"] if room["condition"] == "facilitator" else ["B", "C"]
    confirmed_roles = {row["public_id"] for row in confirmations}
    status = answer["status"]
    if room["status"] == "closed" and status != "finalized":
        status = "draft_unconfirmed"
    participant_confirmations = [
        {
            "public_id": row["public_id"],
            "answer_version": row["answer_version"],
            "confirmed_at": row["confirmed_at"],
        }
        for row in confirmations
    ]
    return {
        "content": answer["content"],
        "status": status,
        "version": answer["version"],
        "created_at": answer["created_at"],
        "updated_at": answer["updated_at"],
        "finalized_at": answer["finalized_at"],
        "recorder": {
            "public_id": answer["recorder_role"],
        },
        "required_confirmations": required_roles,
        "confirmations": participant_confirmations,
        "can_finalize": all(role in confirmed_roles for role in required_roles),
    }


@app.post("/api/rooms/{code}/final-answer")
async def submit_final_answer(
    code: str, payload: FinalAnswerRequest, participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    membership = room_membership(participant, room)
    if room.get("experiment_group_id") and membership["public_id"] != "A":
        raise HTTPException(status_code=403, detail="Only participant A can edit the shared final answer.")
    if room["status"] != "active" or not room.get("started_at"):
        raise HTTPException(status_code=400, detail="The discussion is not active.")
    existing_answer = db.fetch_one("SELECT status FROM final_answers WHERE room_id = ?", (room["id"],))
    if existing_answer and existing_answer["status"] == "finalized":
        raise HTTPException(status_code=409, detail="The shared final answer has already been finalized.")
    db.upsert_final_answer(room["id"], membership["id"], payload.content)
    answer = shared_final_answer_payload(room)
    autosave_group_for_room_id(room["id"])
    await manager.broadcast(room["id"], {
        "type": "final_answer",
        "final_answer": answer,
    })
    return {"final_answer": answer}


@app.get("/api/rooms/{code}/final-answer")
def get_final_answer(
    code: str, participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    room_membership(participant, room)
    return {"final_answer": shared_final_answer_payload(room)}


@app.post("/api/rooms/{code}/final-answer/confirm")
async def confirm_final_answer(
    code: str,
    payload: FinalAnswerVersionRequest,
    participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    membership = room_membership(participant, room)
    required_roles = {"B"} if room["condition"] == "facilitator" else {"B", "C"}
    if membership["public_id"] not in required_roles:
        raise HTTPException(status_code=403, detail="This role does not confirm the shared answer.")
    if room["status"] != "active" or not room.get("started_at"):
        raise HTTPException(status_code=400, detail="The discussion is not active.")
    try:
        db.confirm_final_answer(room["id"], membership["id"], payload.version)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    answer = shared_final_answer_payload(room)
    autosave_group_for_room_id(room["id"])
    await manager.broadcast(room["id"], {"type": "final_answer", "final_answer": answer})
    return {"final_answer": answer}


@app.post("/api/rooms/{code}/final-answer/finalize")
async def finalize_final_answer(
    code: str,
    payload: FinalAnswerVersionRequest,
    participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    membership = room_membership(participant, room)
    if room["status"] != "active" or not room.get("started_at"):
        raise HTTPException(status_code=400, detail="The discussion is not active.")
    if membership["public_id"] != "A":
        raise HTTPException(status_code=403, detail="Only participant A can finalize the shared answer.")
    answer = shared_final_answer_payload(room)
    if not answer or answer["version"] != payload.version:
        raise HTTPException(status_code=409, detail="The shared draft changed. Please review the latest version.")
    if not answer["can_finalize"]:
        raise HTTPException(status_code=409, detail="All required participants must confirm before finalization.")
    try:
        db.finalize_answer(room["id"], payload.version)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    answer = shared_final_answer_payload(room)
    autosave_group_for_room_id(room["id"])
    await manager.broadcast(room["id"], {"type": "final_answer", "final_answer": answer})
    return {"final_answer": answer}


@app.post("/api/rooms/{code}/initial-opinion")
async def submit_initial_opinion(
    code: str, payload: InitialOpinionRequest, participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    membership = room_membership(participant, room)
    if room["status"] == "closed":
        raise HTTPException(status_code=400, detail="This room is closed.")
    existing = db.fetch_one(
        "SELECT id FROM initial_opinions WHERE room_id = ? AND participant_id = ?",
        (room["id"], membership["id"]),
    )
    if room["status"] == "active" and existing:
        raise HTTPException(status_code=400, detail="The initial opinion is locked once the discussion has started.")
    opinion = db.upsert_initial_opinion(room["id"], membership["id"], payload.content)
    autosave_group_for_room_id(room["id"])
    await manager.broadcast(room["id"], {
        "type": "initial_opinion",
        "participant": membership["public_id"],
        "updated_at": opinion["updated_at"],
    })
    return {"initial_opinion": {
        "content": opinion["content"], "created_at": opinion["created_at"], "updated_at": opinion["updated_at"],
    }}


@app.get("/api/rooms/{code}/initial-opinion")
def get_initial_opinion(
    code: str, participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    membership = room_membership(participant, room)
    opinion = db.fetch_one(
        "SELECT content, created_at, updated_at FROM initial_opinions WHERE room_id = ? AND participant_id = ?",
        (room["id"], membership["id"]),
    )
    return {"initial_opinion": opinion}


@app.post("/api/rooms/{code}/post-opinion")
async def submit_post_opinion(
    code: str, payload: PostOpinionRequest, participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    membership = room_membership(participant, room)
    if room["status"] != "closed":
        raise HTTPException(status_code=400, detail="The post-discussion opinion opens after the discussion is closed.")
    opinion = db.upsert_post_opinion(room["id"], membership["id"], payload.content)
    autosave_group_for_room_id(room["id"])
    await manager.broadcast(room["id"], {
        "type": "post_opinion",
        "participant": membership["public_id"],
        "updated_at": opinion["updated_at"],
    })
    return {"post_opinion": {
        "content": opinion["content"], "created_at": opinion["created_at"], "updated_at": opinion["updated_at"],
    }}


@app.get("/api/rooms/{code}/post-opinion")
def get_post_opinion(
    code: str, participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    room = room_by_code(code)
    membership = room_membership(participant, room)
    opinion = db.fetch_one(
        "SELECT content, created_at, updated_at FROM post_opinions WHERE room_id = ? AND participant_id = ?",
        (room["id"], membership["id"]),
    )
    return {"post_opinion": opinion}


def participant_experiment_group(participant: dict[str, Any]) -> dict[str, Any]:
    group_id = participant.get("experiment_group_id")
    group = db.fetch_one("SELECT * FROM experiment_groups WHERE id = ?", (group_id,)) if group_id else None
    if not group:
        raise HTTPException(status_code=400, detail="This participant is not part of an experiment group.")
    return group


def c_questionnaire_is_available(participant: dict[str, Any], room: dict[str, Any]) -> bool:
    if participant.get("role") != "C" or room.get("condition") != "human_only":
        return False
    group = participant_experiment_group(participant)
    return questionnaire_includes_c(group["questionnaire_version"])


@app.get("/api/participant/next-round")
def next_round(
    after_round: int = Query(ge=1, le=2),
    participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    current = db.fetch_one(
        """SELECT r.*, p.id AS membership_id FROM rooms r
        JOIN participants p ON p.room_id = r.id
        WHERE r.experiment_group_id = ? AND r.round_number = ? AND p.group_participant_id = ?""",
        (participant["experiment_group_id"], after_round, participant["id"]),
    )
    if not current:
        return {"next_room": None, "questionnaire_available": False, "complete": True}
    if current["status"] != "closed" or not db.fetch_one(
        "SELECT id FROM post_opinions WHERE room_id = ? AND participant_id = ?",
        (current["id"], current["membership_id"]),
    ):
        raise HTTPException(status_code=409, detail="Complete the current round and post-opinion first.")
    if after_round == 1:
        following = db.fetch_one(
            """SELECT r.* FROM rooms r JOIN participants p ON p.room_id = r.id
            WHERE r.experiment_group_id = ? AND r.round_number = 2 AND p.group_participant_id = ?""",
            (participant["experiment_group_id"], participant["id"]),
        )
        if following:
            return {
                "next_room": participant_room_state(following),
                "questionnaire_available": False,
                "complete": False,
            }
        questionnaire_available = c_questionnaire_is_available(participant, current)
        return {
            "next_room": None,
            "questionnaire_available": questionnaire_available,
            "complete": not questionnaire_available,
        }
    questionnaire_available = participant["role"] in {"A", "B"} or c_questionnaire_is_available(participant, current)
    return {
        "next_room": None,
        "questionnaire_available": questionnaire_available,
        "complete": not questionnaire_available,
    }


def questionnaire_response_payload(
    row: dict[str, Any] | None,
    role: str | None = None,
) -> dict[str, Any] | None:
    if not row:
        return None
    return {
        "human_answers": json.loads(row["human_answers_json"]),
        "ai_answers": json.loads(row["ai_answers_json"]),
        "facilitator_preference": row["facilitator_preference"],
        "response_scope": "human_only" if role == "C" else "paired",
        "comment": row["comment"],
        "questionnaire_version": row["questionnaire_version"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def ensure_questionnaire_open(participant: dict[str, Any]) -> dict[str, Any]:
    group = participant_experiment_group(participant)
    rooms = db.fetch_all(
        "SELECT * FROM rooms WHERE experiment_group_id = ? ORDER BY round_number",
        (participant["experiment_group_id"],),
    )
    if participant["role"] == "C":
        if not questionnaire_includes_c(group["questionnaire_version"]):
            raise HTTPException(status_code=403, detail="Participant C was not included in this questionnaire version.")
        human_room = next((room for room in rooms if room["condition"] == "human_only"), None)
        membership = db.fetch_one(
            "SELECT id FROM participants WHERE room_id = ? AND group_participant_id = ?",
            (human_room["id"], participant["id"]),
        ) if human_room else None
        if not human_room or not membership:
            raise HTTPException(status_code=400, detail="The human-only round is not available for Participant C.")
        if human_room["status"] != "closed" or not db.fetch_one(
            "SELECT id FROM post_opinions WHERE room_id = ? AND participant_id = ?",
            (human_room["id"], membership["id"]),
        ):
            raise HTTPException(
                status_code=400,
                detail="Participant C can answer after the human-only round and post-opinion are complete.",
            )
        return {
            "group": group,
            "rooms": [human_room],
            "blocks": blocks_for_role("C"),
            "scope": "human_only",
        }
    if participant["role"] not in {"A", "B"}:
        raise HTTPException(status_code=403, detail="This role cannot answer the questionnaire.")
    if len(rooms) != 2 or any(room["status"] != "closed" for room in rooms):
        raise HTTPException(status_code=400, detail="The questionnaire opens after both rounds are closed.")
    own_post_count = db.fetch_one(
        """SELECT COUNT(*) AS count FROM post_opinions o
        JOIN participants p ON p.id = o.participant_id
        WHERE p.group_participant_id = ? AND p.room_id IN (?, ?)""",
        (participant["id"], rooms[0]["id"], rooms[1]["id"]),
    )
    if not own_post_count or int(own_post_count["count"]) != 2:
        raise HTTPException(status_code=400, detail="Submit your post-opinion for both rounds first.")
    return {
        "group": group,
        "rooms": rooms,
        "blocks": blocks_for_role(participant["role"]),
        "scope": "paired",
    }


@app.get("/api/participant/questionnaire")
def get_questionnaire(participant: dict[str, Any] = Depends(participant_from_cookie)) -> dict[str, Any]:
    access = ensure_questionnaire_open(participant)
    row = db.fetch_one(
        """SELECT * FROM group_questionnaire_responses
        WHERE experiment_group_id = ? AND group_participant_id = ?""",
        (participant["experiment_group_id"], participant["id"]),
    )
    return {
        "questionnaire_version": access["group"]["questionnaire_version"],
        "participant_role": participant["role"],
        "response_scope": access["scope"],
        "scale": {"min": LIKERT_MIN, "max": LIKERT_MAX},
        "blocks": {
            "human_only": items_for_block("human_only"),
            "ai": items_for_block("ai") if "ai" in access["blocks"] else [],
        },
        "preference": {
            "ja": "次に同じような課題をやるなら、ファシリテーターは「なし」「人間」「AI」のどれがよいですか？",
            "en": "For a similar task next time, which facilitator would you prefer: none, human, or AI?",
            "options": ["none", "human", "ai"],
            "source": "Adapted from Alsobay et al. (2025), preferred facilitation type for a repeated task.",
        } if access["scope"] == "paired" else None,
        "response": questionnaire_response_payload(row, participant["role"]),
    }


@app.post("/api/participant/questionnaire")
async def submit_questionnaire(
    payload: QuestionnaireRequest, participant: dict[str, Any] = Depends(participant_from_cookie),
) -> dict[str, Any]:
    access = ensure_questionnaire_open(participant)
    required_blocks = set(access["blocks"])
    for block, answers in (("human_only", payload.human_answers), ("ai", payload.ai_answers)):
        required = required_item_ids(block) if block in required_blocks else set()
        submitted = set(answers)
        if submitted != required:
            missing = sorted(required - submitted)
            unexpected = sorted(submitted - required)
            raise HTTPException(
                status_code=400,
                detail=f"{block} answers do not match the items. Missing: {missing}. Unexpected: {unexpected}.",
            )
    all_answers = [*payload.human_answers.values(), *payload.ai_answers.values()]
    if any(value < LIKERT_MIN or value > LIKERT_MAX for value in all_answers):
        raise HTTPException(status_code=400, detail=f"Answers must be between {LIKERT_MIN} and {LIKERT_MAX}.")
    expected_count = sum(len(required_item_ids(block)) for block in required_blocks)
    if len(all_answers) != expected_count:
        raise HTTPException(
            status_code=400,
            detail=f"This questionnaire requires exactly {expected_count} Likert responses.",
        )
    if access["scope"] == "paired" and payload.facilitator_preference is None:
        raise HTTPException(status_code=400, detail="A/B must answer the facilitator preference question.")
    if access["scope"] == "human_only" and payload.facilitator_preference is not None:
        raise HTTPException(status_code=400, detail="Participant C is not asked the cross-condition preference question.")
    row = db.upsert_group_questionnaire_response(
        participant["experiment_group_id"], participant["id"], access["group"]["questionnaire_version"],
        json.dumps(payload.human_answers, ensure_ascii=False),
        json.dumps(payload.ai_answers, ensure_ascii=False),
        payload.facilitator_preference, payload.comment.strip() or None,
    )
    group = db.fetch_one("SELECT code FROM experiment_groups WHERE id = ?", (participant["experiment_group_id"],))
    if group:
        autosave_group(group["code"])
    for room in access["rooms"]:
        await manager.broadcast(room["id"], {
            "type": "questionnaire", "participant": participant["role"], "updated_at": row["updated_at"],
        })
    return {"response": questionnaire_response_payload(row, participant["role"])}


def room_final_answers(room_id: int, database: Database | None = None) -> list[dict[str, Any]]:
    return (database or db).fetch_all(
        """SELECT f.id, f.recorder_participant_id AS participant_id, p.public_id, p.display_name,
        gp.stable_id, f.content,
        CASE WHEN r.status = 'closed' AND f.status <> 'finalized' THEN 'draft_unconfirmed' ELSE f.status END AS status,
        f.version, f.finalized_at, f.created_at, f.updated_at
        FROM final_answers f JOIN participants p ON p.id = f.recorder_participant_id
        LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
        JOIN rooms r ON r.id = f.room_id
        WHERE f.room_id = ?""",
        (room_id,),
    )


def room_final_confirmations(room_id: int, database: Database | None = None) -> list[dict[str, Any]]:
    return (database or db).fetch_all(
        """SELECT c.answer_version, c.confirmed_at, p.public_id, p.display_name, gp.stable_id
        FROM final_answer_confirmations c
        JOIN participants p ON p.id = c.participant_id
        LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
        WHERE c.room_id = ? ORDER BY p.public_id""",
        (room_id,),
    )


def room_initial_opinions(room_id: int, database: Database | None = None) -> list[dict[str, Any]]:
    return (database or db).fetch_all(
        """SELECT o.id, o.participant_id, p.public_id, p.display_name, gp.stable_id,
        o.content, o.created_at, o.updated_at
        FROM initial_opinions o JOIN participants p ON p.id = o.participant_id
        LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
        WHERE o.room_id = ? ORDER BY p.public_id""",
        (room_id,),
    )


def room_post_opinions(room_id: int, database: Database | None = None) -> list[dict[str, Any]]:
    return (database or db).fetch_all(
        """SELECT o.id, o.participant_id, p.public_id, p.display_name, gp.stable_id,
        o.content, o.created_at, o.updated_at
        FROM post_opinions o JOIN participants p ON p.id = o.participant_id
        LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
        WHERE o.room_id = ? ORDER BY p.public_id""",
        (room_id,),
    )


def room_questionnaire_responses(room_id: int, database: Database | None = None) -> list[dict[str, Any]]:
    source = database or db
    rows = source.fetch_all(
        """SELECT q.id, q.group_participant_id AS participant_id, gp.role AS public_id,
        gp.display_name, gp.stable_id, q.questionnaire_version, q.human_answers_json,
        q.ai_answers_json, q.facilitator_preference, q.comment, q.created_at, q.updated_at
        FROM group_questionnaire_responses q
        JOIN group_participants gp ON gp.id = q.group_participant_id
        WHERE q.experiment_group_id = (SELECT experiment_group_id FROM rooms WHERE id = ?)
        ORDER BY gp.role""",
        (room_id,),
    )
    for row in rows:
        row["human_answers"] = json.loads(row["human_answers_json"])
        row["ai_answers"] = json.loads(row["ai_answers_json"])
        row["response_scope"] = "human_only" if row["public_id"] == "C" else "paired"
        row["likert_response_count"] = len(row["human_answers"]) + len(row["ai_answers"])
    return rows


@app.get("/api/admin/rooms/{code}/monitor", dependencies=[Depends(require_admin_session)])
def admin_monitor(code: str) -> dict[str, Any]:
    room = room_by_code(code)
    return {
        "room": {**public_room_state(room), "ai_mode": room.get("ai_mode")},
        "final_answers": room_final_answers(room["id"]),
        "initial_opinions": room_initial_opinions(room["id"]),
        "post_opinions": room_post_opinions(room["id"]),
        "questionnaire_responses": room_questionnaire_responses(room["id"]),
    }


@app.get("/api/admin/rooms/{code}/messages", dependencies=[Depends(require_admin_session)])
def admin_get_messages(
    code: str, after_sequence: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=200),
) -> dict[str, Any]:
    room = room_by_code(code)
    return paged_messages(room["id"], after_sequence, limit, include_citations=True)


@app.post("/api/admin/rooms/{code}/messages", dependencies=[Depends(require_admin_session)])
async def admin_send_message(code: str, payload: AdminMessageRequest) -> dict[str, Any]:
    room = room_by_code(code)
    if room["status"] != "active" or not room.get("started_at"):
        raise HTTPException(status_code=400, detail="The discussion is not active.")
    message = db.add_message(room["id"], "system", "Moderator", payload.content)
    autosave_group_for_room_id(room["id"])
    await manager.broadcast(
        room["id"],
        {"type": "message", "message": participant_message(message)},
        admin_event={"type": "message", "message": admin_message(message)},
    )
    return admin_message(message)


@app.websocket("/ws/rooms/{code}")
async def room_socket(websocket: WebSocket, code: str) -> None:
    try:
        participant = participant_from_token(websocket.cookies.get(PARTICIPANT_COOKIE))
        room = room_by_code(code)
    except HTTPException:
        await reject_websocket(websocket)
        return
    try:
        membership = room_membership(participant, room)
    except HTTPException:
        await reject_websocket(websocket)
        return
    await manager.connect(room["id"], websocket)
    await manager.broadcast(room["id"], {"type": "presence", "participant": membership["public_id"], "online": True})
    try:
        while True:
            payload = await websocket.receive_json()
            if payload.get("type") != "message":
                continue
            current_room = room_by_code(code)
            content = str(payload.get("content", "")).strip()
            if current_room["status"] != "active" or not current_room.get("started_at"):
                await websocket.send_json({"type": "error", "message": "The discussion is not active."})
                continue
            if not db.fetch_one(
                "SELECT 1 FROM initial_opinions WHERE room_id = ? AND participant_id = ?",
                (room["id"], membership["id"]),
            ):
                await websocket.send_json({
                    "type": "error",
                    "message": "Please submit your initial opinion before joining the discussion.",
                })
                continue
            if not content or len(content) > 3000:
                await websocket.send_json({"type": "error", "message": "Messages must contain between 1 and 3000 characters."})
                continue
            reply_to_sequence = payload.get("reply_to_sequence")
            reply_json = None
            if reply_to_sequence is not None:
                if not isinstance(reply_to_sequence, int) or reply_to_sequence < 1:
                    await websocket.send_json({"type": "error", "message": "The reply target is invalid."})
                    continue
                target = db.fetch_one(
                    "SELECT id FROM messages WHERE room_id = ? AND sequence = ?",
                    (room["id"], reply_to_sequence),
                )
                if not target:
                    await websocket.send_json({"type": "error", "message": "The reply target is not in this round."})
                    continue
                reply_json = json.dumps([reply_to_sequence])
            message = db.add_message(
                room["id"], "participant", membership["public_id"], content, membership["id"],
                reply_to_sequences_json=reply_json,
            )
            await manager.broadcast(room["id"], {"type": "message", "message": participant_message(message)})
            if current_room.get("ai_mode") == "muca_ai":
                if room_task_is_committed(room["id"]):
                    pending_muca_rooms.add(int(room["id"]))
                else:
                    cancel_room_task(room["id"])
                    schedule_muca_intervention(room["id"])
            else:
                if not room_task_is_committed(room["id"]):
                    cancel_room_task(room["id"])
                    db.stale_room_previews(room["id"])
            autosave_group_for_room_id(room["id"])
    except WebSocketDisconnect as disconnect:
        logger.info(
            "Participant WebSocket disconnected room=%s participant=%s close_code=%s",
            room["code"], membership["public_id"], disconnect.code,
        )
    except Exception:
        logger.exception(
            "Participant WebSocket failed room=%s participant=%s",
            room["code"], membership["public_id"],
        )
    finally:
        manager.disconnect(room["id"], websocket)
        await manager.broadcast(room["id"], {"type": "presence", "participant": membership["public_id"], "online": False})


@app.websocket("/ws/admin/rooms/{code}")
async def admin_room_socket(websocket: WebSocket, code: str) -> None:
    token = websocket.cookies.get(ADMIN_COOKIE)
    if not token or not db.session_subject(token_hash(token), "admin"):
        await reject_websocket(websocket)
        return
    try:
        room = room_by_code(code)
    except HTTPException:
        await reject_websocket(websocket)
        return
    await manager.connect(room["id"], websocket, audience="admin")
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(room["id"], websocket)


@app.websocket("/ws/admin/ai-log")
async def admin_ai_log_socket(websocket: WebSocket) -> None:
    token = websocket.cookies.get(ADMIN_COOKIE)
    if not token or not db.session_subject(token_hash(token), "admin"):
        await reject_websocket(websocket)
        return
    await ai_log_hub.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        ai_log_hub.disconnect(websocket)


def room_web_searches(room_id: int, database: Any = None) -> list[dict[str, Any]]:
    source = database or db
    rows = source.fetch_all(
        """SELECT searches.* FROM ai_web_searches searches
        JOIN ai_events events ON events.id = searches.ai_event_id
        WHERE events.room_id = ? ORDER BY searches.ai_event_id, searches.attempt""",
        (room_id,),
    )
    for row in rows:
        for raw_key, parsed_key, fallback in (
            ("actions_json", "actions", []),
            ("sources_json", "sources", []),
            ("raw_response_json", "raw_response", None),
        ):
            try:
                row[parsed_key] = json.loads(row[raw_key]) if row.get(raw_key) else fallback
            except (json.JSONDecodeError, TypeError):
                row[parsed_key] = fallback
    return rows


def admin_room_payload(code: str, database: Database | None = None) -> dict[str, Any]:
    source = database or db
    room = room_by_code(code, source)
    return {
        "room": room,
        "participants": source.fetch_all(
            """SELECT p.id, p.public_id, p.display_name, p.consented, p.joined_at,
            gp.stable_id, gp.consent_version, gp.consented_at
            FROM participants p LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
            WHERE p.room_id = ?""",
            (room["id"],),
        ),
        "messages": source.fetch_all(
            """SELECT messages.*, ai_events.trigger_sequence, ai_events.status AS ai_event_status,
            ai_events.dialogue_act FROM messages LEFT JOIN ai_events ON ai_events.id = messages.ai_event_id
            WHERE messages.room_id = ? ORDER BY messages.sequence""",
            (room["id"],),
        ),
        "ai_events": source.fetch_all("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id", (room["id"],)),
        "ai_web_searches": room_web_searches(room["id"], source),
        "final_answers": room_final_answers(room["id"], source),
        "final_answer_confirmations": room_final_confirmations(room["id"], source),
        "initial_opinions": room_initial_opinions(room["id"], source),
        "post_opinions": room_post_opinions(room["id"], source),
        "questionnaire_responses": room_questionnaire_responses(room["id"], source),
    }


def pretty_json_content(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def pretty_json_response(payload: Any) -> Response:
    return Response(content=pretty_json_content(payload), media_type="application/json; charset=utf-8")


@app.get("/api/admin/rooms/{code}/export.json", dependencies=[Depends(require_admin_session)])
def export_json(code: str) -> Response:
    return pretty_json_response(admin_room_payload(code))


@app.get("/api/admin/rooms/{code}/messages.csv", dependencies=[Depends(require_admin_session)])
def export_csv(code: str) -> Response:
    payload = admin_room_payload(code)
    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=[
            "record_type", "sequence", "sender_type", "sender_label", "participant_id", "content",
            "ai_event_id", "ai_mode", "trigger_reason", "trigger_sequence", "ai_event_status", "dialogue_act",
            "intervention_decision", "intervention_type", "intervention_reason", "judge_response_json",
            "target_participants_json", "reply_to_sequences_json", "sentence_index", "model",
            "reasoning_effort", "max_output_tokens", "response_text", "approved_at", "discarded_at",
            "stale_at", "error", "created_at", "web_search_id", "web_search_attempt",
            "web_search_query", "web_search_status", "web_search_actions_json",
            "web_search_sources_json", "web_search_raw_response_json",
            "web_search_started_at", "web_search_completed_at", "latency_ms",
        ],
    )
    writer.writeheader()
    for message in payload["messages"]:
        row = {field: message.get(field) for field in writer.fieldnames}
        row["record_type"] = "message"
        writer.writerow(row)
    for event in payload["ai_events"]:
        row = {field: event.get(field) for field in writer.fieldnames}
        row["record_type"] = "ai_event"
        row["ai_event_id"] = event["id"]
        row["ai_event_status"] = event["status"]
        writer.writerow(row)
    for search in payload["ai_web_searches"]:
        writer.writerow({
            "record_type": "ai_web_search",
            "ai_event_id": search["ai_event_id"],
            "web_search_id": search["id"],
            "web_search_attempt": search["attempt"],
            "web_search_query": search["query"],
            "web_search_status": search["status"],
            "model": search["model"],
            "web_search_actions_json": search.get("actions_json"),
            "web_search_sources_json": search.get("sources_json"),
            "web_search_raw_response_json": search.get("raw_response_json"),
            "latency_ms": search.get("latency_ms"),
            "error": search.get("error"),
            "web_search_started_at": search["started_at"],
            "web_search_completed_at": search.get("completed_at"),
            "created_at": search["started_at"],
        })
    for opinion in payload["initial_opinions"]:
        writer.writerow({
            "record_type": "initial_opinion",
            "participant_id": opinion["participant_id"],
            "sender_label": opinion["public_id"],
            "content": opinion["content"],
            "created_at": opinion["updated_at"],
        })
    for opinion in payload["post_opinions"]:
        writer.writerow({
            "record_type": "post_opinion",
            "participant_id": opinion["participant_id"],
            "sender_label": opinion["public_id"],
            "content": opinion["content"],
            "created_at": opinion["updated_at"],
        })
    for answer in payload["final_answers"]:
        writer.writerow({
            "record_type": "final_answer",
            "participant_id": answer["participant_id"],
            "sender_label": answer["public_id"],
            "content": answer["content"],
            "created_at": answer["updated_at"],
        })
    for response in payload["questionnaire_responses"]:
        writer.writerow({
            "record_type": "questionnaire",
            "participant_id": response["participant_id"],
            "sender_label": response["public_id"],
            "content": json.dumps(
                {"answers": response["answers"], "comment": response["comment"]}, ensure_ascii=False,
            ),
            "created_at": response["updated_at"],
        })
    return Response(
        content=("\ufeff" + output.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{code}-messages.csv"'},
    )


def _seconds_between(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    try:
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    except ValueError:
        return None


def compute_summary(room: dict[str, Any], database: Database | None = None) -> dict[str, Any]:
    source = database or db
    room_id = room["id"]
    messages = source.fetch_all("SELECT * FROM messages WHERE room_id = ? ORDER BY sequence", (room_id,))
    events = source.fetch_all("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id", (room_id,))
    web_searches = room_web_searches(room_id, source)

    message_counts: dict[str, int] = {}
    character_counts: dict[str, int] = {}
    turn_transitions: dict[str, int] = {}
    explicit_reply_counts = {
        "A<->B": 0, "A->B": 0, "B->A": 0,
        "A/B->C": 0, "A->C": 0, "B->C": 0,
    }
    c_target_counts: dict[str, int] = {}
    previous_speaker: str | None = None
    messages_by_sequence = {message["sequence"]: message for message in messages}
    for message in messages:
        label = message["sender_label"]
        message_counts[label] = message_counts.get(label, 0) + 1
        character_counts[label] = character_counts.get(label, 0) + len(message["content"])
        if message["sender_type"] in {"participant", "ai"}:
            if previous_speaker and previous_speaker != label:
                key = f"{previous_speaker}->{label}"
                turn_transitions[key] = turn_transitions.get(key, 0) + 1
            previous_speaker = label
        if message["sender_type"] == "ai" and message["target_participants_json"]:
            for target in json.loads(message["target_participants_json"]):
                c_target_counts[target] = c_target_counts.get(target, 0) + 1
        if message["sender_type"] == "participant" and message["reply_to_sequences_json"]:
            for target_sequence in json.loads(message["reply_to_sequences_json"]):
                target_message = messages_by_sequence.get(target_sequence)
                if not target_message:
                    continue
                sender = message["sender_label"]
                target = target_message["sender_label"]
                if sender in {"A", "B"} and target in {"A", "B"} and sender != target:
                    explicit_reply_counts["A<->B"] += 1
                    explicit_reply_counts[f"{sender}->{target}"] += 1
                if sender in {"A", "B"} and target == "C":
                    explicit_reply_counts["A/B->C"] += 1
                    explicit_reply_counts[f"{sender}->C"] += 1

    judge_events = [event for event in events if event["trigger_reason"] == "muca_intervention_judge"]
    opening_event_ids = {
        int(event["id"]) for event in events if event["trigger_reason"] == "room_opening"
    }
    delivered_event_ids = {
        message["ai_event_id"] for message in messages
        if message["sender_type"] == "ai" and message["ai_event_id"] is not None
        and int(message["ai_event_id"]) not in opening_event_ids
    }
    intervention_types: dict[str, int] = {}
    for event in events:
        if event.get("intervention_decision") == "respond" and event.get("intervention_type"):
            intervention_types[event["intervention_type"]] = intervention_types.get(event["intervention_type"], 0) + 1

    participant_messages = [message for message in messages if message["sender_type"] == "participant"]
    intervention_ranges: dict[int, list[int]] = {}
    for message in messages:
        if (
            message["sender_type"] == "ai"
            and message.get("ai_event_id") is not None
            and int(message["ai_event_id"]) not in opening_event_ids
        ):
            intervention_ranges.setdefault(int(message["ai_event_id"]), []).append(int(message["sequence"]))
    delivered_interventions = sorted(
        ((min(sequences), max(sequences)) for sequences in intervention_ranges.values()),
        key=lambda item: item[0],
    )
    gaps: list[int] = []
    for previous, current in zip(delivered_interventions, delivered_interventions[1:]):
        gaps.append(sum(
            1 for message in participant_messages
            if previous[1] < message["sequence"] < current[0]
        ))

    generation_attempts: list[dict[str, Any]] = []
    for event in events:
        try:
            parsed_attempts = json.loads(event.get("generation_attempts_json") or "[]")
        except (json.JSONDecodeError, TypeError):
            parsed_attempts = []
        if isinstance(parsed_attempts, list):
            generation_attempts.extend(item for item in parsed_attempts if isinstance(item, dict))
    error_events = [
        {
            "id": event["id"],
            "trigger_sequence": event.get("trigger_sequence"),
            "intervention_type": event.get("intervention_type"),
            "status": event["status"],
            "error": event.get("error"),
            "created_at": event["created_at"],
        }
        for event in events if event["status"] == "error" or event.get("error")
    ]

    final_answers = room_final_answers(room_id, source)
    final_answer = final_answers[0] if final_answers else None
    research_brief = parsed_research_brief(room)
    sourced_ai_message_count = sum(
        1 for message in messages
        if message["sender_type"] == "ai"
        and isinstance(message.get("citations_json"), str)
        and message["citations_json"] not in {"", "[]"}
    )
    actual_duration = _seconds_between(room["started_at"], room["ended_at"])
    planned_duration = int(room.get("discussion_duration_seconds") or settings.discussion_duration_seconds)
    searched_event_ids = {int(search["ai_event_id"]) for search in web_searches}
    successful_search_event_ids = {
        int(search["ai_event_id"]) for search in web_searches if search["status"] == "completed"
    }
    web_search_error_events = [
        {
            "id": event["id"],
            "trigger_sequence": event.get("trigger_sequence"),
            "status": event["status"],
            "error": event.get("error"),
            "created_at": event["created_at"],
        }
        for event in events if event["status"] == "web_search_error"
    ]
    return {
        "room": {
            "code": room["code"], "experiment_id": room["experiment_id"], "topic": room["topic"],
            "condition": room["condition"], "ai_mode": room["ai_mode"], "language": room["language"],
            "capacity": room["capacity"], "status": room["status"],
            "prompt_version": room["prompt_version"],
            "topic_id": room.get("topic_id"),
            "topic_version": room.get("topic_version"),
            "muca_warmup_messages": room.get("muca_warmup_messages"),
            "muca_cooldown_messages": room.get("muca_cooldown_messages"),
            "muca_min_gap_messages": room.get("muca_min_gap_messages"),
            "started_at": room["started_at"], "ended_at": room["ended_at"],
            "discussion_duration_seconds": planned_duration,
            "duration_seconds": actual_duration,
            "overtime_seconds": max(0.0, actual_duration - planned_duration) if actual_duration is not None else None,
        },
        "participants": source.fetch_all(
            """SELECT p.public_id, p.display_name, gp.stable_id, p.joined_at
            FROM participants p LEFT JOIN group_participants gp ON gp.id = p.group_participant_id
            WHERE p.room_id = ? ORDER BY p.public_id""",
            (room_id,),
        ),
        "message_counts": message_counts,
        "character_counts": character_counts,
        "turn_transitions": turn_transitions,
        "explicit_reply_counts": explicit_reply_counts,
        "c_target_counts": c_target_counts,
        "interventions": {
            "judge_calls": len(judge_events),
            "stay_silent": sum(1 for event in judge_events if event["status"] == "judge_stay_silent"),
            "respond_decisions": sum(1 for event in events if event.get("intervention_decision") == "respond"),
            "delivered_responses": len(delivered_event_ids),
            "by_type": intervention_types,
            "participant_messages_between_interventions": gaps,
            "error_count": len(error_events),
            "error_events": error_events,
            "retry_count": sum(1 for item in generation_attempts if item.get("attempt") == 2),
            "retry_success_count": sum(
                1 for item in generation_attempts
                if item.get("attempt") == 2 and item.get("outcome") == "success"
            ),
            "sourced_ai_message_count": sourced_ai_message_count,
        },
        "live_web_search": {
            "event_count": len(searched_event_ids),
            "attempt_count": len(web_searches),
            "successful_event_count": len(successful_search_event_ids),
            "error_event_count": len(web_search_error_events),
            "retry_count": sum(1 for search in web_searches if int(search["attempt"]) == 2),
            "retry_success_count": sum(
                1 for search in web_searches
                if int(search["attempt"]) == 2 and search["status"] == "completed"
            ),
            "total_latency_ms": sum(int(search.get("latency_ms") or 0) for search in web_searches),
            "source_backed_c_message_count": sourced_ai_message_count,
            "error_events": web_search_error_events,
            "attempts": [
                {
                    "id": search["id"],
                    "ai_event_id": search["ai_event_id"],
                    "attempt": search["attempt"],
                    "query": search["query"],
                    "model": search["model"],
                    "status": search["status"],
                    "sources": search["sources"],
                    "latency_ms": search.get("latency_ms"),
                    "error": search.get("error"),
                    "started_at": search["started_at"],
                    "completed_at": search.get("completed_at"),
                }
                for search in web_searches
            ],
        },
        "research_brief": research_brief,
        "timing": {
            "first_message_at": messages[0]["created_at"] if messages else None,
            "last_message_at": messages[-1]["created_at"] if messages else None,
            "seconds_to_final_answer": _seconds_between(
                room["started_at"],
                (final_answer.get("finalized_at") or final_answer["updated_at"]) if final_answer else None,
            ),
        },
        "initial_opinions": room_initial_opinions(room_id, source),
        "post_opinions": room_post_opinions(room_id, source),
        "final_answer": final_answer,
        "final_answer_confirmations": room_final_confirmations(room_id, source),
        "questionnaire_responses": room_questionnaire_responses(room_id, source),
    }


@app.get("/api/admin/rooms/{code}/summary.json", dependencies=[Depends(require_admin_session)])
def export_summary(code: str) -> Response:
    return pretty_json_response(compute_summary(room_by_code(code)))


def group_questionnaire_rows(group_id: int, database: Database | None = None) -> list[dict[str, Any]]:
    source = database or db
    rows = source.fetch_all(
        """SELECT q.*, gp.role, gp.display_name, gp.stable_id
        FROM group_questionnaire_responses q
        JOIN group_participants gp ON gp.id = q.group_participant_id
        WHERE q.experiment_group_id = ? ORDER BY gp.role""",
        (group_id,),
    )
    for row in rows:
        row["human_answers"] = json.loads(row["human_answers_json"])
        row["ai_answers"] = json.loads(row["ai_answers_json"])
        row["response_scope"] = "human_only" if row["role"] == "C" else "paired"
        row["likert_response_count"] = len(row["human_answers"]) + len(row["ai_answers"])
    return rows


def group_research_briefs(rooms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    briefs: dict[tuple[str | None, str | None], dict[str, Any]] = {}
    for room in rooms:
        brief = parsed_research_brief(room)
        if not brief:
            continue
        key = (brief.get("topic_id"), brief.get("topic_version"))
        briefs[key] = brief
    return [briefs[key] for key in sorted(briefs, key=lambda item: (item[0] or "", item[1] or ""))]


def admin_group_export_payload(code: str, database: Any = None) -> dict[str, Any]:
    source = database or db
    group = group_by_code(code, source)
    rooms = source.fetch_all(
        "SELECT * FROM rooms WHERE experiment_group_id = ? ORDER BY round_number",
        (group["id"],),
    )
    participants = source.fetch_all(
        """SELECT stable_id, role, display_name, consent_version, consented_at, joined_at
        FROM group_participants WHERE experiment_group_id = ? ORDER BY role""",
        (group["id"],),
    )
    return {
        "group": group,
        "participants": participants,
        "research_briefs": group_research_briefs(rooms),
        "rounds": [admin_room_payload(room["code"], source) for room in rooms],
        "questionnaire_responses": group_questionnaire_rows(group["id"], source),
    }


def group_summary_payload(code: str, database: Any = None) -> dict[str, Any]:
    source = database or db
    group = group_by_code(code, source)
    rooms = source.fetch_all(
        "SELECT * FROM rooms WHERE experiment_group_id = ? ORDER BY round_number",
        (group["id"],),
    )
    return {
        "group": group,
        "participants": source.fetch_all(
            """SELECT stable_id, role, display_name, consent_version, consented_at, joined_at
            FROM group_participants WHERE experiment_group_id = ? ORDER BY role""",
            (group["id"],),
        ),
        "research_briefs": group_research_briefs(rooms),
        "rounds": [compute_summary(room, source) for room in rooms],
        "questionnaire_responses": group_questionnaire_rows(group["id"], source),
    }


@app.get("/api/admin/groups/{code}/export.json", dependencies=[Depends(require_admin_session)])
def export_group_json(code: str) -> Response:
    return pretty_json_response(admin_group_export_payload(code))


@app.get("/api/admin/groups/{code}/summary.json", dependencies=[Depends(require_admin_session)])
def export_group_summary(code: str) -> Response:
    return pretty_json_response(group_summary_payload(code))


def group_csv_content(payload: dict[str, Any]) -> bytes:
    output = io.StringIO()
    fieldnames = [
        "record_type", "group_code", "data_classification", "counterbalance_cell", "round_number", "room_code",
        "topic_id", "condition", "stable_id", "role", "sequence", "sender_type",
        "sender_label", "content", "reply_to_sequences_json", "ai_event_id", "ai_mode",
        "trigger_reason", "trigger_sequence", "ai_event_status", "dialogue_act",
        "intervention_decision", "intervention_type", "intervention_reason",
        "target_participants_json", "model", "reasoning_effort", "max_output_tokens",
        "response_text", "request_messages_json", "response_json", "judge_response_json",
        "generation_attempts_json", "latency_ms", "error", "answer_version", "confirmed_at",
        "topic_version", "research_brief_retrieved_at", "citations_json",
        "questionnaire_version", "questionnaire_scope", "likert_response_count",
        "facilitator_preference",
        "web_search_id", "web_search_attempt", "web_search_query", "web_search_status",
        "web_search_actions_json", "web_search_sources_json", "web_search_raw_response_json",
        "web_search_started_at", "web_search_completed_at", "created_at", "payload_json",
    ]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    group = payload["group"]
    stable_by_membership: dict[int, str] = {}
    for round_payload in payload["rounds"]:
        room = round_payload["room"]
        for person in round_payload["participants"]:
            if person.get("stable_id"):
                stable_by_membership[person["id"]] = person["stable_id"]
        base = {
            "group_code": group["code"], "data_classification": group["data_classification"],
            "counterbalance_cell": group["counterbalance_cell"],
            "round_number": room.get("round_number"), "room_code": room["code"],
            "topic_id": room.get("topic_id"), "condition": room["condition"], "ai_mode": room["ai_mode"],
            "topic_version": room.get("topic_version"),
            "research_brief_retrieved_at": (parsed_research_brief(room) or {}).get("retrieved_at"),
        }
        for message in round_payload["messages"]:
            writer.writerow({
                **base, "record_type": "message", "stable_id": stable_by_membership.get(message.get("participant_id")),
                "role": message["sender_label"] if message["sender_label"] in {"A", "B", "C"} else None,
                "sequence": message["sequence"], "sender_type": message["sender_type"],
                "sender_label": message["sender_label"], "content": message["content"],
                "reply_to_sequences_json": message.get("reply_to_sequences_json"),
                "citations_json": message.get("citations_json"),
                "ai_event_id": message.get("ai_event_id"), "created_at": message["created_at"],
                "payload_json": json.dumps(message, ensure_ascii=False),
            })
        for event in round_payload["ai_events"]:
            writer.writerow({
                **base, "record_type": "ai_event", "ai_event_id": event["id"],
                "trigger_reason": event["trigger_reason"], "trigger_sequence": event.get("trigger_sequence"),
                "ai_event_status": event["status"], "dialogue_act": event.get("dialogue_act"),
                "intervention_decision": event.get("intervention_decision"),
                "intervention_type": event.get("intervention_type"),
                "intervention_reason": event.get("intervention_reason"),
                "target_participants_json": event.get("target_participants_json"),
                "reply_to_sequences_json": event.get("reply_to_sequences_json"),
                "model": event.get("model"), "reasoning_effort": event.get("reasoning_effort"),
                "max_output_tokens": event.get("max_output_tokens"), "response_text": event.get("response_text"),
                "request_messages_json": event.get("request_messages_json"), "response_json": event.get("response_json"),
                "judge_response_json": event.get("judge_response_json"), "latency_ms": event.get("latency_ms"),
                "generation_attempts_json": event.get("generation_attempts_json"),
                "citations_json": event.get("citations_json"),
                "error": event.get("error"), "created_at": event["created_at"],
                "payload_json": json.dumps(event, ensure_ascii=False),
            })
        for search in round_payload["ai_web_searches"]:
            writer.writerow({
                **base,
                "record_type": "ai_web_search",
                "ai_event_id": search["ai_event_id"],
                "web_search_id": search["id"],
                "web_search_attempt": search["attempt"],
                "web_search_query": search["query"],
                "web_search_status": search["status"],
                "model": search["model"],
                "web_search_actions_json": search.get("actions_json"),
                "web_search_sources_json": search.get("sources_json"),
                "web_search_raw_response_json": search.get("raw_response_json"),
                "latency_ms": search.get("latency_ms"),
                "error": search.get("error"),
                "web_search_started_at": search["started_at"],
                "web_search_completed_at": search.get("completed_at"),
                "created_at": search["started_at"],
                "payload_json": json.dumps(search, ensure_ascii=False),
            })
        for kind, records in (
            ("initial_opinion", round_payload["initial_opinions"]),
            ("post_opinion", round_payload["post_opinions"]),
            ("final_answer", round_payload["final_answers"]),
        ):
            for record in records:
                writer.writerow({
                    **base, "record_type": kind, "stable_id": record.get("stable_id"),
                    "role": record.get("public_id"), "content": record.get("content"),
                    "created_at": record.get("updated_at"),
                    "payload_json": json.dumps(record, ensure_ascii=False),
                })
        for confirmation in round_payload["final_answer_confirmations"]:
            writer.writerow({
                **base,
                "record_type": "final_answer_confirmation",
                "stable_id": confirmation.get("stable_id"),
                "role": confirmation.get("public_id"),
                "answer_version": confirmation.get("answer_version"),
                "confirmed_at": confirmation.get("confirmed_at"),
                "created_at": confirmation.get("confirmed_at"),
                "payload_json": json.dumps(confirmation, ensure_ascii=False),
            })
    for brief in payload.get("research_briefs", []):
        writer.writerow({
            "record_type": "research_brief", "group_code": group["code"],
            "data_classification": group["data_classification"],
            "counterbalance_cell": group["counterbalance_cell"],
            "topic_id": brief.get("topic_id"), "topic_version": brief.get("topic_version"),
            "model": brief.get("model"), "research_brief_retrieved_at": brief.get("retrieved_at"),
            "payload_json": json.dumps(brief, ensure_ascii=False),
        })
    for response in payload["questionnaire_responses"]:
        writer.writerow({
            "record_type": "questionnaire", "group_code": group["code"],
            "data_classification": group["data_classification"],
            "counterbalance_cell": group["counterbalance_cell"], "stable_id": response["stable_id"],
            "role": response["role"], "questionnaire_version": response["questionnaire_version"],
            "questionnaire_scope": response["response_scope"],
            "likert_response_count": response["likert_response_count"],
            "facilitator_preference": response["facilitator_preference"],
            "created_at": response["updated_at"],
            "payload_json": json.dumps(response, ensure_ascii=False),
        })
    return ("\ufeff" + output.getvalue()).encode("utf-8")


@app.get("/api/admin/groups/{code}/export.csv", dependencies=[Depends(require_admin_session)])
def export_group_csv(code: str) -> Response:
    payload = admin_group_export_payload(code)
    return Response(
        content=group_csv_content(payload), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{payload["group"]["code"]}-experiment.csv"'},
    )


_export_locks_guard = threading.Lock()
_export_locks: dict[str, threading.Lock] = {}
_export_errors: dict[str, str] = {}


def group_export_directory(code: str) -> Path:
    normalized = code.upper()
    if not normalized or any(character not in (string.ascii_uppercase + string.digits + "-") for character in normalized):
        raise ValueError("Invalid experiment group code for export.")
    root = Path(settings.export_data_path).resolve()
    target = (root / normalized).resolve()
    if target.parent != root:
        raise ValueError("Experiment group export path escaped the configured data directory.")
    return target


def group_export_files(code: str) -> list[Path]:
    directory = group_export_directory(code)
    normalized = code.upper()
    return [
        directory / f"{normalized}.json",
        directory / f"{normalized}.summary.json",
        directory / f"{normalized}.csv",
    ]


def group_export_status(code: str) -> dict[str, Any]:
    normalized = code.upper()
    directory = group_export_directory(normalized)
    files = group_export_files(normalized)
    with _export_locks_guard:
        last_error = _export_errors.get(normalized)
    existing = [path for path in files if path.exists()]
    state = "error" if last_error else "saved" if len(existing) == len(files) else "pending"
    last_saved_at = None
    if state == "saved":
        last_saved_at = datetime.fromtimestamp(
            max(path.stat().st_mtime for path in existing), timezone.utc,
        ).isoformat()
    return {
        "state": state,
        "directory": str(directory),
        "last_saved_at": last_saved_at,
        "files": [
            {"name": path.name, "size_bytes": path.stat().st_size}
            for path in existing
        ],
        "last_error": last_error,
    }


def _export_lock(code: str) -> threading.Lock:
    with _export_locks_guard:
        return _export_locks.setdefault(code.upper(), threading.Lock())


def atomic_write(path: Path, content: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def autosave_group(code: str) -> None:
    normalized = code.upper()
    try:
        with _export_lock(normalized):
            with db.snapshot() as source:
                export_payload = admin_group_export_payload(normalized, source)
                summary_payload = group_summary_payload(normalized, source)
            directory = group_export_directory(normalized)
            directory.mkdir(parents=True, exist_ok=True)
            full_path, summary_path, csv_path = group_export_files(normalized)
            atomic_write(full_path, pretty_json_content(export_payload))
            atomic_write(summary_path, pretty_json_content(summary_payload))
            atomic_write(csv_path, group_csv_content(export_payload))
            with _export_locks_guard:
                _export_errors.pop(normalized, None)
            logger.info("Experiment group autosaved group=%s directory=%s", normalized, directory)
    except Exception as error:
        with _export_locks_guard:
            _export_errors[normalized] = str(error)
        logger.exception("Experiment group autosave failed group=%s", normalized)


def autosave_group_for_room_id(room_id: int) -> None:
    row = db.fetch_one(
        """SELECT eg.code FROM rooms r JOIN experiment_groups eg ON eg.id = r.experiment_group_id
        WHERE r.id = ?""",
        (room_id,),
    )
    if row:
        autosave_group(row["code"])


def autosave_all_groups() -> None:
    for row in db.fetch_all("SELECT code FROM experiment_groups ORDER BY id"):
        autosave_group(row["code"])


async def stop_simulation() -> None:
    process = simulation_state.get("process")
    if process and process.returncode is None:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            process.kill()
    simulation_state["process"] = None
    simulation_state["running"] = False


@app.websocket("/ws/admin/simulate")
async def simulate_ws(websocket: WebSocket) -> None:
    token = websocket.cookies.get(ADMIN_COOKIE)
    if not token or not db.session_subject(token_hash(token), "admin"):
        await reject_websocket(websocket)
        return
    await websocket.accept()
    try:
        raw = await websocket.receive_json()
    except (WebSocketDisconnect, json.JSONDecodeError):
        await websocket.close()
        return
    try:
        config = SimulationRequest(**raw)
    except ValidationError as error:
        await websocket.send_json({"event": "error", "message": f"Invalid settings: {error}"})
        await websocket.close()
        return
    if simulation_state["running"]:
        await websocket.send_json({"event": "error", "message": "A simulation is already running. Try again shortly."})
        await websocket.close()
        return

    simulation_state["running"] = True
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(SIMULATION_SCRIPT),
            "--json-output",
            "--condition", config.condition,
            "--language", config.language,
            "--topic", config.topic,
            "--turns", str(config.turns),
            "--warmup", str(config.warmup_messages),
            "--cooldown", str(config.cooldown_messages),
            "--min-gap", str(config.min_gap_messages),
            "--db", settings.simulation_database_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(Path(__file__).resolve().parents[2]),
        )
        simulation_state["process"] = process
        await websocket.send_json({"event": "started", "message": "Simulation started."})
        assert process.stdout is not None
        async for line in process.stdout:
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                await websocket.send_json(json.loads(text))
            except json.JSONDecodeError:
                await websocket.send_json({"event": "info", "message": text})
        await process.wait()
        await websocket.send_json({"event": "finished", "returncode": process.returncode})
    except WebSocketDisconnect:
        pass
    except Exception as error:  # pragma: no cover - defensive streaming guard
        try:
            await websocket.send_json({"event": "error", "message": str(error)})
        except Exception:
            pass
    finally:
        await stop_simulation()
        try:
            await websocket.close()
        except Exception:
            pass


@app.get("/api/admin/simulations", dependencies=[Depends(require_admin_session)])
def list_simulations() -> dict[str, Any]:
    rooms = sim_db.fetch_all(
        """SELECT r.code, r.topic, r.condition, r.ai_mode, r.language, r.status, r.created_at, r.ended_at,
        r.muca_warmup_messages, r.muca_cooldown_messages, r.muca_min_gap_messages,
        (SELECT COUNT(*) FROM messages WHERE messages.room_id = r.id) AS message_count,
        (SELECT COUNT(*) FROM ai_events WHERE ai_events.room_id = r.id AND ai_events.trigger_reason = 'muca_intervention_judge') AS judge_count
        FROM rooms r ORDER BY r.id DESC LIMIT 50"""
    )
    return {"running": simulation_state["running"], "simulations": rooms}


@app.get("/api/admin/simulations/{code}/summary.json", dependencies=[Depends(require_admin_session)])
def simulation_summary(code: str) -> JSONResponse:
    return JSONResponse(compute_summary(room_by_code(code, sim_db), sim_db))


@app.get("/api/admin/simulations/{code}/export.json", dependencies=[Depends(require_admin_session)])
def simulation_export(code: str) -> JSONResponse:
    return JSONResponse(admin_room_payload(code, sim_db))


FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def frontend_app(full_path: str) -> FileResponse:
        if full_path == "api" or full_path.startswith(("api/", "ws/")):
            raise HTTPException(status_code=404, detail="Endpoint not found.")
        requested = FRONTEND_DIST / full_path
        if full_path and requested.is_file() and FRONTEND_DIST in requested.resolve().parents:
            headers = {"Cache-Control": "no-store"} if requested.name == "index.html" else None
            return FileResponse(requested, headers=headers)
        return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-store"})
