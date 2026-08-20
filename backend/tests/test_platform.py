import asyncio
import csv
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

TEST_DATA_ROOT = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(TEST_DATA_ROOT, "test.db")
os.environ["EXPORT_DATA_PATH"] = os.path.join(TEST_DATA_ROOT, "exports")
os.environ["OPENAI_API_KEY"] = "test-key"
os.environ["ADMIN_USERNAME"] = "researcher"
os.environ["ADMIN_PASSWORD"] = "secure-test-password"
os.environ["AI_SENTENCE_DELAY_SECONDS"] = "0"
os.environ["MUCA_DEBOUNCE_SECONDS"] = "0"
os.environ["MUCA_WARMUP_MESSAGES"] = "0"
os.environ["MUCA_COOLDOWN_MESSAGES"] = "0"
os.environ["MODERATOR_OPENING_DELAY_SECONDS"] = "0"
os.environ["AI_OPENING_DELAY_SECONDS"] = "0"
os.environ["LIVE_WEB_SEARCH_RETRY_DELAY_SECONDS"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.ai_provider import (
    AIProvider, AIRequestError, AIResult, AISentence, InterventionDecision,
    StructuredOutputError, WebSearchResult, citation_evidence_from_text,
    sanitize_participant_ai_text,
)
from app.config import Settings
from app.database import Database, utc_now
from app.main import (
    ai_log_hub, ai_provider, app, autosave_all_groups, autosave_group, call_ai_with_structured_retry, cancel_room_task, db,
    generate_preview, group_export_status, indexed_brief_evidence, live_web_search_enabled,
    materialize_brief_sources, recover_ai_events, room_history_input, room_tasks,
    run_room_opening, sim_db,
)
from app.prompts import PROMPT_VERSION, build_intervention_judge_prompt, build_room_prompt_snapshot
from app.topics import TOPIC_VERSION


class PlatformTest(unittest.TestCase):
    def setUp(self) -> None:
        self.context = TestClient(app)
        self.client = self.context.__enter__()
        connection = sqlite3.connect(db.path)
        connection.execute("PRAGMA foreign_keys = OFF")
        for table in (
            "final_answer_confirmations", "final_answers", "group_questionnaire_responses",
            "initial_opinions", "post_opinions", "messages", "ai_web_searches", "ai_events", "sessions",
            "participants", "rooms", "group_participants", "experiment_groups", "experiments",
            "topic_research_briefs", "login_attempts",
        ):
            connection.execute(f"DELETE FROM {table}")
        connection.commit()
        connection.close()
        ai_log_hub.clear()
        self.calls: list[tuple[str, list[dict], dict]] = []
        self.original_complete = ai_provider.complete
        self.original_judge = ai_provider.judge_intervention
        self.original_web_search = ai_provider.web_search

        async def complete(instructions, input_items, **kwargs):
            self.calls.append((instructions, input_items, kwargs))
            latest = max(
                int(item["content"].split()[0][1:])
                for item in input_items
                if item["role"] == "user"
            )
            source_ids = sorted(kwargs.get("allowed_source_ids") or [])[:1]
            sentences = [
                AISentence("C: I think this is worth examining carefully.", source_ids)
                if kwargs.get("require_source")
                else "C: I think this is worth examining carefully."
            ]
            return AIResult(["group"], [latest], sentences, "{}", 1)

        async def web_search(_query, **_kwargs):
            return WebSearchResult(
                text="Current planning evidence with a practical cost trade-off.",
                sources=[
                    {"title": "Source one", "url": "https://example.com/one"},
                    {"title": "Source two", "url": "https://example.com/two"},
                ],
                actions=[{"type": "search", "query": "test"}],
                raw_response={"output": []},
                latency_ms=1,
            )

        ai_provider.complete = complete
        ai_provider.web_search = web_search
        login = self.client.post("/api/admin/login", json={"username": "researcher", "password": "secure-test-password"})
        self.assertEqual(login.status_code, 200)
        created = self.client.post("/api/admin/rooms", json={
            "experiment_name": "Pilot",
            "topic": "Does AI change the value of human skills?",
            "condition": "facilitator",
            "ai_mode": "oz_ai",
        })
        self.assertEqual(created.status_code, 200)
        self.code = created.json()["code"]
        self.room_id = created.json()["id"]

    def tearDown(self) -> None:
        ai_provider.complete = self.original_complete
        ai_provider.judge_intervention = self.original_judge
        ai_provider.web_search = self.original_web_search
        self.context.__exit__(None, None, None)

    def wait_for(self, callback, timeout: float = 2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            result = callback()
            if result:
                return result
            time.sleep(0.02)
        self.fail("Timed out waiting for asynchronous room task.")

    def seed_initial_opinions(self, room_id: int | None = None) -> None:
        target_room = room_id if room_id is not None else self.room_id
        for participant in db.fetch_all("SELECT * FROM participants WHERE room_id = ?", (target_room,)):
            db.execute(
                """INSERT OR IGNORE INTO initial_opinions
                (room_id, participant_id, content, created_at, updated_at) VALUES (?, ?, ?, ?, ?)""",
                (
                    target_room, participant["id"],
                    f"Initial opinion from {participant['public_id']}.", utc_now(), utc_now(),
                ),
            )

    def prepare_active(self, seed_opinions: bool = True) -> None:
        self.assertEqual(self.client.post("/api/join", json={"room_code": self.code, "display_name": "Alice"}).status_code, 200)
        self.assertEqual(self.client.post("/api/join", json={"room_code": self.code, "display_name": "Bob"}).status_code, 200)
        if seed_opinions:
            self.seed_initial_opinions()
        self.assertEqual(self.client.post(f"/api/admin/rooms/{self.code}/status", json={"status": "active"}).status_code, 200)

    def add_participant_message(self, content: str = "My view is that AI changes which skills matter."):
        participant = db.fetch_one("SELECT * FROM participants WHERE room_id = ? ORDER BY id LIMIT 1", (self.room_id,))
        return db.add_message(self.room_id, "participant", participant["public_id"], content, participant["id"])

    def generate_preview(self):
        response = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_room_freezes_single_english_prompt_and_model_snapshot(self):
        room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (self.room_id,))
        self.assertEqual(room["ai_mode"], "oz_ai")
        self.assertEqual(room["prompt_version"], PROMPT_VERSION)
        self.assertEqual(room["model"], "gpt-5.4-mini-2026-03-17")
        self.assertEqual(room["reasoning_effort"], "low")
        self.assertIn("goal-oriented group discussion", room["prompt_content"])
        self.assertIn("shared output", room["prompt_content"])
        self.assertIn("Always respond in English", room["prompt_content"])
        self.assertIn("do not write the final answer for the group", room["prompt_content"])
        self.assertNotIn("Japanese", room["prompt_content"])
        self.assertNotIn("target_participants", room["prompt_content"])

    def test_room_creation_defaults_to_muca_ai_and_accepts_oz_ai(self):
        default_room = self.client.post("/api/admin/rooms", json={
            "experiment_name": "Default mode",
            "topic": "A goal-oriented task",
            "condition": "facilitator",
        })
        self.assertEqual(default_room.status_code, 200, default_room.text)
        self.assertEqual(default_room.json()["ai_mode"], "muca_ai")
        oz_room = self.client.post("/api/admin/rooms", json={
            "experiment_name": "OZ mode",
            "topic": "A goal-oriented task",
            "condition": "facilitator",
            "ai_mode": "oz_ai",
        })
        self.assertEqual(oz_room.status_code, 200, oz_room.text)
        self.assertEqual(oz_room.json()["ai_mode"], "oz_ai")

    def test_participant_messages_never_generate_automatically(self):
        self.prepare_active()
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            socket.send_json({"type": "message", "content": "A participant message"})
            event = socket.receive_json()
            while event["type"] != "message":
                event = socket.receive_json()
            self.assertEqual(event["type"], "message")
        self.assertEqual(self.calls, [])
        self.assertEqual(db.fetch_all("SELECT * FROM ai_events WHERE room_id = ?", (self.room_id,)), [])

    def test_manual_preview_rejects_muca_room(self):
        db.execute("UPDATE rooms SET ai_mode = 'muca_ai' WHERE id = ?", (self.room_id,))
        rejected = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview")
        self.assertEqual(rejected.status_code, 409)
        self.assertIn("OZ AI", rejected.text)

    def test_muca_judge_stay_silent_logs_event_without_message(self):
        db.execute("UPDATE rooms SET ai_mode = 'muca_ai' WHERE id = ?", (self.room_id,))
        self.prepare_active()

        async def judge_intervention(instructions, input_items, **kwargs):
            return InterventionDecision(
                "stay_silent", "clarify_decision_point", ["group"], [1],
                "A and B are already making progress.", "{}", 1,
            )

        ai_provider.judge_intervention = judge_intervention
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            socket.send_json({"type": "message", "content": "I think bakery is practical."})
            event = socket.receive_json()
            while event["type"] != "message":
                event = socket.receive_json()
        events = self.wait_for(lambda: db.fetch_all("SELECT * FROM ai_events WHERE room_id = ?", (self.room_id,)))
        self.assertEqual(events[-1]["status"], "judge_stay_silent")
        self.assertEqual(events[-1]["ai_mode"], "muca_ai")
        self.assertEqual(events[-1]["intervention_decision"], "stay_silent")
        self.assertEqual(events[-1]["intervention_type"], "clarify_decision_point")
        self.assertIn("making progress", events[-1]["intervention_reason"])
        self.assertEqual(db.fetch_all("SELECT * FROM messages WHERE sender_type = 'ai'"), [])

    def test_muca_judge_respond_sends_c_automatically(self):
        db.execute("UPDATE rooms SET ai_mode = 'muca_ai' WHERE id = ?", (self.room_id,))
        self.prepare_active()

        async def judge_intervention(instructions, input_items, **kwargs):
            return InterventionDecision(
                "respond", "point_out_tradeoff", ["group"], [1],
                "The group needs to compare trade-offs.", "{}", 1,
            )

        ai_provider.judge_intervention = judge_intervention
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            socket.send_json({"type": "message", "content": "I prefer yoga because it is healthy."})
            event = socket.receive_json()
            while event["type"] != "message":
                event = socket.receive_json()
        ai_messages = self.wait_for(
            lambda: db.fetch_all("SELECT * FROM messages WHERE room_id = ? AND sender_type = 'ai'", (self.room_id,))
        )
        self.assertEqual([message["content"] for message in ai_messages], ["I think this is worth examining carefully."])
        event = db.fetch_one("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id DESC LIMIT 1", (self.room_id,))
        self.assertEqual(event["status"], "completed")
        self.assertEqual(event["intervention_decision"], "respond")
        self.assertEqual(event["intervention_type"], "point_out_tradeoff")
        self.assertIsNotNone(event["judge_response_json"])

    def test_preview_is_private_until_approved(self):
        self.prepare_active()
        self.add_participant_message()
        preview = self.generate_preview()
        self.assertEqual(preview["status"], "preview_ready")
        self.assertEqual(len(preview["web_searches"]), 1)
        self.assertGreaterEqual(len(preview["citations"]), 1)
        self.assertEqual(db.fetch_all("SELECT * FROM messages WHERE sender_type = 'ai'"), [])
        participant_messages = self.client.get(f"/api/rooms/{self.code}/messages").json()["messages"]
        self.assertFalse(any(message["sender_label"] == "C" for message in participant_messages))
        approved = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview/{preview['id']}/approve")
        self.assertEqual(approved.status_code, 200, approved.text)
        ai_messages = db.fetch_all("SELECT * FROM messages WHERE sender_type = 'ai'")
        self.assertEqual([message["content"] for message in ai_messages], ["I think this is worth examining carefully."])
        participant_c = [
            message for message in self.client.get(f"/api/rooms/{self.code}/messages").json()["messages"]
            if message["sender_label"] == "C"
        ]
        self.assertEqual(len(participant_c), 1)
        self.assertNotIn("citations", participant_c[0])
        self.assertNotIn("http", participant_c[0]["content"])
        admin_c = [
            message for message in self.client.get(f"/api/admin/rooms/{self.code}/messages").json()["messages"]
            if message["sender_label"] == "C"
        ]
        self.assertGreaterEqual(len(admin_c[0]["citations"]), 1)
        self.assertEqual(len(self.calls), 1)

    def test_participant_payload_hides_names_and_historical_ai_sources(self):
        joined = self.client.post(
            "/api/join", json={"room_code": self.code, "display_name": "Alice"},
        )
        self.assertEqual(joined.status_code, 200, joined.text)
        joined_payload = joined.json()
        self.assertNotIn("display_name", joined_payload["participant"])
        self.assertNotIn("stable_id", joined_payload["participant"])
        self.assertTrue(all(
            "display_name" not in participant
            for participant in joined_payload["room"]["participants"]
        ))

        participant = db.fetch_one(
            "SELECT * FROM participants WHERE room_id = ? AND display_name = 'Alice'",
            (self.room_id,),
        )
        human_message = db.add_message(
            self.room_id, "participant", participant["public_id"], "My planning idea.", participant["id"],
        )
        db.add_message(
            self.room_id,
            "ai",
            "C",
            "会場条件を確認してください。[J2-S7] https://example.com/guide 出典: Example guide",
            citations_json=json.dumps([{
                "id": "J2-S7", "title": "Example guide", "url": "https://example.com/guide",
            }]),
        )

        participant_messages = self.client.get(f"/api/rooms/{self.code}/messages").json()["messages"]
        participant_ai = next(message for message in participant_messages if message["sender_label"] == "C")
        self.assertEqual(participant_ai["content"], "会場条件を確認してください。")
        self.assertNotIn("citations", participant_ai)

        admin_messages = self.client.get(f"/api/admin/rooms/{self.code}/messages").json()["messages"]
        admin_ai = next(message for message in admin_messages if message["sender_label"] == "C")
        self.assertIn("[J2-S7]", admin_ai["content"])
        self.assertEqual(admin_ai["citations"][0]["id"], "J2-S7")

        _, input_items = room_history_input(self.room_id)
        serialized_input = json.dumps(input_items, ensure_ascii=False)
        self.assertNotIn("Alice", serialized_input)
        self.assertIn(f"#{human_message['sequence']} A: My planning idea.", serialized_input)
        self.assertNotIn("[J2-S7]", serialized_input)
        self.assertNotIn("https://", serialized_input)

    def test_new_participant_message_makes_preview_stale_without_regeneration(self):
        self.prepare_active()
        self.add_participant_message()
        preview = self.generate_preview()
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            socket.send_json({"type": "message", "content": "A newer contribution"})
            socket.receive_json()
        stale = self.client.get(f"/api/admin/rooms/{self.code}/ai-preview").json()
        self.assertEqual(stale["id"], preview["id"])
        self.assertEqual(stale["status"], "preview_stale")
        self.assertEqual(len(self.calls), 1)
        rejected = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview/{preview['id']}/approve")
        self.assertEqual(rejected.status_code, 409)

    def test_regenerate_preserves_previous_preview_event(self):
        self.prepare_active()
        self.add_participant_message()
        first = self.generate_preview()
        second = self.generate_preview()
        self.assertNotEqual(first["id"], second["id"])
        events = db.fetch_all("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id", (self.room_id,))
        self.assertEqual(events[0]["status"], "preview_discarded")
        self.assertEqual(events[0]["superseded_by_event_id"], events[1]["id"])
        self.assertEqual(events[1]["status"], "preview_ready")

    def test_discarded_preview_is_never_sent(self):
        self.prepare_active()
        self.add_participant_message()
        preview = self.generate_preview()
        discarded = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview/{preview['id']}/discard")
        self.assertEqual(discarded.status_code, 200)
        approved = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview/{preview['id']}/approve")
        self.assertEqual(approved.status_code, 409)
        self.assertEqual(db.fetch_all("SELECT * FROM messages WHERE sender_type = 'ai'"), [])

    def test_concurrent_approval_claims_only_once(self):
        self.prepare_active()
        self.add_participant_message()
        preview = self.generate_preview()
        with ThreadPoolExecutor(max_workers=20) as pool:
            results = list(pool.map(lambda _: db.approve_preview_event(self.room_id, preview["id"]), range(20)))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_c_requires_new_participant_message_after_approval(self):
        self.prepare_active()
        self.add_participant_message()
        preview = self.generate_preview()
        self.client.post(f"/api/admin/rooms/{self.code}/ai-preview/{preview['id']}/approve")
        rejected = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview")
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("wait for a new message", rejected.text)

    def test_participant_payload_never_exposes_preview_or_internal_metadata(self):
        self.prepare_active()
        self.add_participant_message()
        self.generate_preview()
        payload = self.client.get(f"/api/rooms/{self.code}/messages").json()
        serialized = json.dumps(payload)
        for hidden in (
            "response_text", "target_participants", "reply_to_sequences", "ai_event_id",
            "sender_type", "intervention_decision", "intervention_reason", "judge_response_json",
        ):
            self.assertNotIn(hidden, serialized)

    def test_exports_include_preview_attempts_and_metadata(self):
        self.prepare_active()
        self.add_participant_message()
        preview = self.generate_preview()
        exported = self.client.get(f"/api/admin/rooms/{self.code}/export.json").json()
        event = exported["ai_events"][-1]
        self.assertEqual(event["id"], preview["id"])
        self.assertEqual(event["status"], "preview_ready")
        self.assertEqual(event["model"], "gpt-5.4-mini-2026-03-17")
        self.assertEqual(event["ai_mode"], "oz_ai")
        self.assertEqual(event["reasoning_effort"], "low")
        self.assertIsNotNone(event["reply_to_sequences_json"])
        self.assertEqual(len(exported["ai_web_searches"]), 1)
        search = exported["ai_web_searches"][0]
        self.assertEqual(search["status"], "completed")
        self.assertEqual(len(search["sources"]), 2)
        self.assertNotIn("Alice", search["query"])
        self.assertNotIn("Bob", search["query"])
        self.assertNotIn("Initial opinion", search["query"])
        csv_export = self.client.get(f"/api/admin/rooms/{self.code}/messages.csv")
        self.assertIn("ai_event", csv_export.text)
        self.assertIn("ai_web_search", csv_export.text)
        self.assertIn("ai_mode", csv_export.text)
        self.assertIn("preview_ready", csv_export.text)

    def test_live_web_search_retries_once_then_exports_success(self):
        self.prepare_active()
        self.add_participant_message("Compare the current costs before deciding.")
        calls = 0

        async def flaky_search(_query, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise StructuredOutputError(
                    "Search result had too few sources.", raw_text="{}", latency_ms=7,
                )
            return WebSearchResult(
                text="Two current sources support a cost comparison.",
                sources=[
                    {"title": "Source one", "url": "https://example.com/one"},
                    {"title": "Source two", "url": "https://example.com/two"},
                ],
                actions=[{"type": "search", "query": "cost comparison"}],
                raw_response={"output": []},
                latency_ms=11,
            )

        ai_provider.web_search = flaky_search
        preview = self.generate_preview()
        self.assertEqual(preview["status"], "preview_ready")
        self.assertEqual(calls, 2)
        attempts = db.fetch_all(
            "SELECT * FROM ai_web_searches WHERE ai_event_id = ? ORDER BY attempt",
            (preview["id"],),
        )
        self.assertEqual([attempt["status"] for attempt in attempts], ["error", "completed"])
        summary = self.client.get(f"/api/admin/rooms/{self.code}/summary.json").json()
        self.assertEqual(summary["live_web_search"]["retry_count"], 1)
        self.assertEqual(summary["live_web_search"]["retry_success_count"], 1)

    def test_nonretryable_live_web_error_keeps_session_running_and_c_silent(self):
        self.prepare_active()
        self.add_participant_message("Please check this proposal.")
        calls = 0

        async def rejected_search(_query, **_kwargs):
            nonlocal calls
            calls += 1
            raise AIRequestError(
                "Authentication failed.", status_code=401, retryable=False, raw_text="unauthorized",
            )

        ai_provider.web_search = rejected_search
        response = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "web_search_error")
        self.assertEqual(calls, 1)
        self.assertEqual(
            db.fetch_all("SELECT * FROM messages WHERE room_id = ? AND sender_type = 'ai'", (self.room_id,)),
            [],
        )
        room = self.client.get(f"/api/admin/rooms/{self.code}/monitor").json()["room"]
        self.assertEqual(room["status"], "active")

    def test_live_search_is_not_cancelled_and_generation_uses_newer_chat(self):
        self.prepare_active()
        self.add_participant_message("First proposal before search.")
        search_started = threading.Event()
        release_search = threading.Event()

        async def slow_search(_query, **_kwargs):
            search_started.set()
            await asyncio.to_thread(release_search.wait, 2)
            return WebSearchResult(
                text="Current evidence for the proposal.",
                sources=[
                    {"title": "Source one", "url": "https://example.com/one"},
                    {"title": "Source two", "url": "https://example.com/two"},
                ],
                actions=[{"type": "search", "query": "proposal"}],
                raw_response={"output": []},
                latency_ms=20,
            )

        ai_provider.web_search = slow_search
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(lambda: asyncio.run(generate_preview(self.room_id)))
            self.assertTrue(search_started.wait(1))
            with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
                socket.send_json({"type": "message", "content": "New contribution while search is running."})
                event = socket.receive_json()
                while event.get("type") != "message":
                    event = socket.receive_json()
                latest_sequence = event["message"]["sequence"]
            release_search.set()
            result = future.result(timeout=3)
        self.assertEqual(result["status"], "preview_ready")
        event = db.fetch_one("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id DESC", (self.room_id,))
        self.assertEqual(event["trigger_sequence"], latest_sequence)
        self.assertIn("New contribution while search is running.", event["request_messages_json"])

    def test_structured_output_retries_once_and_logs_both_attempts(self):
        event_id = self.insert_ai_event("judge_generating", 91)
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise StructuredOutputError(
                    "invalid structured output", raw_text="not-json", latency_ms=12,
                )
            return AIResult(["group"], [91], ["A valid retry."], '{"sentences":["A valid retry."]}', 18)

        result = asyncio.run(call_ai_with_structured_retry(event_id, "response", operation))
        self.assertEqual(result.sentences, ["A valid retry."])
        self.assertEqual(calls, 2)
        event = db.fetch_one("SELECT generation_attempts_json FROM ai_events WHERE id = ?", (event_id,))
        attempts = json.loads(event["generation_attempts_json"])
        self.assertEqual([item["outcome"] for item in attempts], ["structured_output_error", "success"])
        self.assertEqual([item["attempt"] for item in attempts], [1, 2])
        self.assertEqual(attempts[0]["raw_text"], "not-json")

    def test_research_brief_uses_actual_citation_evidence_and_rejects_unsupported_facts(self):
        price_url = "https://www.miyaco.jp/SHOP/2016072.html?utm_source=openai"
        rule_url = "https://www.city.ota.tokyo.jp/example/gakuen.pdf"
        lines = [
            f"- 紙皿100枚の価格は980円。 ([価格]({price_url}))",
            f"- 学園祭の臨時出店では事前相談が必要です。 ([規則]({rule_url}))",
        ]
        text = "\n".join(lines)
        annotations = []
        for label, url in (("価格", price_url), ("規則", rule_url)):
            marker = f"([{label}]({url}))"
            start = text.index(marker)
            annotations.append({
                "type": "url_citation",
                "start_index": start,
                "end_index": start + len(marker),
                "url": url,
            })
        citation_evidence = citation_evidence_from_text(text, annotations)
        self.assertEqual(
            citation_evidence[0]["urls"],
            ["https://www.miyaco.jp/SHOP/2016072.html"],
        )
        sources = [
            {
                "id": "J1-S1", "title": "価格",
                "url": "https://www.miyaco.jp/SHOP/2016072.html",
                "context": "japan_practical",
            },
            {
                "id": "J1-S2", "title": "規則", "url": rule_url,
                "context": "japan_practical",
            },
        ]
        indexed = indexed_brief_evidence(
            WebSearchResult(text, sources, [{"type": "search"}], {}, 1, citation_evidence),
            sources,
            id_prefix="J1-E",
        )
        materialized = materialize_brief_sources({
            "facts": [
                {
                    "text": "紙皿100枚の価格は980円です。",
                    "context": "japan_practical",
                    "evidence_ids": ["J1-E1"],
                },
                {
                    "text": "学園祭の臨時出店では事前相談が必要です。",
                    "context": "japan_practical",
                    "evidence_ids": ["J1-E2"],
                },
            ],
            "planning_considerations": ["費用", "規則", "運営"],
        }, indexed)
        self.assertEqual(materialized["facts"][0]["source_ids"], ["J1-S1"])
        self.assertEqual(materialized["facts"][1]["source_ids"], ["J1-S2"])

        invalid_cases = (
            {
                "text": "紙皿100枚の価格は1,500円です。",
                "context": "japan_practical",
                "evidence_ids": ["J1-E1"],
            },
            {
                "text": "私たちは紙皿を販売する。",
                "context": "japan_practical",
                "evidence_ids": ["J1-E1"],
            },
            {
                "text": "タイムテーブルは10:00から販売、16:00に終了とする。",
                "context": "japan_practical",
                "evidence_ids": ["J1-E1"],
            },
            {
                "text": "紙皿100枚の価格は980円です。",
                "context": "japan_practical",
                "evidence_ids": ["J1-E99"],
            },
        )
        for fact in invalid_cases:
            with self.assertRaises(StructuredOutputError):
                materialize_brief_sources(
                    {"facts": [fact], "planning_considerations": ["費用", "規則", "運営"]},
                    indexed,
                )

    def test_structured_output_stops_after_second_failure(self):
        event_id = self.insert_ai_event("judge_generating", 92)
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            raise StructuredOutputError("still invalid", raw_text=f"bad-{calls}", latency_ms=calls)

        with self.assertRaises(StructuredOutputError):
            asyncio.run(call_ai_with_structured_retry(event_id, "judge", operation))
        self.assertEqual(calls, 2)
        event = db.fetch_one("SELECT generation_attempts_json FROM ai_events WHERE id = ?", (event_id,))
        self.assertEqual(len(json.loads(event["generation_attempts_json"])), 2)

    def test_non_structured_ai_error_is_not_retried(self):
        event_id = self.insert_ai_event("judge_generating", 93)
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            raise RuntimeError("AI API request failed")

        with self.assertRaises(RuntimeError):
            asyncio.run(call_ai_with_structured_retry(event_id, "response", operation))
        self.assertEqual(calls, 1)
        event = db.fetch_one("SELECT generation_attempts_json FROM ai_events WHERE id = ?", (event_id,))
        self.assertIsNone(event["generation_attempts_json"])

    def insert_ai_event(self, status: str, trigger_sequence: int) -> int:
        return db.execute(
            """INSERT INTO ai_events (room_id, trigger_reason, ai_mode, prompt_version, provider, model,
            temperature, max_tokens, request_messages_json, status, trigger_sequence, created_at)
            VALUES (?, 'muca_intervention_judge', 'muca_ai', ?, 'openai', 'test-model', 0, 512, '{}', ?, ?, ?)""",
            (self.room_id, PROMPT_VERSION, status, trigger_sequence, utc_now()),
        )

    def test_whitespace_only_topic_and_name_are_rejected(self):
        blank_topic = self.client.post("/api/admin/rooms", json={
            "experiment_name": "Blank topic",
            "topic": "   \n\t  ",
            "condition": "facilitator",
        })
        self.assertEqual(blank_topic.status_code, 422)
        padded = self.client.post("/api/admin/rooms", json={
            "experiment_name": "  Padded  ",
            "topic": "  A padded topic  ",
            "condition": "facilitator",
        })
        self.assertEqual(padded.status_code, 200, padded.text)
        room = padded.json()
        self.assertEqual(room["topic"], "A padded topic")
        self.assertIn("Task: A padded topic", room["prompt_content"])
        blank_name = self.client.post("/api/join", json={"room_code": self.code, "display_name": "   "})
        self.assertEqual(blank_name.status_code, 422)

    def test_cancel_room_task_classifies_interruption_stage(self):
        async def cancel_with_status(initial_status: str, trigger_sequence: int, delivered: bool) -> str:
            event_id = self.insert_ai_event(initial_status, trigger_sequence)
            if delivered:
                db.add_message(
                    self.room_id, "ai", "C", "A delivered sentence.",
                    ai_event_id=event_id, sentence_index=0,
                )
            task = asyncio.create_task(asyncio.sleep(60))
            room_tasks[self.room_id] = (event_id, task)
            cancel_room_task(self.room_id)
            await asyncio.gather(task, return_exceptions=True)
            room_tasks.pop(self.room_id, None)
            return db.fetch_one("SELECT status FROM ai_events WHERE id = ?", (event_id,))["status"]

        self.assertEqual(asyncio.run(cancel_with_status("judge_generating", 1, False)), "judge_interrupted")
        self.assertEqual(asyncio.run(cancel_with_status("auto_generating", 2, False)), "generation_interrupted")
        self.assertEqual(asyncio.run(cancel_with_status("sending", 3, False)), "generation_interrupted")
        self.assertEqual(asyncio.run(cancel_with_status("sending", 4, True)), "interrupted_delivery")

    def test_startup_recovery_distinguishes_sending_without_delivery(self):
        undelivered = self.insert_ai_event("sending", 5)
        delivered = self.insert_ai_event("sending", 6)
        db.add_message(
            self.room_id, "ai", "C", "A delivered sentence.",
            ai_event_id=delivered, sentence_index=0,
        )
        asyncio.run(recover_ai_events())
        self.assertEqual(
            db.fetch_one("SELECT status FROM ai_events WHERE id = ?", (undelivered,))["status"],
            "generation_interrupted",
        )
        self.assertEqual(
            db.fetch_one("SELECT status FROM ai_events WHERE id = ?", (delivered,))["status"],
            "interrupted_delivery",
        )

    def test_muca_new_message_interrupts_running_judge(self):
        db.execute("UPDATE rooms SET ai_mode = 'muca_ai' WHERE id = ?", (self.room_id,))
        self.prepare_active()
        judge_started = threading.Event()
        release_judge = threading.Event()
        judge_calls: list[int] = []

        async def judge_intervention(instructions, input_items, **kwargs):
            judge_calls.append(len(judge_calls) + 1)
            if len(judge_calls) == 1:
                judge_started.set()
                while not release_judge.is_set():
                    await asyncio.sleep(0.01)
            return InterventionDecision(
                "stay_silent", "clarify_decision_point", ["group"], [1],
                "No intervention is needed yet.", "{}", 1,
            )

        ai_provider.judge_intervention = judge_intervention
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            socket.send_json({"type": "message", "content": "First message under judgment."})
            event = socket.receive_json()
            while event["type"] != "message":
                event = socket.receive_json()
            self.assertTrue(judge_started.wait(timeout=2.0))
            socket.send_json({"type": "message", "content": "Second message interrupts the judge."})
            event = socket.receive_json()
            while event["type"] != "message":
                event = socket.receive_json()
            release_judge.set()

        def both_events_settled():
            rows = db.fetch_all("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id", (self.room_id,))
            if len(rows) == 2 and rows[1]["status"] == "judge_stay_silent":
                return rows
            return None

        events = self.wait_for(both_events_settled)
        self.assertEqual(events[0]["status"], "judge_interrupted")
        self.assertEqual(events[1]["status"], "judge_stay_silent")
        self.assertEqual(db.fetch_all("SELECT * FROM messages WHERE sender_type = 'ai'"), [])

    def test_moderator_message_reaches_participants_without_ai_trigger(self):
        db.execute("UPDATE rooms SET ai_mode = 'muca_ai' WHERE id = ?", (self.room_id,))
        self.prepare_active()
        sent = self.client.post(
            f"/api/admin/rooms/{self.code}/messages",
            json={"content": "Please start moving toward a shared decision."},
        )
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(sent.json()["sender_label"], "Moderator")
        visible = self.client.get(f"/api/rooms/{self.code}/messages").json()["messages"]
        self.assertTrue(any(message["sender_label"] == "Moderator" for message in visible))
        self.assertEqual(db.fetch_all("SELECT * FROM ai_events WHERE room_id = ?", (self.room_id,)), [])
        self.assertEqual(self.calls, [])

    def test_moderator_message_does_not_invalidate_oz_preview(self):
        self.prepare_active()
        self.add_participant_message()
        preview = self.generate_preview()
        reminder = self.client.post(
            f"/api/admin/rooms/{self.code}/messages",
            json={"content": "Two minutes left, please wrap up."},
        )
        self.assertEqual(reminder.status_code, 200, reminder.text)
        approved = self.client.post(f"/api/admin/rooms/{self.code}/ai-preview/{preview['id']}/approve")
        self.assertEqual(approved.status_code, 200, approved.text)
        ai_messages = db.fetch_all("SELECT * FROM messages WHERE sender_type = 'ai'")
        self.assertEqual(len(ai_messages), 1)

    def test_final_answer_submit_update_and_export(self):
        self.prepare_active()
        blank = self.client.post(f"/api/rooms/{self.code}/final-answer", json={"content": "   "})
        self.assertEqual(blank.status_code, 422)
        first = self.client.post(f"/api/rooms/{self.code}/final-answer", json={"content": "We choose bakery."})
        self.assertEqual(first.status_code, 200, first.text)
        second = self.client.post(f"/api/rooms/{self.code}/final-answer", json={"content": "We choose yoga instead."})
        self.assertEqual(second.status_code, 200, second.text)
        rows = db.fetch_all("SELECT * FROM final_answers WHERE room_id = ?", (self.room_id,))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["content"], "We choose yoga instead.")
        restored = self.client.get(f"/api/rooms/{self.code}/final-answer").json()["final_answer"]
        self.assertEqual(restored["content"], "We choose yoga instead.")
        exported = self.client.get(f"/api/admin/rooms/{self.code}/export.json").json()
        self.assertEqual(len(exported["final_answers"]), 1)
        self.assertEqual(exported["final_answers"][0]["public_id"], "B")
        csv_export = self.client.get(f"/api/admin/rooms/{self.code}/messages.csv")
        self.assertIn("final_answer", csv_export.text)
        self.assertIn("We choose yoga instead.", csv_export.text)

    def test_final_answer_requires_active_room(self):
        self.client.post("/api/join", json={"room_code": self.code, "display_name": "Alice"})
        rejected = self.client.post(f"/api/rooms/{self.code}/final-answer", json={"content": "Too early."})
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("not active", rejected.text)

    def test_admin_monitor_requires_login_and_reports_timer(self):
        anonymous = TestClient(app)
        self.assertEqual(anonymous.get(f"/api/admin/rooms/{self.code}/monitor").status_code, 401)
        self.assertEqual(anonymous.get(f"/api/admin/rooms/{self.code}/messages").status_code, 401)
        self.assertEqual(
            anonymous.post(f"/api/admin/rooms/{self.code}/messages", json={"content": "hello"}).status_code, 401,
        )
        before = self.client.get(f"/api/admin/rooms/{self.code}/monitor").json()
        self.assertIsNone(before["room"]["started_at"])
        self.assertEqual(before["room"]["discussion_duration_seconds"], 900)
        self.prepare_active()
        after = self.client.get(f"/api/admin/rooms/{self.code}/monitor").json()
        self.assertIsNotNone(after["room"]["started_at"])
        participant_view = self.client.get(f"/api/rooms/{self.code}").json()["room"]
        self.assertIsNotNone(participant_view["started_at"])
        self.assertEqual(participant_view["discussion_duration_seconds"], 900)

    def test_admin_ai_log_websocket_sends_existing_and_live_entries(self):
        async def emit(stage: str, message: str):
            await ai_log_hub.emit(
                room_id=self.room_id,
                stage=stage,
                message=message,
                ai_event_id=77,
            )

        self.context.portal.call(emit, "judge_started", "Judge started for test.")
        with self.client.websocket_connect("/ws/admin/ai-log") as socket:
            snapshot = socket.receive_json()
            self.assertEqual(snapshot["type"], "snapshot")
            self.assertEqual(snapshot["entries"][-1]["stage"], "judge_started")
            self.context.portal.call(emit, "response_ready", "Response ready for test.")
            live = socket.receive_json()
            self.assertEqual(live["type"], "ai_log")
            self.assertEqual(live["entry"]["stage"], "response_ready")

    def test_unauthenticated_websockets_complete_handshake_then_close_with_1008(self):
        with TestClient(app) as anonymous:
            for path in (
                "/ws/admin/ai-log",
                f"/ws/admin/rooms/{self.code}",
                "/ws/admin/simulate",
                f"/ws/rooms/{self.code}",
            ):
                with anonymous.websocket_connect(path) as socket:
                    with self.assertRaises(WebSocketDisconnect) as closed:
                        socket.receive_json()
                    self.assertEqual(closed.exception.code, 1008)

    def test_join_assigns_a_and_b_and_rejects_third(self):
        first = self.client.post("/api/join", json={"room_code": self.code, "display_name": "Alice"})
        second = self.client.post("/api/join", json={"room_code": self.code, "display_name": "Bob"})
        third = self.client.post("/api/join", json={"room_code": self.code, "display_name": "Carol"})
        self.assertEqual(first.json()["participant"]["public_id"], "A")
        self.assertEqual(second.json()["participant"]["public_id"], "B")
        self.assertEqual(third.status_code, 409)

    def test_human_only_room_hosts_three_humans_without_ai(self):
        created = self.client.post("/api/admin/rooms", json={
            "experiment_name": "Human only",
            "topic": "A goal-oriented task without AI",
            "condition": "human_only",
        })
        self.assertEqual(created.status_code, 200, created.text)
        room = created.json()
        self.assertEqual(room["condition"], "human_only")
        self.assertEqual(room["ai_mode"], "none")
        self.assertEqual(room["capacity"], 3)
        self.assertIsNone(room["prompt_content"])
        code = room["code"]
        for name, expected in (("Alice", "A"), ("Bob", "B"), ("Carol", "C")):
            joined = self.client.post("/api/join", json={"room_code": code, "display_name": name})
            self.assertEqual(joined.status_code, 200, joined.text)
            self.assertEqual(joined.json()["participant"]["public_id"], expected)
        fourth = self.client.post("/api/join", json={"room_code": code, "display_name": "Dave"})
        self.assertEqual(fourth.status_code, 409)
        self.seed_initial_opinions(room["id"])
        started = self.client.post(f"/api/admin/rooms/{code}/status", json={"status": "active"})
        self.assertEqual(started.status_code, 200, started.text)
        with self.client.websocket_connect(f"/ws/rooms/{code}") as socket:
            socket.send_json({"type": "message", "content": "A human-only contribution."})
            event = socket.receive_json()
            while event["type"] != "message":
                event = socket.receive_json()
        self.assertEqual(db.fetch_all("SELECT * FROM ai_events WHERE room_id = ?", (room["id"],)), [])
        self.assertEqual(self.calls, [])
        preview = self.client.post(f"/api/admin/rooms/{code}/ai-preview")
        self.assertEqual(preview.status_code, 409)

    def test_human_only_room_requires_three_participants_to_start(self):
        created = self.client.post("/api/admin/rooms", json={
            "experiment_name": "Human only",
            "topic": "A goal-oriented task without AI",
            "condition": "human_only",
        })
        code = created.json()["code"]
        self.client.post("/api/join", json={"room_code": code, "display_name": "Alice"})
        self.client.post("/api/join", json={"room_code": code, "display_name": "Bob"})
        rejected = self.client.post(f"/api/admin/rooms/{code}/status", json={"status": "active"})
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("Exactly 3 participants", rejected.text)

    def test_initial_opinion_gate_and_locking(self):
        self.client.post("/api/join", json={"room_code": self.code, "display_name": "Alice"})
        self.client.post("/api/join", json={"room_code": self.code, "display_name": "Bob"})
        draft = self.client.post(f"/api/rooms/{self.code}/initial-opinion", json={"content": "First draft."})
        self.assertEqual(draft.status_code, 200, draft.text)
        revised = self.client.post(f"/api/rooms/{self.code}/initial-opinion", json={"content": "Revised draft."})
        self.assertEqual(revised.status_code, 200, revised.text)
        restored = self.client.get(f"/api/rooms/{self.code}/initial-opinion").json()["initial_opinion"]
        self.assertEqual(restored["content"], "Revised draft.")
        self.assertEqual(self.client.post(f"/api/admin/rooms/{self.code}/status", json={"status": "active"}).status_code, 200)
        locked = self.client.post(f"/api/rooms/{self.code}/initial-opinion", json={"content": "Too late."})
        self.assertEqual(locked.status_code, 400)
        self.assertIn("locked", locked.text)
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            socket.send_json({"type": "message", "content": "Bob can chat after submitting."})
            event = socket.receive_json()
            while event["type"] != "message":
                event = socket.receive_json()
            self.assertEqual(event["message"]["content"], "Bob can chat after submitting.")
        exported = self.client.get(f"/api/admin/rooms/{self.code}/export.json").json()
        self.assertEqual(len(exported["initial_opinions"]), 1)
        self.assertEqual(exported["initial_opinions"][0]["public_id"], "B")
        csv_export = self.client.get(f"/api/admin/rooms/{self.code}/messages.csv")
        self.assertIn("initial_opinion", csv_export.text)
        self.assertIn("Revised draft.", csv_export.text)

    def test_chat_is_blocked_until_initial_opinion_submitted(self):
        self.prepare_active(seed_opinions=False)
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            socket.send_json({"type": "message", "content": "Blocked message."})
            event = socket.receive_json()
            while event["type"] not in {"error", "message"}:
                event = socket.receive_json()
            self.assertEqual(event["type"], "error")
            self.assertIn("initial opinion", event["message"])
        self.assertEqual(db.fetch_all("SELECT * FROM messages WHERE room_id = ?", (self.room_id,)), [])

    def respond_judge(self):
        async def judge_intervention(instructions, input_items, **kwargs):
            return InterventionDecision(
                "respond", "point_out_tradeoff", ["group"], [1],
                "The group should compare options.", "{}", 1,
            )
        ai_provider.judge_intervention = judge_intervention

    def test_post_opinion_after_close_and_export(self):
        self.prepare_active()
        premature = self.client.post(f"/api/rooms/{self.code}/post-opinion", json={"content": "Too early."})
        self.assertEqual(premature.status_code, 400)
        self.assertIn("after the discussion", premature.text)
        self.assertEqual(self.client.post(f"/api/admin/rooms/{self.code}/status", json={"status": "closed"}).status_code, 200)
        blank = self.client.post(f"/api/rooms/{self.code}/post-opinion", json={"content": "   "})
        self.assertEqual(blank.status_code, 422)
        first = self.client.post(f"/api/rooms/{self.code}/post-opinion", json={"content": "My own view is bakery."})
        self.assertEqual(first.status_code, 200, first.text)
        updated = self.client.post(f"/api/rooms/{self.code}/post-opinion", json={"content": "Actually, yoga."})
        self.assertEqual(updated.status_code, 200, updated.text)
        restored = self.client.get(f"/api/rooms/{self.code}/post-opinion").json()["post_opinion"]
        self.assertEqual(restored["content"], "Actually, yoga.")
        rows = db.fetch_all("SELECT * FROM post_opinions WHERE room_id = ?", (self.room_id,))
        self.assertEqual(len(rows), 1)
        exported = self.client.get(f"/api/admin/rooms/{self.code}/export.json").json()
        self.assertEqual(len(exported["post_opinions"]), 1)
        self.assertEqual(exported["post_opinions"][0]["content"], "Actually, yoga.")
        summary = self.client.get(f"/api/admin/rooms/{self.code}/summary.json").json()
        self.assertEqual(len(summary["post_opinions"]), 1)
        csv_export = self.client.get(f"/api/admin/rooms/{self.code}/messages.csv")
        self.assertIn("post_opinion", csv_export.text)
        self.assertIn("Actually, yoga.", csv_export.text)

    def test_questionnaire_flow_after_close(self):
        from app.questionnaire import LIKERT_MAX, LIKERT_MIN, items_for_block

        human_items = items_for_block("human_only")
        ai_items = items_for_block("ai")
        self.assertEqual((LIKERT_MIN, LIKERT_MAX), (1, 5))
        self.assertEqual(len(human_items), 12)
        self.assertEqual(len(ai_items), 18)
        self.assertTrue(all("source" in item and "original" in item for item in ai_items))

    def test_questionnaire_hides_ai_items_in_human_only_rooms(self):
        from app.questionnaire import items_for_block

        human_items = items_for_block("human_only")
        self.assertEqual(len(human_items), 12)
        self.assertFalse(any(str(item["id"]).startswith("q13") for item in human_items))

    def test_muca_warmup_delays_first_intervention(self):
        db.execute(
            "UPDATE rooms SET ai_mode = 'muca_ai', muca_warmup_messages = 2 WHERE id = ?",
            (self.room_id,),
        )
        self.prepare_active()
        self.respond_judge()
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            def send_and_ack(content: str) -> None:
                socket.send_json({"type": "message", "content": content})
                event = socket.receive_json()
                while event["type"] != "message":
                    event = socket.receive_json()

            send_and_ack("First message, C is still warming up.")
            time.sleep(0.3)
            # Only one participant message so far (< warmup of 2): C must not act yet.
            self.assertEqual(db.fetch_all("SELECT * FROM ai_events WHERE room_id = ?", (self.room_id,)), [])
            send_and_ack("Second message, warm-up is over.")
            self.wait_for(lambda: db.fetch_all(
                "SELECT * FROM messages WHERE room_id = ? AND sender_type = 'ai'", (self.room_id,),
            ))

    def test_muca_cooldown_blocks_repeated_move(self):
        db.execute(
            "UPDATE rooms SET ai_mode = 'muca_ai', muca_cooldown_messages = 3 WHERE id = ?",
            (self.room_id,),
        )
        self.prepare_active()
        self.respond_judge()  # always returns intervention_type 'point_out_tradeoff'
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            def send_and_ack(content: str) -> None:
                socket.send_json({"type": "message", "content": content})
                event = socket.receive_json()
                while event["type"] != "message":
                    event = socket.receive_json()

            send_and_ack("First trigger.")
            self.wait_for(lambda: db.fetch_all(
                "SELECT * FROM messages WHERE room_id = ? AND sender_type = 'ai'", (self.room_id,),
            ))
            send_and_ack("Second trigger, same move is on cool-down.")
            self.wait_for(lambda: len(db.fetch_all("SELECT * FROM ai_events WHERE room_id = ?", (self.room_id,))) == 2 or None)
        events = db.fetch_all("SELECT * FROM ai_events WHERE room_id = ? ORDER BY id", (self.room_id,))
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1]["status"], "judge_stay_silent")
        self.assertIn("cooldown", events[1]["intervention_reason"])
        ai_messages = db.fetch_all("SELECT * FROM messages WHERE room_id = ? AND sender_type = 'ai'", (self.room_id,))
        self.assertEqual(len(ai_messages), 1)

    def test_muca_min_gap_delays_next_intervention(self):
        db.execute(
            "UPDATE rooms SET ai_mode = 'muca_ai', muca_min_gap_messages = 2 WHERE id = ?",
            (self.room_id,),
        )
        self.prepare_active()
        self.respond_judge()
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            def send_and_ack(content: str) -> None:
                socket.send_json({"type": "message", "content": content})
                event = socket.receive_json()
                while event["type"] != "message":
                    event = socket.receive_json()

            send_and_ack("First trigger.")
            self.wait_for(lambda: len(db.fetch_all(
                "SELECT * FROM messages WHERE room_id = ? AND sender_type = 'ai'", (self.room_id,),
            )) == 1 or None)
            send_and_ack("Only one message since C spoke.")
            time.sleep(0.3)
            self.assertEqual(len(db.fetch_all("SELECT * FROM ai_events WHERE room_id = ?", (self.room_id,))), 1)
            send_and_ack("Second message since C spoke.")
            self.wait_for(lambda: len(db.fetch_all(
                "SELECT * FROM messages WHERE room_id = ? AND sender_type = 'ai'", (self.room_id,),
            )) == 2 or None)
        events = db.fetch_all("SELECT * FROM ai_events WHERE room_id = ?", (self.room_id,))
        self.assertEqual(len(events), 2)

    def test_summary_export_reports_process_metrics(self):
        db.execute("UPDATE rooms SET ai_mode = 'muca_ai' WHERE id = ?", (self.room_id,))
        self.prepare_active()
        self.respond_judge()
        with self.client.websocket_connect(f"/ws/rooms/{self.code}") as socket:
            socket.send_json({"type": "message", "content": "Let us compare the options carefully."})
            event = socket.receive_json()
            while event["type"] != "message":
                event = socket.receive_json()
        self.wait_for(lambda: db.fetch_all(
            "SELECT * FROM messages WHERE room_id = ? AND sender_type = 'ai'", (self.room_id,),
        ))
        self.assertEqual(
            self.client.post(f"/api/rooms/{self.code}/final-answer", json={"content": "Our final plan."}).status_code,
            200,
        )
        self.assertEqual(self.client.post(f"/api/admin/rooms/{self.code}/status", json={"status": "closed"}).status_code, 200)
        summary = self.client.get(f"/api/admin/rooms/{self.code}/summary.json")
        self.assertEqual(summary.status_code, 200, summary.text)
        data = summary.json()
        self.assertEqual(data["room"]["condition"], "facilitator")
        self.assertIsNotNone(data["room"]["duration_seconds"])
        self.assertEqual(data["message_counts"]["C"], 1)
        self.assertEqual(data["message_counts"]["B"], 1)
        self.assertEqual(data["interventions"]["judge_calls"], 1)
        self.assertEqual(data["interventions"]["respond_decisions"], 1)
        self.assertEqual(data["interventions"]["delivered_responses"], 1)
        self.assertEqual(data["interventions"]["by_type"], {"point_out_tradeoff": 1})
        self.assertIn("B->C", data["turn_transitions"])
        self.assertIsNotNone(data["timing"]["seconds_to_final_answer"])
        self.assertEqual(len(data["initial_opinions"]), 2)
        self.assertIsNotNone(data["final_answer"])

    def test_intervention_gap_metric_groups_multi_sentence_ai_events(self):
        self.prepare_active()
        participant = db.fetch_one(
            "SELECT * FROM participants WHERE room_id = ? ORDER BY id LIMIT 1", (self.room_id,),
        )

        def participant_messages(count: int) -> None:
            for index in range(count):
                db.add_message(
                    self.room_id, "participant", participant["public_id"], f"Participant turn {index}.",
                    participant["id"],
                )

        participant_messages(2)
        first = self.insert_ai_event("completed", 201)
        db.add_message(self.room_id, "ai", "C", "First intervention, part one.", ai_event_id=first, sentence_index=0)
        db.add_message(self.room_id, "ai", "C", "First intervention, part two.", ai_event_id=first, sentence_index=1)
        participant_messages(3)
        second = self.insert_ai_event("completed", 202)
        db.add_message(self.room_id, "ai", "C", "Second intervention, part one.", ai_event_id=second, sentence_index=0)
        db.add_message(self.room_id, "ai", "C", "Second intervention, part two.", ai_event_id=second, sentence_index=1)
        participant_messages(4)
        third = self.insert_ai_event("completed", 203)
        db.add_message(self.room_id, "ai", "C", "Third intervention, part one.", ai_event_id=third, sentence_index=0)
        db.add_message(self.room_id, "ai", "C", "Third intervention, part two.", ai_event_id=third, sentence_index=1)
        participant_messages(1)
        fourth = self.insert_ai_event("completed", 204)
        db.add_message(self.room_id, "ai", "C", "Fourth intervention.", ai_event_id=fourth, sentence_index=0)

        summary = self.client.get(f"/api/admin/rooms/{self.code}/summary.json").json()
        self.assertEqual(summary["interventions"]["participant_messages_between_interventions"], [3, 4, 1])

    def test_simulation_read_endpoints_use_separate_database(self):
        sim_db.initialize(PROMPT_VERSION)
        connection = sqlite3.connect(sim_db.path)
        connection.execute("PRAGMA foreign_keys = OFF")
        for table in ("messages", "ai_web_searches", "ai_events", "participants", "rooms", "experiments"):
            connection.execute(f"DELETE FROM {table}")
        connection.commit()
        connection.close()
        experiment_id = sim_db.execute("INSERT INTO experiments (name, created_at) VALUES ('Sim', ?)", (utc_now(),))
        room_id = sim_db.execute(
            """INSERT INTO rooms (experiment_id, code, topic, condition, ai_mode, status, prompt_version,
            capacity, language, muca_warmup_messages, muca_cooldown_messages, muca_min_gap_messages,
            created_at, started_at, ended_at)
            VALUES (?, 'SIMEXP', 'Sim topic', 'facilitator', 'muca_ai', 'closed', ?, 2, 'ja', 2, 3, 0, ?, ?, ?)""",
            (experiment_id, PROMPT_VERSION, utc_now(), utc_now(), utc_now()),
        )
        sim_db.execute(
            "INSERT INTO participants (room_id, public_id, display_name, consented, joined_at) VALUES (?, 'A', 'Sim-Aki', 1, ?)",
            (room_id, utc_now()),
        )
        sim_db.add_message(room_id, "participant", "A", "A simulated message.", participant_id=None)
        sim_db.add_message(room_id, "ai", "C", "A simulated facilitation.", ai_event_id=None)

        listing = self.client.get("/api/admin/simulations")
        self.assertEqual(listing.status_code, 200, listing.text)
        body = listing.json()
        self.assertIn("running", body)
        codes = {row["code"] for row in body["simulations"]}
        self.assertIn("SIMEXP", codes)

        summary = self.client.get("/api/admin/simulations/SIMEXP/summary.json")
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertEqual(summary.json()["message_counts"], {"A": 1, "C": 1})

        export = self.client.get("/api/admin/simulations/SIMEXP/export.json")
        self.assertEqual(export.status_code, 200, export.text)
        self.assertEqual(export.json()["room"]["code"], "SIMEXP")

        # The simulation room must never leak into the real experiment room list.
        real_rooms = self.client.get("/api/admin/rooms").json()
        self.assertNotIn("SIMEXP", {room["code"] for room in real_rooms})

    def test_simulation_endpoints_require_admin(self):
        anonymous = TestClient(app)
        self.assertEqual(anonymous.get("/api/admin/simulations").status_code, 401)
        self.assertEqual(anonymous.get("/api/admin/simulations/SIMEXP/summary.json").status_code, 401)

    def test_japanese_room_freezes_japanese_prompts(self):
        created = self.client.post("/api/admin/rooms", json={
            "experiment_name": "Japanese pilot",
            "topic": "学園祭の模擬店を企画する",
            "condition": "facilitator",
            "ai_mode": "muca_ai",
            "language": "ja",
        })
        self.assertEqual(created.status_code, 200, created.text)
        room = created.json()
        self.assertEqual(room["language"], "ja")
        self.assertIn("日本語で応答してください", room["prompt_content"])
        self.assertIn("課題: 学園祭の模擬店を企画する", room["prompt_content"])
        self.assertNotIn("Always respond in English", room["prompt_content"])
        judge_prompt = build_intervention_judge_prompt("学園祭の模擬店を企画する", "ja")
        self.assertIn("介入判定器", judge_prompt)
        self.assertIn("stay_silent", judge_prompt)


