"""Run many simulations back-to-back and print an aggregate tuning report.

Each run is an isolated subprocess of simulate_participants.py writing to one
shared batch database (default data/batch.db), separate from real experiments.
Use this to check how the facilitator behaves across repeated runs with a given
setting before committing to it in real experiments. Uses real OpenAI calls.

Example (from experiment-platform/):
    ..\\backend\\runtime\\python.exe backend\\run_simulation_batch.py --n 10 --language ja --warmup 2 --cooldown 3
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    _r = getattr(_s, "reconfigure", None)
    if _r:
        _r(encoding="utf-8")

parser = argparse.ArgumentParser(description="Run a batch of simulations and report aggregate stats.")
parser.add_argument("--n", type=int, default=10)
parser.add_argument("--language", choices=("en", "ja"), default="ja")
parser.add_argument("--condition", choices=("facilitator", "human_only"), default="facilitator")
parser.add_argument("--turns", type=int, default=14)
parser.add_argument("--warmup", type=int, default=2)
parser.add_argument("--cooldown", type=int, default=3)
parser.add_argument("--min-gap", type=int, default=0)
parser.add_argument("--topic", default=None)
parser.add_argument("--db", default="data/batch.db")
args = parser.parse_args()

SCRIPT = Path(__file__).resolve().parent / "simulate_participants.py"
codes: list[str] = []

for i in range(args.n):
    cmd = [
        sys.executable, str(SCRIPT), "--json-output",
        "--language", args.language, "--condition", args.condition,
        "--turns", str(args.turns), "--warmup", str(args.warmup),
        "--cooldown", str(args.cooldown), "--min-gap", str(args.min_gap), "--db", args.db,
    ]
    if args.topic:
        cmd += ["--topic", args.topic]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    code = None
    error = None
    for line in proc.stdout.splitlines():
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if data.get("event") in ("room", "done") and data.get("code"):
            code = data["code"]
        if data.get("event") == "error":
            error = data.get("message")
    if error or code is None:
        print(f"[{i + 1}/{args.n}] FAILED: {error or proc.stderr[-200:]}", flush=True)
        continue
    codes.append(code)
    print(f"[{i + 1}/{args.n}] room {code} done", flush=True)

# Aggregate report from the batch database.
import sqlite3  # noqa: E402

connection = sqlite3.connect(args.db)
connection.row_factory = sqlite3.Row


def room_stats(code: str) -> dict:
    room = connection.execute("SELECT id FROM rooms WHERE code = ?", (code,)).fetchone()
    rid = room["id"]
    messages = connection.execute("SELECT sender_label, sender_type, content FROM messages WHERE room_id = ?", (rid,)).fetchall()
    lengths = {"A": [], "B": [], "C": []}
    for m in messages:
        if m["sender_label"] in lengths:
            lengths[m["sender_label"]].append(len(m["content"]))
    judge = connection.execute("SELECT COUNT(*) FROM ai_events WHERE room_id = ? AND trigger_reason = 'muca_intervention_judge'", (rid,)).fetchone()[0]
    silent = connection.execute("SELECT COUNT(*) FROM ai_events WHERE room_id = ? AND status = 'judge_stay_silent'", (rid,)).fetchone()[0]
    delivered = connection.execute("SELECT COUNT(DISTINCT ai_event_id) FROM messages WHERE room_id = ? AND sender_type = 'ai'", (rid,)).fetchone()[0]
    types = connection.execute("SELECT intervention_type, COUNT(*) c FROM ai_events WHERE room_id = ? AND intervention_decision = 'respond' GROUP BY intervention_type", (rid,)).fetchall()
    return {
        "participant_msgs": len(lengths["A"]) + len(lengths["B"]),
        "a_len": sum(lengths["A"]) / len(lengths["A"]) if lengths["A"] else 0,
        "b_len": sum(lengths["B"]) / len(lengths["B"]) if lengths["B"] else 0,
        "judge": judge, "silent": silent, "delivered": delivered,
        "types": {t["intervention_type"]: t["c"] for t in types},
    }


if codes:
    stats = [room_stats(code) for code in codes]
    n = len(stats)
    agg_types: dict[str, int] = {}
    for s in stats:
        for k, v in s["types"].items():
            agg_types[k] = agg_types.get(k, 0) + v
    print("\n================ BATCH REPORT ================")
    print(f"runs completed: {n}/{args.n}  | language {args.language}, condition {args.condition}, "
          f"warmup {args.warmup}, cooldown {args.cooldown}, gap {args.min_gap}")
    print(f"avg participant messages / discussion: {sum(s['participant_msgs'] for s in stats)/n:.1f}")
    print(f"avg A message length: {sum(s['a_len'] for s in stats)/n:.0f} chars | "
          f"avg B: {sum(s['b_len'] for s in stats)/n:.0f} chars")
    if args.condition == "facilitator":
        print(f"avg judge calls: {sum(s['judge'] for s in stats)/n:.1f} | "
              f"avg stay-silent: {sum(s['silent'] for s in stats)/n:.1f} "
              f"({100*sum(s['silent'] for s in stats)/max(1,sum(s['judge'] for s in stats)):.0f}% of judge calls)")
        print(f"avg delivered C interventions: {sum(s['delivered'] for s in stats)/n:.1f}")
        print(f"intervention types (total across batch): {agg_types}")
    print("=============================================")
else:
    print("\nNo runs completed. Check the API/VPN and try again.")
