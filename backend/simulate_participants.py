"""Simulate LLM participants chatting, optionally with the C facilitator.

Inspired by MUCA's user simulator (MUS): lets you tune prompts, topics, and
intervention budgets without recruiting humans. Runs the REAL pipeline
in-process (WebSocket handler, MUCA judge, final respondent), so what you see
is what participants would get. Uses real OpenAI calls.

Storage is a SEPARATE database (data/simulation.db by default) so simulation
data never mixes with the real experiment database.

CLI usage (from experiment-platform/):
    ..\\backend\\runtime\\python.exe backend\\simulate_participants.py --turns 10 --language ja

The admin web UI launches this same script as a subprocess with --json-output
so it can stream the transcript to the browser in real time.
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

# Windows consoles default to cp1252, which cannot print Japanese output.
for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if _reconfigure:
        _reconfigure(encoding="utf-8")

parser = argparse.ArgumentParser(description="Simulate participants for facilitator tuning.")
parser.add_argument("--topic", default=None, help="Topic text; defaults to a preset for the chosen language.")
parser.add_argument("--language", choices=("en", "ja"), default="en")
parser.add_argument("--condition", choices=("facilitator", "human_only"), default="facilitator")
parser.add_argument("--turns", type=int, default=10, help="Number of simulated participant messages.")
parser.add_argument("--warmup", type=int, default=None, help="A/B messages before C first speaks.")
parser.add_argument("--cooldown", type=int, default=None, help="Messages before the same C move can repeat.")
parser.add_argument("--min-gap", type=int, default=None, help="Min participant messages between C responses.")
parser.add_argument("--db", default="data/simulation.db", help="SQLite path for the simulation.")
parser.add_argument("--json-output", action="store_true", help="Emit one JSON event per line instead of text.")
args = parser.parse_args()

# Settings read these env vars at import time, so set them before importing app.
os.environ["DATABASE_PATH"] = args.db
if args.warmup is not None:
    os.environ["MUCA_WARMUP_MESSAGES"] = str(args.warmup)
if args.cooldown is not None:
    os.environ["MUCA_COOLDOWN_MESSAGES"] = str(args.cooldown)
if args.min_gap is not None:
    os.environ["MUCA_MIN_GAP_MESSAGES"] = str(args.min_gap)

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import settings  # noqa: E402
from app.main import PARTICIPANT_COOKIE, ai_provider, app, db, room_tasks  # noqa: E402

IS_FACILITATOR = args.condition == "facilitator"
HUMAN_LABELS = ("A", "B") if IS_FACILITATOR else ("A", "B", "C")


def emit(event: str, **fields) -> None:
    if args.json_output:
        print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)
    elif event == "message":
        print(f"  [{fields['sequence']:>2}] {fields['sender']}: {fields['content']}", flush=True)
    elif event == "initial_opinion":
        print(f"Initial opinion {fields['label']}: {fields['content']}", flush=True)
    elif event == "summary":
        print("\n--- summary ---")
        print(json.dumps(fields["data"], ensure_ascii=False, indent=2), flush=True)
    elif event in {"info", "error", "room", "done"}:
        print(fields.get("message", json.dumps(fields, ensure_ascii=False)), flush=True)


DEFAULT_TOPICS = {
    "en": (
        "During today's chat, a group of attendees are going to set up a new indoor course in a community "
        "learning center for 20 college students. There are several sub-topics going to be discussed: "
        "(1) Determine the indoor course between arts, bakery, and yoga. (2) Set up a course format: a short, "
        "intensive course vs. a longer, more spread-out course. (3) Estimate the total costs for lecturers, "
        "given hourly pay range from $16 to $24 per lecturer. Participant roles: they are offering a new "
        "course in a community learning center."
    ),
    "ja": (
        "あなたたちは大学の学園祭の実行委員です。学園祭で出す模擬店を15分で決めてください。"
        "決めること（2つ）: (1) 出す物を「焼きそば」「タピオカドリンク」「射的ゲーム」から1つ選ぶ。"
        "(2) 売る値段と、1日に売る目標の数を決める。（材料費は1個 120円〜250円）"
        "最後に、グループの結論を1つにまとめて提出してください。"
    ),
}

PERSONAS = {
    "A": (
        "a practical, budget-focused student. You push for the cheapest, simplest option and get skeptical "
        "about spending money. You often disagree with flashy or expensive ideas and ask about cost."
    ),
    "B": (
        "a social, fun-loving student. You push for the most exciting, memorable option even if it costs a "
        "bit more. You push back when a plan feels boring, cheap, or dull."
    ),
    "C": (
        "a cautious, detail-oriented student. You worry about logistics and fairness and often raise a "
        "'what could go wrong' concern that the others missed."
    ),
}

LANGUAGE_RULE = {
    "en": "Write in casual, natural English, like a real student texting.",
    "ja": "実際の学生がチャットするような、自然でカジュアルな日本語で書いてください。",
}

topic = args.topic or DEFAULT_TOPICS[args.language]
members = "A, B and facilitator C" if IS_FACILITATOR else "A, B and C"

END_TOKEN = "<END>"


def simulator_instructions(label: str) -> str:
    return (
        f"You are role-playing {label}, one member of a casual student group chat ({members}). "
        f"You are {PERSONAS[label]} "
        f"The group must complete this task together: {topic}\n"
        "Write ONLY your next chat message, and follow these rules strictly:\n"
        "- Sound like a real student texting: short (usually ONE sentence, sometimes just a fragment), "
        "casual and direct. No formal or hedgy phrasing.\n"
        "- Do NOT restate the group's whole conclusion. React to the LATEST message, or add exactly ONE new "
        "point, concern, or question.\n"
        "- Hold your own preference. Disagree, push back, or raise a concern whenever you honestly would; do "
        "not just agree to be nice. Real students argue a bit before settling.\n"
        "- Handle the sub-topics one at a time. As soon as one is basically decided, steer the group to a "
        "sub-topic that is still open instead of repeating what was agreed.\n"
        "- You are a participant, never a facilitator; do not summarize the discussion.\n"
        f"- Only when EVERY sub-topic is fully settled and you genuinely have nothing new, write one short "
        f"closing line and end it with the token {END_TOKEN}.\n"
        + LANGUAGE_RULE[args.language]
    )


def transcript_input(history: list[tuple[str, str]]) -> list[dict[str, str]]:
    if not history:
        return [{"role": "user", "content": "#0 (The chat has just started. Give your opening opinion.)"}]
    return [
        {"role": "user", "content": f"#{index + 1} {label}: {content}"}
        for index, (label, content) in enumerate(history)
    ]


def generate_utterance(label: str, history: list[tuple[str, str]]) -> tuple[str, bool]:
    result = asyncio.run(
        ai_provider.complete(simulator_instructions(label), transcript_input(history), max_output_tokens=2048)
    )
    text = " ".join(result.sentences).strip()
    done = END_TOKEN in text
    text = text.replace(END_TOKEN, "").strip()
    if not text:  # persona emitted only the end token
        text = "OK, sounds good to me." if args.language == "en" else "うん、それでいいと思う。"
    return text, done


def wait_for_c(room_id: int, timeout: float = 90.0) -> None:
    deadline = time.time() + timeout
    time.sleep(settings.muca_debounce_seconds + 0.2)
    while time.time() < deadline:
        if room_id not in room_tasks:
            return
        time.sleep(0.3)
    emit("info", message="! Timed out waiting for the C pipeline; continuing.")


def flush_new_messages(room_id: int, after_sequence: int, history: list[tuple[str, str]]) -> int:
    rows = db.fetch_all(
        "SELECT * FROM messages WHERE room_id = ? AND sequence > ? ORDER BY sequence",
        (room_id, after_sequence),
    )
    for row in rows:
        emit("message", sequence=row["sequence"], sender=row["sender_label"], content=row["content"])
        history.append((row["sender_label"], row["content"]))
        after_sequence = row["sequence"]
    return after_sequence


def main() -> None:
    with TestClient(app) as client:
        login = client.post(
            "/api/admin/login",
            json={"username": settings.admin_username, "password": settings.admin_password},
        )
        login.raise_for_status()
        room = client.post("/api/admin/rooms", json={
            "experiment_name": "Simulation",
            "topic": topic,
            "condition": args.condition,
            "ai_mode": "muca_ai" if IS_FACILITATOR else "none",
            "language": args.language,
        }).json()
        code, room_id = room["code"], room["id"]
        emit(
            "room", code=code, condition=args.condition, ai_mode=room["ai_mode"], language=args.language,
            warmup=room.get("muca_warmup_messages"), cooldown=room.get("muca_cooldown_messages"),
            min_gap=room.get("muca_min_gap_messages"),
            message=f"Simulation room {code} ({args.condition}, {args.language}, db: {args.db})",
        )

        tokens: dict[str, str] = {}
        display_names = {"A": "Sim-Aki", "B": "Sim-Ben", "C": "Sim-Cho"}
        for label in HUMAN_LABELS:
            joined = client.post("/api/join", json={"room_code": code, "display_name": display_names[label]})
            joined.raise_for_status()
            assigned = joined.json()["participant"]["public_id"]
            tokens[assigned] = client.cookies[PARTICIPANT_COOKIE]
            client.cookies.delete(PARTICIPANT_COOKIE)

        history: list[tuple[str, str]] = []
        for label in HUMAN_LABELS:
            opinion, _ = generate_utterance(label, [])
            client.post(
                f"/api/rooms/{code}/initial-opinion",
                json={"content": opinion},
                headers={"cookie": f"{PARTICIPANT_COOKIE}={tokens[label]}"},
            ).raise_for_status()
            emit("initial_opinion", label=label, content=opinion)

        client.post(f"/api/admin/rooms/{code}/status", json={"status": "active"}).raise_for_status()
        emit("info", message="--- discussion ---")

        last_sequence = 0
        consecutive_done = 0
        for turn in range(args.turns):
            label = HUMAN_LABELS[turn % len(HUMAN_LABELS)]
            utterance, done = generate_utterance(label, history)
            with client.websocket_connect(
                f"/ws/rooms/{code}",
                headers={"cookie": f"{PARTICIPANT_COOKIE}={tokens[label]}"},
            ) as socket:
                socket.send_json({"type": "message", "content": utterance})
                event = socket.receive_json()
                while event.get("type") not in {"message", "error"}:
                    event = socket.receive_json()
                if event.get("type") == "error":
                    emit("info", message=f"! {label} message rejected: {event.get('message')}")
                    continue
            if IS_FACILITATOR:
                wait_for_c(room_id)
            last_sequence = flush_new_messages(room_id, last_sequence, history)
            # End early once the group has genuinely settled, like a real discussion.
            consecutive_done = consecutive_done + 1 if done else 0
            if consecutive_done >= 2:
                emit("info", message="--- group reached consensus, ending early ---")
                break

        client.post(f"/api/admin/rooms/{code}/status", json={"status": "closed"}).raise_for_status()
        summary = client.get(f"/api/admin/rooms/{code}/summary.json").json()
        emit("summary", data={
            "room": summary["room"]["code"],
            "message_counts": summary["message_counts"],
            "interventions": summary["interventions"],
            "turn_transitions": summary["turn_transitions"],
        })
        emit("done", code=code, message=f"Done. Data saved to {args.db} (room {code}).")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # surface failures to the streaming client
        emit("error", message=f"Simulation failed: {error}")
        raise