class PairedExperimentTest(unittest.TestCase):
    CONSENT = {
        "purpose_understood": True,
        "procedure_understood": True,
        "ai_understood": True,
        "data_understood": True,
        "withdrawal_understood": True,
        "consented": True,
    }

    def setUp(self) -> None:
        self.context = TestClient(app)
        self.admin = self.context.__enter__()
        connection = sqlite3.connect(db.path)
        connection.execute("PRAGMA foreign_keys = OFF")
        for table in (
            "final_answer_confirmations", "final_answers", "group_questionnaire_responses",
            "initial_opinions", "post_opinions", "messages", "ai_web_searches", "ai_events", "sessions",
            "participants", "rooms", "group_participants", "experiment_groups", "experiments",
            "topic_research_briefs", "login_attempts",
        ):
            connection.execute(f"DELETE FROM {table}")
        connection.commit()
        connection.close()
        ai_log_hub.clear()
        login = self.admin.post(
            "/api/admin/login", json={"username": "researcher", "password": "secure-test-password"},
        )
        self.assertEqual(login.status_code, 200)
        for topic_id in ("J1", "J2"):
            source_ids = [f"{topic_id}-S1", f"{topic_id}-S2"]
            evidence = [
                {
                    "id": f"{topic_id}-E1",
                    "text": f"根拠となる事実1 for {topic_id}",
                    "source_ids": [source_ids[0]],
                    "context": "japan_practical",
                },
                {
                    "id": f"{topic_id}-E2",
                    "text": f"根拠となる事実2 for {topic_id}",
                    "source_ids": [source_ids[1]],
                    "context": "japan_practical",
                },
            ]
            db.execute(
                """INSERT INTO topic_research_briefs
                (topic_version, topic_id, language, status, model, search_query, brief_json,
                 sources_json, search_actions_json, raw_response_json, created_at, updated_at, completed_at)
                VALUES (?, ?, 'ja', 'ready', ?, ?, ?, ?, '[]', '{}', ?, ?, ?)""",
                (
                    TOPIC_VERSION, topic_id, "test-model", f"Search query for {topic_id}",
                    json.dumps({
                        "facts": [
                            {
                                "text": f"Fact {index} for {topic_id}",
                                "context": "japan_practical",
                                "evidence_ids": [evidence[(index - 1) % 2]["id"]],
                                "source_ids": [source_ids[(index - 1) % 2]],
                            }
                            for index in range(1, 5)
                        ],
                        "planning_considerations": ["Cost", "Schedule", "Participation"],
                        "evidence": evidence,
                    }),
                    json.dumps([
                        {
                            "id": source_ids[0], "title": "Source one",
                            "url": "https://example.com/one", "context": "japan_practical",
                        },
                        {
                            "id": source_ids[1], "title": "Source two",
                            "url": "https://example.com/two", "context": "japan_practical",
                        },
                    ]),
                    utc_now(), utc_now(), utc_now(),
                ),
            )
        self.participant_clients = {role: TestClient(app) for role in ("A", "B", "C")}

    def tearDown(self) -> None:
        for client in self.participant_clients.values():
            client.close()
        self.context.__exit__(None, None, None)

    def wait_for(self, callback, timeout: float = 2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            result = callback()
            if result:
                return result
            time.sleep(0.01)
        self.fail("Timed out waiting for paired-round background work.")

    def wait_until_started(self, room_id: int) -> dict:
        return self.wait_for(
            lambda: (
                current if (current := db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,)))
                and current.get("started_at") else None
            )
        )

    def create_group(
        self,
        ai_mode: str = "oz_ai",
        data_classification: str = "test",
    ) -> dict:
        response = self.admin.post(
            "/api/admin/groups",
            json={
                "experiment_name": "Paired study",
                "data_classification": data_classification,
                "ai_mode": ai_mode,
                "language": "ja",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def join_group(self, group: dict) -> None:
        cards = {card["role"]: card for card in group["invite_cards"]}
        for role, display_name in (("A", "Aki"), ("B", "Beni"), ("C", "Chika")):
            response = self.participant_clients[role].post(
                "/api/join",
                json={"invite_code": cards[role]["invite_code"], "display_name": display_name, **self.CONSENT},
            )
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(payload["participant"]["public_id"], role)
            self.assertNotIn("display_name", payload["participant"])
            self.assertNotIn("stable_id", payload["participant"])
            self.assertTrue(all(
                "display_name" not in participant
                for room in payload["rounds"]
                for participant in room["participants"]
            ))

    def submit_initials(self, room: dict, roles: tuple[str, ...]) -> None:
        for role in roles:
            response = self.participant_clients[role].post(
                f"/api/rooms/{room['code']}/initial-opinion",
                json={"content": f"Initial opinion from {role}."},
            )
            self.assertEqual(response.status_code, 200, response.text)

    def submit_posts(self, room: dict, roles: tuple[str, ...]) -> None:
        for role in roles:
            response = self.participant_clients[role].post(
                f"/api/rooms/{room['code']}/post-opinion",
                json={"content": f"Post opinion from {role}."},
            )
            self.assertEqual(response.status_code, 200, response.text)

    def test_counterbalance_cycles_and_fixed_topics(self):
        groups = [self.create_group("muca_ai") for _ in range(5)]
        self.assertEqual([group["counterbalance_cell"] for group in groups], ["G1", "G2", "G3", "G4", "G1"])
        expected = {
            "G1": [("J1", "human_only"), ("J2", "facilitator")],
            "G2": [("J1", "facilitator"), ("J2", "human_only")],
            "G3": [("J2", "human_only"), ("J1", "facilitator")],
            "G4": [("J2", "facilitator"), ("J1", "human_only")],
        }
        for group in groups[:4]:
            actual = [(room["topic_id"], room["condition"]) for room in group["rooms"]]
            self.assertEqual(actual, expected[group["counterbalance_cell"]])
            self.assertTrue(all(room["discussion_duration_seconds"] == 900 for room in group["rooms"]))
            self.assertTrue(all("15分で決めてください" in room["topic"] for room in group["rooms"]))
            self.assertTrue(all("自分たちで案を考えて1つに決める" in room["topic"] for room in group["rooms"]))
            self.assertTrue(all("理由も一緒に書いてください" in room["topic"] for room in group["rooms"]))
            self.assertEqual({card["role"] for card in group["invite_cards"]}, {"A", "B", "C"})

    def test_test_groups_do_not_shift_main_counterbalance(self):
        test_group = self.create_group("muca_ai", "test")
        first_main = self.create_group("muca_ai", "main")
        second_main = self.create_group("muca_ai", "main")
        self.assertEqual(test_group["counterbalance_cell"], "G1")
        self.assertEqual(first_main["counterbalance_cell"], "G1")
        self.assertEqual(second_main["counterbalance_cell"], "G2")
        self.assertEqual(test_group["data_classification"], "test")
        self.assertEqual(first_main["data_classification"], "main")

    def test_group_creation_requires_and_freezes_fixed_briefs(self):
        db.execute("DELETE FROM topic_research_briefs")
        rejected = self.admin.post(
            "/api/admin/groups", json={"experiment_name": "Immediate", "ai_mode": "muca_ai", "language": "ja"},
        )
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(
            [brief["status"] for brief in self.admin.get("/api/admin/topic-briefs").json()],
            ["missing", "missing"],
        )

        async def web_search(_query, **_kwargs):
            self.assertEqual(_kwargs["country"], "JP")
            self.assertEqual(_kwargs["timezone"], "Asia/Tokyo")
            return WebSearchResult(
                text="日本国内の実用情報です。",
                sources=[
                    {"title": "Source one", "url": "https://example.com/one"},
                    {"title": "Source two", "url": "https://example.com/two"},
                ],
                actions=[{"type": "search", "query": "fixed brief"}],
                raw_response={"output": []},
                latency_ms=1,
                evidence=[
                    {"text": "日本国内の実用情報です。", "urls": ["https://example.com/one"]},
                    {"text": "日本国内の運営条件です。", "urls": ["https://example.com/two"]},
                ],
            )

        async def normalize(_topic, _text, sources, evidence, **_kwargs):
            return {
                "facts": [
                    {
                        "text": "日本国内の実用情報です。",
                        "context": "japan_practical",
                        "evidence_ids": [evidence[0]["id"]],
                    },
                    {
                        "text": "日本国内の運営条件です。",
                        "context": "japan_practical",
                        "evidence_ids": [evidence[1]["id"]],
                    },
                    {
                        "text": "国内の実用情報を確認できます。",
                        "context": "japan_practical",
                        "evidence_ids": [evidence[0]["id"]],
                    },
                    {
                        "text": "国内の運営条件を確認できます。",
                        "context": "japan_practical",
                        "evidence_ids": [evidence[1]["id"]],
                    },
                ],
                "planning_considerations": ["Cost", "Schedule", "Participation"],
            }

        with patch.object(ai_provider, "web_search", web_search), patch.object(
            ai_provider, "normalize_research_brief", normalize,
        ):
            for topic_id in ("J1", "J2"):
                response = self.admin.post(f"/api/admin/topic-briefs/{topic_id}/prepare")
                self.assertEqual(response.status_code, 202, response.text)
            self.wait_for(lambda: all(
                brief["status"] == "ready"
                for brief in self.admin.get("/api/admin/topic-briefs").json()
            ))

        created = self.admin.post(
            "/api/admin/groups", json={"experiment_name": "Fixed", "ai_mode": "muca_ai", "language": "ja"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        rooms = created.json()["rooms"]
        self.assertTrue(all(room["research_brief_snapshot_json"] for room in rooms))
        ai_room = next(room for room in rooms if room["condition"] == "facilitator")
        self.assertIn("Frozen research brief", ai_room["prompt_content"])
        self.assertFalse(live_web_search_enabled(ai_room))
        self.assertEqual(
            [brief["status"] for brief in self.admin.get("/api/admin/topic-briefs").json()],
            ["locked", "locked"],
        )

    def test_c_questionnaire_opens_when_human_only_is_round_two_and_preserves_v4_groups(self):
        self.create_group("muca_ai")  # G1
        group = self.create_group("muca_ai")  # G2: AI first, human-only second
        human_room = next(room for room in group["rooms"] if room["condition"] == "human_only")
        self.assertEqual(human_room["round_number"], 2)
        self.join_group(group)
        db.execute(
            "UPDATE rooms SET status = 'closed', ended_at = ? WHERE id = ?",
            (utc_now(), human_room["id"]),
        )
        self.submit_posts(human_room, ("C",))

        continuation = self.participant_clients["C"].get("/api/participant/next-round?after_round=2")
        self.assertEqual(continuation.status_code, 200, continuation.text)
        self.assertTrue(continuation.json()["questionnaire_available"])
        self.assertEqual(self.participant_clients["C"].get("/api/participant/questionnaire").status_code, 200)

        db.execute(
            "UPDATE experiment_groups SET questionnaire_version = '2026-07-17.v4' WHERE id = ?",
            (group["id"],),
        )
        historical = self.participant_clients["C"].get("/api/participant/next-round?after_round=2")
        self.assertFalse(historical.json()["questionnaire_available"])
        self.assertEqual(self.participant_clients["C"].get("/api/participant/questionnaire").status_code, 403)

    def test_opening_messages_are_condition_specific_idempotent_and_not_interventions(self):
        human_group = self.create_group("muca_ai")
        human_room = human_group["rooms"][0]
        self.assertEqual(human_room["condition"], "human_only")
        self.join_group(human_group)
        self.submit_initials(human_room, ("A", "B", "C"))
        for _ in range(2):
            started = self.admin.post(
                f"/api/admin/rooms/{human_room['code']}/status", json={"status": "active"},
            )
            self.assertEqual(started.status_code, 200, started.text)
        self.wait_until_started(human_room["id"])
        human_messages = db.fetch_all(
            "SELECT sender_label, content FROM messages WHERE room_id = ? ORDER BY sequence",
            (human_room["id"],),
        )
        self.assertEqual([message["sender_label"] for message in human_messages], ["Moderator"])

        ai_group = self.create_group("muca_ai")
        ai_room = ai_group["rooms"][0]
        self.assertEqual(ai_room["condition"], "facilitator")
        self.join_group(ai_group)
        self.submit_initials(ai_room, ("A", "B"))
        for _ in range(2):
            started = self.admin.post(
                f"/api/admin/rooms/{ai_room['code']}/status", json={"status": "active"},
            )
            self.assertEqual(started.status_code, 200, started.text)
        self.wait_until_started(ai_room["id"])
        ai_messages = db.fetch_all(
            "SELECT sender_label, content FROM messages WHERE room_id = ? ORDER BY sequence",
            (ai_room["id"],),
        )
        self.assertEqual([message["sender_label"] for message in ai_messages], ["Moderator", "C"])
        self.assertEqual(
            ai_messages[1]["content"],
            "こんにちは。まずAさんとBさん、それぞれ簡単に挨拶をして、このテーマについて今考えている案を一つずつ教えてください。",
        )
        opening_events = db.fetch_all(
            "SELECT * FROM ai_events WHERE room_id = ? AND trigger_reason = 'room_opening'",
            (ai_room["id"],),
        )
        self.assertEqual(len(opening_events), 1)
        summary = self.admin.get(f"/api/admin/rooms/{ai_room['code']}/summary.json").json()
        self.assertEqual(summary["interventions"]["delivered_responses"], 0)
        self.assertEqual(summary["interventions"]["participant_messages_between_interventions"], [])
        exported = self.admin.get(f"/api/admin/groups/{ai_group['code']}/export.json").json()
        self.assertEqual(len(exported["research_briefs"]), 2)

    def test_ai_opening_uses_five_then_three_seconds_before_timer_starts(self):
        group = self.create_group("muca_ai")
        ai_room = next(room for room in group["rooms"] if room["condition"] == "facilitator")
        self.join_group(group)
        self.submit_initials(ai_room, ("A", "B"))
        scheduled_at = "2026-07-19T03:00:00+00:00"
        db.execute(
            """UPDATE rooms SET status = 'active', opening_scheduled_at = ?, started_at = NULL
            WHERE id = ?""",
            (scheduled_at, ai_room["id"]),
        )
        early = self.participant_clients["A"].post(
            f"/api/rooms/{ai_room['code']}/final-answer", json={"content": "Too early."},
        )
        self.assertEqual(early.status_code, 400)

        due_times: list[datetime] = []

        async def capture_due(moment):
            due_times.append(moment)

        fake_settings = Settings()
        object.__setattr__(fake_settings, "moderator_opening_delay_seconds", 5)
        object.__setattr__(fake_settings, "ai_opening_delay_seconds", 3)
        with patch("app.main.settings", fake_settings), patch("app.main._sleep_until", side_effect=capture_due):
            asyncio.run(run_room_opening(ai_room["id"]))

        scheduled = datetime.fromisoformat(scheduled_at)
        self.assertEqual([(moment - scheduled).total_seconds() for moment in due_times], [5, 8])
        room = db.fetch_one("SELECT * FROM rooms WHERE id = ?", (ai_room["id"],))
        self.assertIsNotNone(room["started_at"])
        messages = db.fetch_all(
            "SELECT sender_label FROM messages WHERE room_id = ? ORDER BY sequence", (ai_room["id"],),
        )
        self.assertEqual([message["sender_label"] for message in messages], ["Moderator", "C"])
        asyncio.run(run_room_opening(ai_room["id"]))
        self.assertEqual(
            len(db.fetch_all("SELECT * FROM messages WHERE room_id = ?", (ai_room["id"],))), 2,
        )

    def test_group_autosave_is_pretty_excel_safe_atomic_and_recovers_from_errors(self):
        group = self.create_group()
        status = group["export_status"]
        self.assertEqual(status["state"], "saved")
        directory = Path(status["directory"])
        full_path = directory / f"{group['code']}.json"
        summary_path = directory / f"{group['code']}.summary.json"
        csv_path = directory / f"{group['code']}.csv"
        self.assertTrue(full_path.exists())
        self.assertTrue(summary_path.exists())
        self.assertTrue(csv_path.exists())
        self.assertIn('\n  "group":', full_path.read_text(encoding="utf-8"))
        self.assertTrue(full_path.read_bytes().endswith(b"\n"))
        self.assertEqual(csv_path.read_bytes()[:3], b"\xef\xbb\xbf")

        self.join_group(group)
        saved = json.loads(full_path.read_text(encoding="utf-8"))
        self.assertEqual({person["display_name"] for person in saved["participants"]}, {"Aki", "Beni", "Chika"})

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: autosave_group(group["code"]), range(12)))
        self.assertEqual(json.loads(full_path.read_text(encoding="utf-8"))["group"]["code"], group["code"])
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            self.assertTrue(list(csv.DictReader(handle)) is not None)

        with patch("app.main.atomic_write", side_effect=OSError("disk full")):
            autosave_group(group["code"])
        self.assertEqual(group_export_status(group["code"])["state"], "error")
        autosave_group(group["code"])
        self.assertEqual(group_export_status(group["code"])["state"], "saved")
        for path in (full_path, summary_path, csv_path):
            path.unlink()
        autosave_all_groups()
        self.assertTrue(all(path.exists() for path in (full_path, summary_path, csv_path)))

    def test_paired_round_workflow_shared_answer_replies_and_questionnaire(self):
        group = self.create_group()
        round1, round2 = group["rooms"]
        cards = {card["role"]: card for card in group["invite_cards"]}

        rejected_consent = self.participant_clients["A"].post(
            "/api/join",
            json={"invite_code": cards["A"]["invite_code"], "display_name": "Aki", **self.CONSENT, "consented": False},
        )
        self.assertEqual(rejected_consent.status_code, 400)
        self.join_group(group)

        memberships = db.fetch_all(
            """SELECT p.public_id, p.room_id, p.group_participant_id, gp.stable_id
            FROM participants p JOIN group_participants gp ON gp.id = p.group_participant_id
            ORDER BY p.public_id, p.room_id"""
        )
        a_memberships = [row for row in memberships if row["public_id"] == "A"]
        self.assertEqual(len(a_memberships), 2)
        self.assertEqual(len({row["stable_id"] for row in a_memberships}), 1)
        self.assertEqual(len([row for row in memberships if row["public_id"] == "C"]), 1)

        self.submit_initials(round1, ("A", "B"))
        not_ready = self.admin.post(f"/api/admin/rooms/{round1['code']}/status", json={"status": "active"})
        self.assertEqual(not_ready.status_code, 400)
        self.assertIn("initial opinions", not_ready.text)
        self.submit_initials(round1, ("C",))
        self.assertEqual(
            self.admin.post(f"/api/admin/rooms/{round1['code']}/status", json={"status": "active"}).status_code,
            200,
        )
        self.wait_until_started(round1["id"])

        b_edit = self.participant_clients["B"].post(
            f"/api/rooms/{round1['code']}/final-answer", json={"content": "B should not edit."},
        )
        self.assertEqual(b_edit.status_code, 403)
        first_draft = self.participant_clients["A"].post(
            f"/api/rooms/{round1['code']}/final-answer",
            json={"content": "We choose a student-designed cafe because it fits the budget."},
        ).json()["final_answer"]
        self.assertEqual(first_draft["version"], 1)
        self.assertEqual(
            self.participant_clients["B"].post(
                f"/api/rooms/{round1['code']}/final-answer/confirm", json={"version": 1},
            ).status_code,
            200,
        )
        second_draft = self.participant_clients["A"].post(
            f"/api/rooms/{round1['code']}/final-answer",
            json={"content": "We choose a student-designed cafe at 400 yen because it fits the 20,000-yen budget."},
        ).json()["final_answer"]
        self.assertEqual(second_draft["version"], 2)
        self.assertEqual(second_draft["confirmations"], [])
        for role in ("B", "C"):
            confirmed = self.participant_clients[role].post(
                f"/api/rooms/{round1['code']}/final-answer/confirm", json={"version": 2},
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.text)
            participant_answer = confirmed.json()["final_answer"]
            self.assertEqual(set(participant_answer["recorder"]), {"public_id"})
            self.assertTrue(all(
                "display_name" not in confirmation and "stable_id" not in confirmation
                for confirmation in participant_answer["confirmations"]
            ))
        finalized = self.participant_clients["A"].post(
            f"/api/rooms/{round1['code']}/final-answer/finalize", json={"version": 2},
        )
        self.assertEqual(finalized.status_code, 200, finalized.text)
        self.assertEqual(finalized.json()["final_answer"]["status"], "finalized")

        with self.participant_clients["A"].websocket_connect(f"/ws/rooms/{round1['code']}") as socket:
            socket.send_json({"type": "message", "content": "A asks B for a view."})
            event = socket.receive_json()
            while event.get("type") != "message":
                event = socket.receive_json()
            a_sequence = event["message"]["sequence"]
        with self.participant_clients["B"].websocket_connect(f"/ws/rooms/{round1['code']}") as socket:
            socket.send_json({"type": "message", "content": "B replies to A.", "reply_to_sequence": a_sequence})
            event = socket.receive_json()
            while event.get("type") != "message":
                event = socket.receive_json()
        with self.participant_clients["C"].websocket_connect(f"/ws/rooms/{round1['code']}") as socket:
            socket.send_json({"type": "message", "content": "C offers a budget point."})
            event = socket.receive_json()
            while event.get("type") != "message":
                event = socket.receive_json()
            c_sequence = event["message"]["sequence"]
        with self.participant_clients["A"].websocket_connect(f"/ws/rooms/{round1['code']}") as socket:
            socket.send_json({"type": "message", "content": "A replies to C.", "reply_to_sequence": c_sequence})
            event = socket.receive_json()
            while event.get("type") != "message":
                event = socket.receive_json()

        db.execute(
            "UPDATE rooms SET started_at = ? WHERE code = ?",
            ((datetime.now(timezone.utc) - timedelta(seconds=1000)).isoformat(), round1["code"]),
        )
        self.assertEqual(
            self.admin.post(f"/api/admin/rooms/{round1['code']}/status", json={"status": "closed"}).status_code,
            200,
        )
        blocked_round2 = self.admin.post(f"/api/admin/rooms/{round2['code']}/status", json={"status": "active"})
        self.assertEqual(blocked_round2.status_code, 400)
        self.submit_posts(round1, ("A", "B", "C"))
        c_continuation = self.participant_clients["C"].get("/api/participant/next-round?after_round=1")
        self.assertEqual(c_continuation.status_code, 200, c_continuation.text)
        self.assertTrue(c_continuation.json()["questionnaire_available"])
        c_form = self.participant_clients["C"].get("/api/participant/questionnaire")
        self.assertEqual(c_form.status_code, 200, c_form.text)
        self.assertEqual(c_form.json()["response_scope"], "human_only")
        self.assertEqual(len(c_form.json()["blocks"]["human_only"]), 12)
        self.assertEqual(c_form.json()["blocks"]["ai"], [])
        self.assertIsNone(c_form.json()["preference"])
        c_human_answers = {item["id"]: 4 for item in c_form.json()["blocks"]["human_only"]}
        c_submitted = self.participant_clients["C"].post(
            "/api/participant/questionnaire",
            json={
                "human_answers": c_human_answers,
                "ai_answers": {},
                "facilitator_preference": None,
                "comment": "The human-only discussion felt balanced.",
            },
        )
        self.assertEqual(c_submitted.status_code, 200, c_submitted.text)
        self.assertEqual(c_submitted.json()["response"]["response_scope"], "human_only")
        self.submit_initials(round2, ("A", "B"))
        self.assertEqual(
            self.admin.post(f"/api/admin/rooms/{round2['code']}/status", json={"status": "active"}).status_code,
            200,
        )
        self.wait_until_started(round2["id"])

        ai_draft = self.participant_clients["A"].post(
            f"/api/rooms/{round2['code']}/final-answer",
            json={"content": "We choose an original welcome workshop because it meets the 30,000-yen condition."},
        ).json()["final_answer"]
        self.assertEqual(ai_draft["required_confirmations"], ["B"])
        self.participant_clients["B"].post(
            f"/api/rooms/{round2['code']}/final-answer/confirm", json={"version": ai_draft["version"]},
        )
        self.participant_clients["A"].post(
            f"/api/rooms/{round2['code']}/final-answer/finalize", json={"version": ai_draft["version"]},
        )
        self.admin.post(f"/api/admin/rooms/{round2['code']}/status", json={"status": "closed"})
        self.submit_posts(round2, ("A", "B"))

        form = self.participant_clients["A"].get("/api/participant/questionnaire")
        self.assertEqual(form.status_code, 200, form.text)
        blocks = form.json()["blocks"]
        self.assertEqual(len(blocks["human_only"]), 12)
        self.assertEqual(len(blocks["ai"]), 18)
        human_answers = {item["id"]: 5 for item in blocks["human_only"]}
        ai_answers = {item["id"]: 4 for item in blocks["ai"]}
        invalid = self.participant_clients["A"].post(
            "/api/participant/questionnaire",
            json={
                "human_answers": human_answers,
                "ai_answers": {**ai_answers, "q13_ai_elicitation": 6},
                "facilitator_preference": "ai",
                "comment": "Useful but sometimes early.",
            },
        )
        self.assertEqual(invalid.status_code, 400)
        submitted = self.participant_clients["A"].post(
            "/api/participant/questionnaire",
            json={
                "human_answers": human_answers, "ai_answers": ai_answers,
                "facilitator_preference": "ai", "comment": "Useful but sometimes early.",
            },
        )
        self.assertEqual(submitted.status_code, 200, submitted.text)
        self.assertEqual(len(human_answers) + len(ai_answers), 30)

        summary = self.admin.get(f"/api/admin/groups/{group['code']}/summary.json")
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertEqual(summary.json()["group"]["data_classification"], "test")
        first_summary = summary.json()["rounds"][0]
        self.assertGreaterEqual(first_summary["room"]["overtime_seconds"], 100)
        self.assertEqual(first_summary["explicit_reply_counts"]["A<->B"], 1)
        self.assertEqual(first_summary["explicit_reply_counts"]["A/B->C"], 1)
        exported = self.admin.get(f"/api/admin/groups/{group['code']}/export.json")
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertIn(b'\n  "group":', exported.content)
        self.assertTrue(exported.content.endswith(b"\n"))
        self.assertEqual(len(exported.json()["rounds"]), 2)
        questionnaire_responses = exported.json()["questionnaire_responses"]
        self.assertEqual(len(questionnaire_responses), 2)
        self.assertEqual({response["role"] for response in questionnaire_responses}, {"A", "C"})
        c_response = next(response for response in questionnaire_responses if response["role"] == "C")
        self.assertEqual(c_response["response_scope"], "human_only")
        self.assertEqual(c_response["likert_response_count"], 12)
        self.assertIsNone(c_response["facilitator_preference"])
        csv_export = self.admin.get(f"/api/admin/groups/{group['code']}/export.csv")
        self.assertEqual(csv_export.content[:3], b"\xef\xbb\xbf")
        self.assertIn("request_messages_json", csv_export.text)
        self.assertIn("generation_attempts_json", csv_export.text)
        self.assertIn("stable_id", csv_export.text)
        rows = list(csv.DictReader(io.StringIO(csv_export.content.decode("utf-8-sig"))))
        self.assertTrue(all(row["data_classification"] == "test" for row in rows))
        confirmations = [row for row in rows if row["record_type"] == "final_answer_confirmation"]
        self.assertEqual(len(confirmations), 3)
        self.assertEqual({row["role"] for row in confirmations}, {"B", "C"})
        questionnaire_rows = [row for row in rows if row["record_type"] == "questionnaire"]
        self.assertEqual(len(questionnaire_rows), 2)
        csv_c = next(row for row in questionnaire_rows if row["role"] == "C")
        self.assertEqual(csv_c["questionnaire_scope"], "human_only")
        self.assertEqual(csv_c["likert_response_count"], "12")
        self.assertEqual(csv_c["facilitator_preference"], "")
        archived = Path(group["export_status"]["directory"]) / f"{group['code']}.json"
        self.assertEqual(len(json.loads(archived.read_text(encoding="utf-8"))["questionnaire_responses"]), 2)

    def test_force_close_preserves_one_unconfirmed_draft(self):
        group = self.create_group()
        room = group["rooms"][0]
        self.join_group(group)
        self.submit_initials(room, ("A", "B", "C"))
        self.admin.post(f"/api/admin/rooms/{room['code']}/status", json={"status": "active"})
        self.wait_until_started(room["id"])
        self.participant_clients["A"].post(
            f"/api/rooms/{room['code']}/final-answer",
            json={"content": "A draft with reasons but without confirmations."},
        )
        warning = self.admin.post(f"/api/admin/rooms/{room['code']}/status", json={"status": "closed"})
        self.assertEqual(warning.status_code, 409)
        closed = self.admin.post(
            f"/api/admin/rooms/{room['code']}/status", json={"status": "closed", "force_close": True},
        )
        self.assertEqual(closed.status_code, 200, closed.text)
        exported = self.admin.get(f"/api/admin/groups/{group['code']}/export.json").json()
        answers = exported["rounds"][0]["final_answers"]
        self.assertEqual(len(answers), 1)
        self.assertEqual(answers[0]["status"], "draft_unconfirmed")


class ProviderAndMigrationTest(unittest.TestCase):
    def test_existing_groups_migrate_as_test_and_preserve_later_classification(self):
        path = os.path.join(tempfile.mkdtemp(), "classification-migration.db")
        with sqlite3.connect(path) as connection:
            connection.execute(
                "CREATE TABLE experiments (id INTEGER PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            connection.execute(
                """CREATE TABLE experiment_groups (
                id INTEGER PRIMARY KEY, experiment_id INTEGER NOT NULL, code TEXT NOT NULL UNIQUE,
                counterbalance_cell TEXT NOT NULL, ai_mode TEXT NOT NULL, language TEXT NOT NULL,
                questionnaire_version TEXT NOT NULL, created_at TEXT NOT NULL)"""
            )
            connection.execute(
                "INSERT INTO experiments VALUES (1, 'Japanese study', ?)", (utc_now(),),
            )
            connection.executemany(
                """INSERT INTO experiment_groups
                VALUES (?, 1, ?, ?, 'muca_ai', 'ja', 'legacy', ?)""",
                [
                    (1, "XG-LEGACY-A", "G4", utc_now()),
                    (2, "XG-LEGACY-B", "G1", utc_now()),
                ],
            )
        migrated = Database(path)
        migrated.initialize(PROMPT_VERSION)
        groups = migrated.fetch_all(
            "SELECT code, data_classification FROM experiment_groups ORDER BY code"
        )
        self.assertEqual(
            {group["code"]: group["data_classification"] for group in groups},
            {"XG-LEGACY-A": "test", "XG-LEGACY-B": "test"},
        )
        migrated.execute(
            "UPDATE experiment_groups SET data_classification = 'main' WHERE code = 'XG-LEGACY-B'"
        )
        migrated.initialize(PROMPT_VERSION)
        self.assertEqual(
            migrated.fetch_one(
                "SELECT data_classification FROM experiment_groups WHERE code = 'XG-LEGACY-B'"
            )["data_classification"],
            "main",
        )

    def test_questionnaire_migration_allows_c_without_cross_condition_preference(self):
        path = os.path.join(tempfile.mkdtemp(), "questionnaire-migration.db")
        with sqlite3.connect(path) as connection:
            connection.execute(
                """CREATE TABLE group_questionnaire_responses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_group_id INTEGER NOT NULL,
                group_participant_id INTEGER NOT NULL,
                questionnaire_version TEXT NOT NULL,
                human_answers_json TEXT NOT NULL,
                ai_answers_json TEXT NOT NULL,
                facilitator_preference TEXT NOT NULL CHECK(facilitator_preference IN ('none', 'human', 'ai')),
                comment TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(experiment_group_id, group_participant_id)
                )"""
            )
        migrated = Database(path)
        migrated.initialize(PROMPT_VERSION)
        with migrated.connection() as connection:
            columns = {
                row["name"]: row for row in connection.execute("PRAGMA table_info(group_questionnaire_responses)")
            }
        self.assertEqual(columns["facilitator_preference"]["notnull"], 0)

    def test_responses_api_uses_structured_outputs_and_fixed_settings(self):
        settings = Settings(openai_api_key="test", admin_username="user", admin_password="password")
        provider = AIProvider(settings)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                "dialogue_act": "opinion", "target_participants": ["group"],
                "reply_to_sequences": [1],
                "sentences": [{"text": "An English response.", "source_ids": []}],
            })}]}]
        }
        client = MagicMock()
        client.__aenter__.return_value = client
        client.post = AsyncMock(return_value=response)
        with patch("app.ai_provider.httpx.AsyncClient", return_value=client):
            result = asyncio.run(provider.complete("One instruction", [{"role": "user", "content": "#1 A: hello"}]))
        self.assertEqual(result.sentences[0].text, "An English response.")
        self.assertEqual(result.sentences[0].source_ids, [])
        url = client.post.call_args.args[0]
        payload = client.post.call_args.kwargs["json"]
        self.assertTrue(url.endswith("/responses"))
        self.assertEqual(payload["model"], "gpt-5.4-mini-2026-03-17")
        self.assertEqual(payload["reasoning"], {"effort": "low"})
        self.assertEqual(payload["text"]["verbosity"], "low")
        self.assertEqual(payload["text"]["format"]["type"], "json_schema")
        self.assertFalse(payload["store"])
        self.assertNotIn("temperature", payload)

    def test_web_search_uses_fixed_japan_payload_and_collects_citations(self):
        settings = Settings(openai_api_key="test", admin_username="user", admin_password="password")
        provider = AIProvider(settings)
        output_text = "Japanese planning context one.\nJapanese planning context two."
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "output": [
                {
                    "type": "web_search_call",
                    "action": {
                        "type": "search",
                        "query": "test query",
                        "sources": [
                            {"title": "Source one", "url": "https://example.com/one"},
                            {"title": "Source two", "url": "https://example.com/two"},
                        ],
                    },
                },
                {
                    "type": "message",
                    "content": [{
                        "type": "output_text",
                        "text": output_text,
                        "annotations": [
                            {
                                "type": "url_citation",
                                "start_index": 0,
                                "end_index": len("Japanese planning context one."),
                                "url": "https://example.com/one?utm_source=openai",
                                "title": "Source one",
                            },
                            {
                                "type": "url_citation",
                                "start_index": output_text.index("Japanese planning context two."),
                                "end_index": len(output_text),
                                "url": "https://example.com/two",
                                "title": "Source two",
                            },
                        ],
                    }],
                },
            ],
        }
        client = MagicMock()
        client.__aenter__.return_value = client
        client.post = AsyncMock(return_value=response)
        with patch("app.ai_provider.httpx.AsyncClient", return_value=client):
            result = asyncio.run(provider.web_search("test query"))
        self.assertEqual(len(result.sources), 2)
        self.assertEqual(result.sources[0]["url"], "https://example.com/one")
        self.assertEqual(len(result.evidence or []), 2)
        payload = client.post.call_args.kwargs["json"]
        self.assertEqual(payload["tools"][0]["type"], "web_search")
        self.assertEqual(payload["tools"][0]["search_context_size"], "medium")
        self.assertEqual(payload["tools"][0]["user_location"]["country"], "JP")
        self.assertEqual(payload["tool_choice"], "required")
        self.assertEqual(payload["include"], ["web_search_call.action.sources"])
        self.assertFalse(payload["store"])
        self.assertEqual(client.post.call_count, 1)

    def test_discussion_response_rejects_unknown_frozen_source_id(self):
        settings = Settings(openai_api_key="test", admin_username="user", admin_password="password")
        provider = AIProvider(settings)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                "dialogue_act": "opinion",
                "target_participants": ["group"],
                "reply_to_sequences": [1],
                "sentences": [{"text": "A sourced fact.", "source_ids": ["J1-S99"]}],
            })}]}],
        }
        client = MagicMock()
        client.__aenter__.return_value = client
        client.post = AsyncMock(return_value=response)
        with patch("app.ai_provider.httpx.AsyncClient", return_value=client):
            with self.assertRaises(StructuredOutputError):
                asyncio.run(provider.complete(
                    "Instruction", [{"role": "user", "content": "#1 A: hello"}],
                    allowed_source_ids={"J1-S1"},
                ))

    def test_live_web_response_requires_source_metadata_and_hides_citation_markers(self):
        provider = AIProvider(Settings(openai_api_key="test", admin_username="user", admin_password="password"))
        response = MagicMock()
        response.raise_for_status.return_value = None
        client = MagicMock()
        client.__aenter__.return_value = client
        client.post = AsyncMock(return_value=response)
        outputs = [
            {"text": "An unsupported factual claim.", "source_ids": []},
            {"text": "A supported claim [1].", "source_ids": ["E10-S1"]},
        ]
        with patch("app.ai_provider.httpx.AsyncClient", return_value=client):
            for sentence in outputs:
                response.json.return_value = {
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                        "dialogue_act": "opinion", "target_participants": ["group"],
                        "reply_to_sequences": [1], "sentences": [sentence],
                    })}]}],
                }
                with self.assertRaises(StructuredOutputError):
                    asyncio.run(provider.complete(
                        "Instruction", [{"role": "user", "content": "#1 A: hello"}],
                        allowed_source_ids={"E10-S1"}, require_source=True,
                    ))

    def test_fixed_brief_response_rejects_all_inline_source_metadata(self):
        provider = AIProvider(Settings(openai_api_key="test", admin_username="user", admin_password="password"))
        response = MagicMock()
        response.raise_for_status.return_value = None
        client = MagicMock()
        client.__aenter__.return_value = client
        client.post = AsyncMock(return_value=response)
        unsafe_texts = (
            "条件を確認してください。[J2-S7]",
            "条件を確認してください。 https://example.com/guide",
            "条件を確認してください。 出典: Example guide",
        )
        with patch("app.ai_provider.httpx.AsyncClient", return_value=client):
            for unsafe_text in unsafe_texts:
                response.json.return_value = {
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                        "dialogue_act": "opinion", "target_participants": ["group"],
                        "reply_to_sequences": [1],
                        "sentences": [{"text": unsafe_text, "source_ids": ["J2-S7"]}],
                    })}]}],
                }
                with self.assertRaises(StructuredOutputError):
                    asyncio.run(provider.complete(
                        "Instruction", [{"role": "user", "content": "#1 A: hello"}],
                        allowed_source_ids={"J2-S7"}, require_source=False,
                    ))
        self.assertEqual(
            sanitize_participant_ai_text(
                "条件を確認してください。[J2-S7] https://example.com/guide 出典: Example guide",
            ),
            "条件を確認してください。",
        )

    def test_intervention_judge_uses_structured_outputs_and_512_tokens(self):
        settings = Settings(openai_api_key="test", admin_username="user", admin_password="password")
        provider = AIProvider(settings)
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                "decision": "respond",
                "intervention_type": "point_out_tradeoff",
                "target_participants": ["group"],
                "reply_to_sequences": [1],
                "reason": "The group needs to compare options.",
            })}]}]
        }
        client = MagicMock()
        client.__aenter__.return_value = client
        client.post = AsyncMock(return_value=response)
        with patch("app.ai_provider.httpx.AsyncClient", return_value=client):
            result = asyncio.run(provider.judge_intervention(
                "Judge instruction", [{"role": "user", "content": "#1 A: hello"}], max_output_tokens=512,
            ))
        self.assertEqual(result.decision, "respond")
        self.assertEqual(result.intervention_type, "point_out_tradeoff")
        payload = client.post.call_args.kwargs["json"]
        self.assertEqual(payload["max_output_tokens"], 512)
        self.assertEqual(payload["text"]["format"]["name"], "intervention_judge")
        self.assertEqual(payload["text"]["format"]["schema"]["properties"]["decision"]["enum"], ["stay_silent", "respond"])

    def test_new_prompt_version_preserves_historical_room_and_snapshot(self):
        path = os.path.join(tempfile.mkdtemp(), "migration.db")
        migration_db = Database(path)
        migration_db.initialize()
        experiment_id = migration_db.execute("INSERT INTO experiments (name, created_at) VALUES (?, ?)", ("Old", utc_now()))
        old_snapshot = "Old frozen prompt"
        room_id = migration_db.execute(
            """INSERT INTO rooms (experiment_id, code, topic, condition, status, prompt_version,
            prompt_content, discussion_duration_seconds, created_at)
            VALUES (?, 'OLD001', 'Old topic', 'facilitator', 'active', 'old', ?, 600, ?)""",
            (experiment_id, old_snapshot, utc_now()),
        )
        migration_db.initialize(PROMPT_VERSION)
        room = migration_db.fetch_one("SELECT * FROM rooms WHERE id = ?", (room_id,))
        self.assertEqual(room["status"], "active")
        self.assertIsNone(room["ended_at"])
        self.assertEqual(room["ai_mode"], "oz_ai")
        self.assertEqual(room["prompt_content"], old_snapshot)
        self.assertEqual(room["discussion_duration_seconds"], 600)

    def test_condition_snapshot_is_goal_oriented_facilitator_prompt(self):
        facilitator = build_room_prompt_snapshot("facilitator", "A topic")
        self.assertIn("Task: A topic", facilitator)
        self.assertIn("peer facilitator", facilitator)
        self.assertIn("goal-oriented", facilitator)
        self.assertIn("Always respond in English", facilitator)
        self.assertIn("evaluate it independently", facilitator)
        self.assertIn("Never put a URL", facilitator)
        self.assertLess(len(facilitator), 2200)


if __name__ == "__main__":
    unittest.main()
