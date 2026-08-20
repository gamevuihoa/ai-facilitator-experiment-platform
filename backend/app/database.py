import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prompt_versions_applied (
    prompt_version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS experiments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS experiment_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id INTEGER NOT NULL REFERENCES experiments(id),
    code TEXT NOT NULL UNIQUE,
    counterbalance_cell TEXT NOT NULL CHECK(counterbalance_cell IN ('G1', 'G2', 'G3', 'G4')),
    data_classification TEXT NOT NULL DEFAULT 'test' CHECK(data_classification IN ('test', 'main')),
    ai_mode TEXT NOT NULL CHECK(ai_mode IN ('oz_ai', 'muca_ai')),
    language TEXT NOT NULL DEFAULT 'ja',
    questionnaire_version TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS group_participants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_group_id INTEGER NOT NULL REFERENCES experiment_groups(id),
    stable_id TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK(role IN ('A', 'B', 'C')),
    invite_code TEXT NOT NULL UNIQUE,
    invite_order INTEGER NOT NULL DEFAULT 0,
    display_name TEXT,
    consent_version TEXT,
    consented_at TEXT,
    joined_at TEXT,
    UNIQUE(experiment_group_id, role)
);
CREATE TABLE IF NOT EXISTS topic_research_briefs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_version TEXT NOT NULL,
    topic_id TEXT NOT NULL CHECK(topic_id IN ('J1', 'J2')),
    language TEXT NOT NULL DEFAULT 'ja',
    status TEXT NOT NULL CHECK(status IN ('preparing', 'ready', 'error')),
    model TEXT NOT NULL,
    search_query TEXT NOT NULL,
    brief_json TEXT,
    sources_json TEXT,
    search_actions_json TEXT,
    raw_response_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    locked_at TEXT,
    UNIQUE(topic_version, topic_id)
);
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id INTEGER NOT NULL REFERENCES experiments(id),
    experiment_group_id INTEGER REFERENCES experiment_groups(id),
    round_number INTEGER CHECK(round_number IN (1, 2)),
    code TEXT NOT NULL UNIQUE,
    topic_id TEXT,
    topic_version TEXT,
    topic TEXT NOT NULL,
    condition TEXT NOT NULL CHECK(condition IN ('facilitator', 'human_only', 'passive')),
    ai_mode TEXT NOT NULL DEFAULT 'oz_ai' CHECK(ai_mode IN ('oz_ai', 'muca_ai', 'none')),
    status TEXT NOT NULL DEFAULT 'waiting' CHECK(status IN ('waiting', 'active', 'closed')),
    prompt_version TEXT NOT NULL,
    prompt_content TEXT,
    research_brief_id INTEGER REFERENCES topic_research_briefs(id),
    research_brief_snapshot_json TEXT,
    model TEXT,
    temperature REAL,
    max_tokens INTEGER,
    reasoning_effort TEXT,
    max_output_tokens INTEGER,
    capacity INTEGER NOT NULL DEFAULT 2,
    language TEXT NOT NULL DEFAULT 'en',
    discussion_duration_seconds INTEGER NOT NULL DEFAULT 900,
    muca_warmup_messages INTEGER,
    muca_cooldown_messages INTEGER,
    muca_min_gap_messages INTEGER,
    created_at TEXT NOT NULL,
    opening_scheduled_at TEXT,
    started_at TEXT,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS participants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    group_participant_id INTEGER REFERENCES group_participants(id),
    public_id TEXT NOT NULL CHECK(public_id IN ('A', 'B', 'C')),
    display_name TEXT NOT NULL,
    consented INTEGER NOT NULL,
    joined_at TEXT NOT NULL,
    UNIQUE(room_id, public_id)
);
CREATE TABLE IF NOT EXISTS ai_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    trigger_reason TEXT NOT NULL,
    ai_mode TEXT,
    prompt_version TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    temperature REAL NOT NULL,
    max_tokens INTEGER NOT NULL,
    request_messages_json TEXT NOT NULL,
    response_text TEXT,
    response_json TEXT,
    status TEXT NOT NULL DEFAULT 'completed',
    trigger_message_id INTEGER REFERENCES messages(id),
    trigger_sequence INTEGER,
    responded_through_sequence INTEGER,
    target_participants_json TEXT,
    reply_to_sequences_json TEXT,
    dialogue_act TEXT,
    intervention_decision TEXT,
    intervention_type TEXT,
    intervention_reason TEXT,
    judge_response_json TEXT,
    superseded_by_event_id INTEGER REFERENCES ai_events(id),
    reasoning_effort TEXT,
    max_output_tokens INTEGER,
    approved_at TEXT,
    discarded_at TEXT,
    stale_at TEXT,
    latency_ms INTEGER,
    error TEXT,
    generation_attempts_json TEXT,
    citations_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_web_searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ai_event_id INTEGER NOT NULL REFERENCES ai_events(id),
    attempt INTEGER NOT NULL CHECK(attempt IN (1, 2)),
    query TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('searching', 'completed', 'error')),
    response_text TEXT,
    actions_json TEXT,
    sources_json TEXT,
    raw_response_json TEXT,
    latency_ms INTEGER,
    error TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE(ai_event_id, attempt)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    participant_id INTEGER REFERENCES participants(id),
    sender_type TEXT NOT NULL CHECK(sender_type IN ('participant', 'ai', 'system')),
    sender_label TEXT NOT NULL,
    content TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    ai_event_id INTEGER REFERENCES ai_events(id),
    reply_to_sequences_json TEXT,
    target_participants_json TEXT,
    sentence_index INTEGER,
    citations_json TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(room_id, sequence)
);
CREATE TABLE IF NOT EXISTS final_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL UNIQUE REFERENCES rooms(id),
    recorder_participant_id INTEGER NOT NULL REFERENCES participants(id),
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft', 'finalized')),
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finalized_at TEXT
);
CREATE TABLE IF NOT EXISTS final_answer_confirmations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    participant_id INTEGER NOT NULL REFERENCES participants(id),
    answer_version INTEGER NOT NULL,
    confirmed_at TEXT NOT NULL,
    UNIQUE(room_id, participant_id)
);
CREATE TABLE IF NOT EXISTS initial_opinions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    participant_id INTEGER NOT NULL REFERENCES participants(id),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(room_id, participant_id)
);
CREATE TABLE IF NOT EXISTS post_opinions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    participant_id INTEGER NOT NULL REFERENCES participants(id),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(room_id, participant_id)
);
CREATE TABLE IF NOT EXISTS group_questionnaire_responses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_group_id INTEGER NOT NULL REFERENCES experiment_groups(id),
    group_participant_id INTEGER NOT NULL REFERENCES group_participants(id),
    questionnaire_version TEXT NOT NULL,
    human_answers_json TEXT NOT NULL,
    ai_answers_json TEXT NOT NULL,
    facilitator_preference TEXT CHECK(facilitator_preference IN ('none', 'human', 'ai')),
    comment TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(experiment_group_id, group_participant_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('admin', 'participant')),
    participant_id INTEGER REFERENCES participants(id),
    group_participant_id INTEGER REFERENCES group_participants(id),
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    created_at TEXT NOT NULL,
    CHECK(
        (kind = 'admin' AND participant_id IS NULL AND group_participant_id IS NULL)
        OR (kind = 'participant' AND (participant_id IS NOT NULL OR group_participant_id IS NOT NULL))
    )
);
CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_address TEXT NOT NULL,
    attempted_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_participants_room_display_name_nocase
ON participants(room_id, display_name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_group_participants_invite ON group_participants(invite_code);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_events_one_published_trigger
ON ai_events(room_id, trigger_sequence)
WHERE trigger_sequence IS NOT NULL
AND status IN ('judge_generating', 'web_searching', 'web_search_error',
               'auto_generating', 'judge_stay_silent', 'sending',
               'completed', 'interrupted_delivery');
CREATE INDEX IF NOT EXISTS idx_ai_web_searches_event ON ai_web_searches(ai_event_id, attempt);
CREATE INDEX IF NOT EXISTS idx_messages_room_sequence ON messages(room_id, sequence);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_events_room_opening
ON ai_events(room_id, trigger_reason) WHERE trigger_reason = 'room_opening';
CREATE INDEX IF NOT EXISTS idx_sessions_hash_active ON sessions(token_hash, expires_at, revoked_at);
CREATE INDEX IF NOT EXISTS idx_login_attempts_ip_time ON login_attempts(ip_address, attempted_at);
CREATE TRIGGER IF NOT EXISTS participants_room_limit
BEFORE INSERT ON participants
WHEN (SELECT COUNT(*) FROM participants WHERE room_id = NEW.room_id) >=
     (SELECT capacity FROM rooms WHERE id = NEW.room_id)
BEGIN
    SELECT RAISE(ABORT, 'room_full');
END;
"""


class DatabaseSnapshot:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def fetch_one(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row = self.connection.execute(query, params).fetchone()
        return dict(row) if row else None

    def fetch_all(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute(query, params).fetchall()]


class Database:
    def __init__(self, path: str):
        self.path = path
        self._write_lock = threading.Lock()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    @contextmanager
    def snapshot(self) -> Iterator["DatabaseSnapshot"]:
        with self.connection() as connection:
            connection.execute("BEGIN")
            yield DatabaseSnapshot(connection)

    def initialize(self, current_prompt_version: str | None = None) -> None:
        with self._write_lock, self.connection() as connection:
            connection.executescript(SCHEMA)
            self._migrate_columns(connection, "rooms", {
                "experiment_group_id": "INTEGER REFERENCES experiment_groups(id)",
                "round_number": "INTEGER",
                "topic_id": "TEXT",
                "topic_version": "TEXT",
                "ai_mode": "TEXT NOT NULL DEFAULT 'oz_ai'",
                "prompt_content": "TEXT",
                "research_brief_id": "INTEGER REFERENCES topic_research_briefs(id)",
                "research_brief_snapshot_json": "TEXT",
                "model": "TEXT",
                "temperature": "REAL",
                "max_tokens": "INTEGER",
                "reasoning_effort": "TEXT",
                "max_output_tokens": "INTEGER",
                "capacity": "INTEGER NOT NULL DEFAULT 2",
                "language": "TEXT NOT NULL DEFAULT 'en'",
                "discussion_duration_seconds": "INTEGER NOT NULL DEFAULT 900",
                "muca_warmup_messages": "INTEGER",
                "muca_cooldown_messages": "INTEGER",
                "muca_min_gap_messages": "INTEGER",
                "opening_scheduled_at": "TEXT",
            })
            self._migrate_columns(connection, "participants", {
                "group_participant_id": "INTEGER REFERENCES group_participants(id)",
            })
            self._migrate_columns(connection, "group_participants", {
                "invite_order": "INTEGER NOT NULL DEFAULT 0",
            })
            self._migrate_columns(connection, "experiment_groups", {
                "data_classification": "TEXT NOT NULL DEFAULT 'test' CHECK(data_classification IN ('test', 'main'))",
            })
            if not connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 2"
            ).fetchone():
                connection.execute(
                    "UPDATE experiment_groups SET data_classification = 'test'"
                )
                connection.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (2, ?)",
                    (utc_now(),),
                )
            self._migrate_columns(connection, "messages", {
                "ai_event_id": "INTEGER REFERENCES ai_events(id)",
                "reply_to_sequences_json": "TEXT",
                "target_participants_json": "TEXT",
                "sentence_index": "INTEGER",
                "citations_json": "TEXT",
            })
            self._migrate_columns(connection, "ai_events", {
                "ai_mode": "TEXT",
                "response_json": "TEXT",
                "status": "TEXT NOT NULL DEFAULT 'completed'",
                "trigger_message_id": "INTEGER REFERENCES messages(id)",
                "trigger_sequence": "INTEGER",
                "responded_through_sequence": "INTEGER",
                "target_participants_json": "TEXT",
                "reply_to_sequences_json": "TEXT",
                "dialogue_act": "TEXT",
                "intervention_decision": "TEXT",
                "intervention_type": "TEXT",
                "intervention_reason": "TEXT",
                "judge_response_json": "TEXT",
                "superseded_by_event_id": "INTEGER REFERENCES ai_events(id)",
                "reasoning_effort": "TEXT",
                "max_output_tokens": "INTEGER",
                "approved_at": "TEXT",
                "discarded_at": "TEXT",
                "stale_at": "TEXT",
                "generation_attempts_json": "TEXT",
                "citations_json": "TEXT",
            })
            self._migrate_columns(connection, "sessions", {
                "group_participant_id": "INTEGER REFERENCES group_participants(id)",
            })
            self._upgrade_check_constraints(connection)
            self._upgrade_questionnaire_preferences(connection)
            self._upgrade_shared_final_answers(connection)
            connection.execute(
                """UPDATE topic_research_briefs
                SET status = 'error', error = 'Preparation was interrupted by a backend restart.',
                    updated_at = ?
                WHERE status = 'preparing'""",
                (utc_now(),),
            )
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_hash TEXT NOT NULL UNIQUE,
                    kind TEXT NOT NULL CHECK(kind IN ('admin', 'participant')),
                    participant_id INTEGER REFERENCES participants(id),
                    group_participant_id INTEGER REFERENCES group_participants(id),
                    expires_at TEXT NOT NULL,
                    revoked_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS login_attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ip_address TEXT NOT NULL,
                    attempted_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_participants_room_display_name_nocase
                ON participants(room_id, display_name COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_rooms_experiment_group
                ON rooms(experiment_group_id, round_number);
                CREATE INDEX IF NOT EXISTS idx_group_participants_invite
                ON group_participants(invite_code);
                DROP INDEX IF EXISTS idx_ai_events_room_trigger_sequence;
                DROP INDEX IF EXISTS idx_ai_events_one_published_trigger;
                CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_events_one_published_trigger
                ON ai_events(room_id, trigger_sequence)
                WHERE trigger_sequence IS NOT NULL
                AND status IN ('judge_generating', 'web_searching', 'web_search_error',
                               'auto_generating', 'judge_stay_silent', 'sending',
                               'completed', 'interrupted_delivery');
                CREATE INDEX IF NOT EXISTS idx_ai_web_searches_event
                ON ai_web_searches(ai_event_id, attempt);
                CREATE INDEX IF NOT EXISTS idx_messages_room_sequence ON messages(room_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_sessions_hash_active ON sessions(token_hash, expires_at, revoked_at);
                CREATE INDEX IF NOT EXISTS idx_login_attempts_ip_time ON login_attempts(ip_address, attempted_at);
                DROP TRIGGER IF EXISTS participants_room_limit;
                CREATE TRIGGER IF NOT EXISTS participants_room_limit
                BEFORE INSERT ON participants
                WHEN (SELECT COUNT(*) FROM participants WHERE room_id = NEW.room_id) >=
                     (SELECT capacity FROM rooms WHERE id = NEW.room_id)
                BEGIN
                    SELECT RAISE(ABORT, 'room_full');
                END;
                """
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (1, ?)",
                (utc_now(),),
            )
            if current_prompt_version and not connection.execute(
                "SELECT 1 FROM prompt_versions_applied WHERE prompt_version = ?",
                (current_prompt_version,),
            ).fetchone():
                connection.execute(
                    "INSERT INTO prompt_versions_applied (prompt_version, applied_at) VALUES (?, ?)",
                    (current_prompt_version, utc_now()),
                )

    def _migrate_columns(self, connection: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
        existing = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
        for name, definition in columns.items():
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def _table_sql(self, connection: sqlite3.Connection, table: str) -> str:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        return row["sql"] if row and row["sql"] else ""

    def _rebuild_table(self, connection: sqlite3.Connection, table: str, create_sql: str) -> None:
        """Recreate a table with new CHECK constraints, preserving shared columns.

        SQLite cannot ALTER a CHECK constraint, so the table is rebuilt with
        foreign keys temporarily disabled. Child tables reference the parent by
        name, so dropping and renaming keeps their foreign keys valid.
        """
        temp = f"{table}_rebuild"
        connection.commit()
        connection.execute("PRAGMA foreign_keys = OFF")
        try:
            old_columns = [row["name"] for row in connection.execute(f"PRAGMA table_info({table})")]
            connection.execute(f"DROP TABLE IF EXISTS {temp}")
            connection.execute(create_sql.replace(f"CREATE TABLE IF NOT EXISTS {table} ", f"CREATE TABLE {temp} ", 1))
            new_columns = [row["name"] for row in connection.execute(f"PRAGMA table_info({temp})")]
            shared = ", ".join(column for column in old_columns if column in new_columns)
            connection.execute(f"INSERT INTO {temp} ({shared}) SELECT {shared} FROM {table}")
            connection.execute(f"DROP TABLE {table}")
            connection.execute(f"ALTER TABLE {temp} RENAME TO {table}")
            connection.commit()
        finally:
            connection.execute("PRAGMA foreign_keys = ON")

    def _upgrade_check_constraints(self, connection: sqlite3.Connection) -> None:
        rooms_sql = self._table_sql(connection, "rooms")
        participants_sql = self._table_sql(connection, "participants")
        needs_rooms = bool(rooms_sql) and "human_only" not in rooms_sql
        needs_participants = bool(participants_sql) and "'C'" not in participants_sql
        if not needs_rooms and not needs_participants:
            return
        # The participants trigger references both tables; drop it so table
        # drops/renames can re-parse the schema. It is recreated right after
        # this migration by the executescript in initialize().
        connection.execute("DROP TRIGGER IF EXISTS participants_room_limit")
        if needs_rooms:
            self._rebuild_table(connection, "rooms", self._schema_table_sql("rooms"))
        if needs_participants:
            self._rebuild_table(connection, "participants", self._schema_table_sql("participants"))

    def _upgrade_questionnaire_preferences(self, connection: sqlite3.Connection) -> None:
        table_sql = self._table_sql(connection, "group_questionnaire_responses")
        if not table_sql or "FACILITATOR_PREFERENCE TEXT NOT NULL" not in table_sql.upper():
            return
        self._rebuild_table(
            connection,
            "group_questionnaire_responses",
            self._schema_table_sql("group_questionnaire_responses"),
        )

    def _upgrade_shared_final_answers(self, connection: sqlite3.Connection) -> None:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(final_answers)")}
        if not columns or "recorder_participant_id" in columns:
            return
        connection.commit()
        connection.execute("PRAGMA foreign_keys = OFF")
        try:
            connection.execute("ALTER TABLE final_answers RENAME TO final_answers_legacy")
            connection.execute(self._schema_table_sql("final_answers"))
            connection.execute(
                """INSERT INTO final_answers
                (room_id, recorder_participant_id, content, status, version, created_at, updated_at)
                SELECT legacy.room_id, legacy.participant_id, legacy.content, 'draft', 1,
                       legacy.created_at, legacy.updated_at
                FROM final_answers_legacy legacy
                WHERE legacy.id = (
                    SELECT MAX(latest.id) FROM final_answers_legacy latest
                    WHERE latest.room_id = legacy.room_id
                )"""
            )
            connection.execute("DROP TABLE final_answers_legacy")
            connection.commit()
        finally:
            connection.execute("PRAGMA foreign_keys = ON")

    def _schema_table_sql(self, table: str) -> str:
        marker = f"CREATE TABLE IF NOT EXISTS {table} ("
        start = SCHEMA.index(marker)
        end = SCHEMA.index(");", start)
        return SCHEMA[start:end + 2]

    def fetch_one(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self.connection() as connection:
            row = connection.execute(query, params).fetchone()
            return dict(row) if row else None

    def fetch_all(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.connection() as connection:
            return [dict(row) for row in connection.execute(query, params).fetchall()]

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> int:
        with self._write_lock, self.connection() as connection:
            cursor = connection.execute(query, params)
            return int(cursor.lastrowid)

    def begin_topic_brief(
        self,
        topic_version: str,
        topic_id: str,
        language: str,
        model: str,
        search_query: str,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM topic_research_briefs WHERE topic_version = ? AND topic_id = ?",
                (topic_version, topic_id),
            ).fetchone()
            if existing and existing["locked_at"]:
                raise ValueError("This topic brief is locked by existing experiment groups.")
            if existing and existing["status"] == "preparing":
                raise ValueError("This topic brief is already being prepared.")
            if existing:
                connection.execute(
                    """UPDATE topic_research_briefs SET status = 'preparing', language = ?, model = ?,
                    search_query = ?, brief_json = NULL, sources_json = NULL,
                    search_actions_json = NULL, raw_response_json = NULL, error = NULL,
                    updated_at = ?, completed_at = NULL WHERE id = ?""",
                    (language, model, search_query, now, existing["id"]),
                )
                brief_id = int(existing["id"])
            else:
                brief_id = int(connection.execute(
                    """INSERT INTO topic_research_briefs
                    (topic_version, topic_id, language, status, model, search_query,
                     created_at, updated_at) VALUES (?, ?, ?, 'preparing', ?, ?, ?, ?)""",
                    (topic_version, topic_id, language, model, search_query, now, now),
                ).lastrowid)
            return dict(connection.execute(
                "SELECT * FROM topic_research_briefs WHERE id = ?", (brief_id,),
            ).fetchone())

    def finish_topic_brief(
        self,
        brief_id: int,
        *,
        brief_json: str,
        sources_json: str,
        search_actions_json: str,
        raw_response_json: str,
    ) -> None:
        now = utc_now()
        self.execute(
            """UPDATE topic_research_briefs SET status = 'ready', brief_json = ?, sources_json = ?,
            search_actions_json = ?, raw_response_json = ?, error = NULL, updated_at = ?,
            completed_at = ? WHERE id = ? AND status = 'preparing' AND locked_at IS NULL""",
            (
                brief_json, sources_json, search_actions_json, raw_response_json,
                now, now, brief_id,
            ),
        )

    def fail_topic_brief(self, brief_id: int, error: str) -> None:
        self.execute(
            """UPDATE topic_research_briefs SET status = 'error', error = ?, updated_at = ?
            WHERE id = ? AND status = 'preparing' AND locked_at IS NULL""",
            (error[:1000], utc_now(), brief_id),
        )

    def create_experiment_group(
        self,
        experiment_name: str,
        group_code: str,
        counterbalance_cell: str,
        data_classification: str,
        ai_mode: str,
        language: str,
        questionnaire_version: str,
        invite_rows: list[tuple[str, str, str]],
        room_rows: list[dict[str, Any]],
    ) -> int:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            brief_ids = {
                int(room["research_brief_id"])
                for room in room_rows
                if room.get("research_brief_id") is not None
            }
            if brief_ids:
                placeholders = ",".join("?" for _ in brief_ids)
                briefs = connection.execute(
                    f"SELECT id, status FROM topic_research_briefs WHERE id IN ({placeholders})",
                    tuple(sorted(brief_ids)),
                ).fetchall()
                if len(briefs) != len(brief_ids) or any(row["status"] != "ready" for row in briefs):
                    raise ValueError("All current topic research briefs must be ready before creating a group.")
                connection.execute(
                    f"UPDATE topic_research_briefs SET locked_at = COALESCE(locked_at, ?) WHERE id IN ({placeholders})",
                    (now, *sorted(brief_ids)),
                )
            experiment_id = connection.execute(
                "INSERT INTO experiments (name, created_at) VALUES (?, ?)",
                (experiment_name, now),
            ).lastrowid
            group_id = connection.execute(
                """INSERT INTO experiment_groups
                (experiment_id, code, counterbalance_cell, data_classification, ai_mode, language,
                 questionnaire_version, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    experiment_id, group_code, counterbalance_cell, data_classification, ai_mode,
                    language, questionnaire_version, now,
                ),
            ).lastrowid
            for invite_order, (role, stable_id, invite_code) in enumerate(invite_rows):
                connection.execute(
                    """INSERT INTO group_participants
                    (experiment_group_id, stable_id, role, invite_code, invite_order)
                    VALUES (?, ?, ?, ?, ?)""",
                    (group_id, stable_id, role, invite_code, invite_order),
                )
            for room in room_rows:
                connection.execute(
                    """INSERT INTO rooms
                    (experiment_id, experiment_group_id, round_number, code, topic_id, topic_version, topic,
                     condition, ai_mode, prompt_version, prompt_content, model,
                     research_brief_id, research_brief_snapshot_json,
                     reasoning_effort, max_output_tokens, capacity, language,
                     discussion_duration_seconds, muca_warmup_messages,
                     muca_cooldown_messages, muca_min_gap_messages, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        experiment_id, group_id, room["round_number"], room["code"],
                        room["topic_id"], room.get("topic_version"), room["topic"], room["condition"], room["ai_mode"],
                        room["prompt_version"], room.get("prompt_content"), room.get("model"),
                        room.get("research_brief_id"), room.get("research_brief_snapshot_json"),
                        room.get("reasoning_effort"), room.get("max_output_tokens"),
                        room["capacity"], language, room["discussion_duration_seconds"],
                        room.get("muca_warmup_messages"), room.get("muca_cooldown_messages"),
                        room.get("muca_min_gap_messages"), now,
                    ),
                )
            return int(group_id)

    def create_session(
        self,
        token_hash: str,
        kind: str,
        expires_at: str,
        participant_id: int | None = None,
        group_participant_id: int | None = None,
    ) -> None:
        self.execute(
            """INSERT INTO sessions
            (token_hash, kind, participant_id, group_participant_id, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (token_hash, kind, participant_id, group_participant_id, expires_at, utc_now()),
        )

    def session_subject(self, token_hash: str, kind: str) -> dict[str, Any] | None:
        if kind == "admin":
            return self.fetch_one(
                """SELECT id, kind, expires_at FROM sessions
                WHERE token_hash = ? AND kind = 'admin' AND revoked_at IS NULL AND expires_at > ?""",
                (token_hash, utc_now()),
            )
        participant = self.fetch_one(
            """SELECT gp.*, gp.role AS public_id, eg.code AS group_code
            FROM sessions s
            JOIN group_participants gp ON gp.id = s.group_participant_id
            JOIN experiment_groups eg ON eg.id = gp.experiment_group_id
            WHERE s.token_hash = ? AND s.kind = 'participant'
            AND s.revoked_at IS NULL AND s.expires_at > ?""",
            (token_hash, utc_now()),
        )
        if participant:
            return participant
        return self.fetch_one(
            """SELECT p.*, p.public_id AS role FROM sessions s
            JOIN participants p ON p.id = s.participant_id
            WHERE s.token_hash = ? AND s.kind = 'participant'
            AND s.revoked_at IS NULL AND s.expires_at > ?""",
            (token_hash, utc_now()),
        )

    def revoke_session(self, token_hash: str) -> None:
        self.execute(
            "UPDATE sessions SET revoked_at = COALESCE(revoked_at, ?) WHERE token_hash = ?",
            (utc_now(), token_hash),
        )

    def revoke_room_participant_sessions(self, room_id: int) -> None:
        self.execute(
            """UPDATE sessions SET revoked_at = COALESCE(revoked_at, ?)
            WHERE kind = 'participant' AND group_participant_id IN
            (SELECT group_participant_id FROM participants WHERE room_id = ?)""",
            (utc_now(), room_id),
        )

    def count_login_attempts(self, ip_address: str, since: str) -> int:
        row = self.fetch_one(
            "SELECT COUNT(*) AS count FROM login_attempts WHERE ip_address = ? AND attempted_at >= ?",
            (ip_address, since),
        )
        return int(row["count"]) if row else 0

    def record_login_failure(self, ip_address: str, keep_since: str) -> None:
        with self._write_lock, self.connection() as connection:
            connection.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (keep_since,))
            connection.execute(
                "INSERT INTO login_attempts (ip_address, attempted_at) VALUES (?, ?)",
                (ip_address, utc_now()),
            )

    def clear_login_failures(self, ip_address: str) -> None:
        self.execute("DELETE FROM login_attempts WHERE ip_address = ?", (ip_address,))

    def join_group(
        self,
        invite_code: str,
        display_name: str,
        consent_version: str,
        token_hash: str,
        expires_at: str,
    ) -> dict[str, Any]:
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            group_participant = connection.execute(
                """SELECT gp.*, eg.code AS group_code
                FROM group_participants gp
                JOIN experiment_groups eg ON eg.id = gp.experiment_group_id
                WHERE gp.invite_code = ?""",
                (invite_code.upper(),),
            ).fetchone()
            if not group_participant:
                raise ValueError("This invite code is invalid.")
            group_id = int(group_participant["experiment_group_id"])
            open_rooms = connection.execute(
                "SELECT COUNT(*) AS count FROM rooms WHERE experiment_group_id = ? AND status <> 'closed'",
                (group_id,),
            ).fetchone()["count"]
            if not open_rooms:
                raise ValueError("This experiment group is closed.")
            if group_participant["display_name"] and group_participant["display_name"].casefold() != display_name.casefold():
                raise ValueError("This invite code has already been used.")
            if connection.execute(
                """SELECT 1 FROM group_participants
                WHERE experiment_group_id = ? AND id <> ? AND display_name = ? COLLATE NOCASE""",
                (group_id, group_participant["id"], display_name),
            ).fetchone():
                raise ValueError("This name is already in use in this group.")
            now = utc_now()
            try:
                connection.execute(
                    """UPDATE group_participants
                    SET display_name = ?, consent_version = ?, consented_at = ?, joined_at = COALESCE(joined_at, ?)
                    WHERE id = ?""",
                    (display_name, consent_version, now, now, group_participant["id"]),
                )
                rooms = connection.execute(
                    """SELECT id, condition FROM rooms WHERE experiment_group_id = ?
                    AND (? IN ('A', 'B') OR condition = 'human_only') ORDER BY round_number""",
                    (group_id, group_participant["role"]),
                ).fetchall()
                for room in rooms:
                    connection.execute(
                        """INSERT INTO participants
                        (room_id, group_participant_id, public_id, display_name, consented, joined_at)
                        VALUES (?, ?, ?, ?, 1, ?)
                        ON CONFLICT(room_id, public_id) DO UPDATE SET
                            display_name = excluded.display_name,
                            consented = 1,
                            group_participant_id = excluded.group_participant_id""",
                        (room["id"], group_participant["id"], group_participant["role"], display_name, now),
                    )
                connection.execute(
                    """INSERT INTO sessions
                    (token_hash, kind, group_participant_id, expires_at, created_at)
                    VALUES (?, 'participant', ?, ?, ?)""",
                    (token_hash, group_participant["id"], expires_at, now),
                )
            except sqlite3.IntegrityError as error:
                detail = str(error).lower()
                if "room_full" in detail:
                    raise ValueError("A linked room is already full.") from error
                if "display_name" in detail:
                    raise ValueError("This name is already in use in this group.") from error
                raise ValueError("This invite could not be joined. Please ask the experimenter.") from error
            participant = connection.execute(
                """SELECT gp.*, gp.role AS public_id, eg.code AS group_code
                FROM group_participants gp
                JOIN experiment_groups eg ON eg.id = gp.experiment_group_id
                WHERE gp.id = ?""",
                (group_participant["id"],),
            ).fetchone()
            return dict(participant)

    def join_room(
        self,
        room_id: int,
        display_name: str,
        token_hash: str,
        expires_at: str,
    ) -> dict[str, Any]:
        """Create a standalone participant used by simulation and internal compatibility tests."""
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            room = connection.execute("SELECT status, capacity FROM rooms WHERE id = ?", (room_id,)).fetchone()
            if not room or room["status"] == "closed":
                raise ValueError("This room is closed.")
            count = int(connection.execute(
                "SELECT COUNT(*) AS count FROM participants WHERE room_id = ?", (room_id,)
            ).fetchone()["count"])
            if count >= int(room["capacity"]):
                raise ValueError("This room is already full.")
            if connection.execute(
                "SELECT 1 FROM participants WHERE room_id = ? AND display_name = ? COLLATE NOCASE",
                (room_id, display_name),
            ).fetchone():
                raise ValueError("This name is already in use.")
            now = utc_now()
            try:
                participant_id = connection.execute(
                    """INSERT INTO participants
                    (room_id, public_id, display_name, consented, joined_at)
                    VALUES (?, ?, ?, 1, ?)""",
                    (room_id, ("A", "B", "C")[count], display_name, now),
                ).lastrowid
                connection.execute(
                    """INSERT INTO sessions
                    (token_hash, kind, participant_id, expires_at, created_at)
                    VALUES (?, 'participant', ?, ?, ?)""",
                    (token_hash, participant_id, expires_at, now),
                )
            except sqlite3.IntegrityError as error:
                if "room_full" in str(error).lower():
                    raise ValueError("This room is already full.") from error
                raise ValueError("This room could not be joined.") from error
            return dict(connection.execute(
                "SELECT *, public_id AS role FROM participants WHERE id = ?", (participant_id,)
            ).fetchone())

    def upsert_initial_opinion(self, room_id: int, participant_id: int, content: str) -> dict[str, Any]:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute(
                """INSERT INTO initial_opinions (room_id, participant_id, content, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(room_id, participant_id)
                DO UPDATE SET content = excluded.content, updated_at = excluded.updated_at""",
                (room_id, participant_id, content, now, now),
            )
            row = connection.execute(
                "SELECT * FROM initial_opinions WHERE room_id = ? AND participant_id = ?",
                (room_id, participant_id),
            ).fetchone()
            return dict(row)

    def upsert_group_questionnaire_response(
        self,
        experiment_group_id: int,
        group_participant_id: int,
        questionnaire_version: str,
        human_answers_json: str,
        ai_answers_json: str,
        facilitator_preference: str | None,
        comment: str | None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute(
                """INSERT INTO group_questionnaire_responses
                (experiment_group_id, group_participant_id, questionnaire_version,
                 human_answers_json, ai_answers_json, facilitator_preference, comment, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(experiment_group_id, group_participant_id)
                DO UPDATE SET questionnaire_version = excluded.questionnaire_version,
                    human_answers_json = excluded.human_answers_json,
                    ai_answers_json = excluded.ai_answers_json,
                    facilitator_preference = excluded.facilitator_preference,
                    comment = excluded.comment,
                    updated_at = excluded.updated_at""",
                (
                    experiment_group_id, group_participant_id, questionnaire_version,
                    human_answers_json, ai_answers_json, facilitator_preference, comment, now, now,
                ),
            )
            row = connection.execute(
                """SELECT * FROM group_questionnaire_responses
                WHERE experiment_group_id = ? AND group_participant_id = ?""",
                (experiment_group_id, group_participant_id),
            ).fetchone()
            return dict(row)

    def upsert_post_opinion(self, room_id: int, participant_id: int, content: str) -> dict[str, Any]:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute(
                """INSERT INTO post_opinions (room_id, participant_id, content, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(room_id, participant_id)
                DO UPDATE SET content = excluded.content, updated_at = excluded.updated_at""",
                (room_id, participant_id, content, now, now),
            )
            row = connection.execute(
                "SELECT * FROM post_opinions WHERE room_id = ? AND participant_id = ?",
                (room_id, participant_id),
            ).fetchone()
            return dict(row)

    def upsert_final_answer(self, room_id: int, recorder_participant_id: int, content: str) -> dict[str, Any]:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute(
                """INSERT INTO final_answers
                (room_id, recorder_participant_id, content, status, version, created_at, updated_at)
                VALUES (?, ?, ?, 'draft', 1, ?, ?)
                ON CONFLICT(room_id) DO UPDATE SET
                    recorder_participant_id = excluded.recorder_participant_id,
                    content = excluded.content,
                    status = 'draft',
                    version = final_answers.version + 1,
                    updated_at = excluded.updated_at,
                    finalized_at = NULL""",
                (room_id, recorder_participant_id, content, now, now),
            )
            connection.execute("DELETE FROM final_answer_confirmations WHERE room_id = ?", (room_id,))
            row = connection.execute(
                "SELECT * FROM final_answers WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            return dict(row)

    def confirm_final_answer(self, room_id: int, participant_id: int, answer_version: int) -> dict[str, Any]:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            answer = connection.execute(
                "SELECT * FROM final_answers WHERE room_id = ?", (room_id,)
            ).fetchone()
            if not answer or int(answer["version"]) != answer_version or answer["status"] != "draft":
                raise ValueError("The shared draft changed. Please review the latest version.")
            connection.execute(
                """INSERT INTO final_answer_confirmations
                (room_id, participant_id, answer_version, confirmed_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(room_id, participant_id) DO UPDATE SET
                    answer_version = excluded.answer_version,
                    confirmed_at = excluded.confirmed_at""",
                (room_id, participant_id, answer_version, now),
            )
            row = connection.execute(
                """SELECT * FROM final_answer_confirmations
                WHERE room_id = ? AND participant_id = ?""",
                (room_id, participant_id),
            ).fetchone()
            return dict(row)

    def finalize_answer(self, room_id: int, answer_version: int) -> dict[str, Any]:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            cursor = connection.execute(
                """UPDATE final_answers SET status = 'finalized', finalized_at = ?, updated_at = ?
                WHERE room_id = ? AND version = ? AND status = 'draft'""",
                (now, now, room_id, answer_version),
            )
            if cursor.rowcount != 1:
                raise ValueError("The shared draft changed. Please review the latest version.")
            return dict(connection.execute(
                "SELECT * FROM final_answers WHERE room_id = ?", (room_id,)
            ).fetchone())

    def create_preview_event(
        self,
        room_id: int,
        trigger_message_id: int,
        trigger_sequence: int,
        trigger_reason: str,
        prompt_version: str,
        provider: str,
        model: str,
        reasoning_effort: str,
        max_output_tokens: int,
        request_messages_json: str,
        responded_through_sequence: int | None,
    ) -> int | None:
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            latest = connection.execute(
                """SELECT id, sender_type, sequence FROM messages
                WHERE room_id = ? AND sender_type != 'system' ORDER BY sequence DESC LIMIT 1""",
                (room_id,),
            ).fetchone()
            if (
                not latest
                or latest["sender_type"] != "participant"
                or latest["id"] != trigger_message_id
                or latest["sequence"] != trigger_sequence
            ):
                return None
            if connection.execute(
                """SELECT id FROM ai_events WHERE room_id = ? AND trigger_sequence = ?
                AND status IN ('judge_generating', 'web_searching', 'web_search_error',
                'auto_generating', 'judge_stay_silent', 'sending', 'completed',
                'interrupted_delivery') LIMIT 1""",
                (room_id, trigger_sequence),
            ).fetchone():
                return None
            previous = connection.execute(
                """SELECT id, status FROM ai_events WHERE room_id = ?
                AND status IN ('preview_generating', 'preview_ready', 'preview_stale')
                ORDER BY id DESC LIMIT 1""",
                (room_id,),
            ).fetchone()
            if previous and previous["status"] in {"preview_generating", "preview_ready"}:
                connection.execute(
                    """UPDATE ai_events SET status = 'preview_discarded', discarded_at = ?
                    WHERE id = ?""",
                    (utc_now(), previous["id"]),
                )
            event_id = connection.execute(
                """INSERT INTO ai_events
                (room_id, trigger_reason, ai_mode, prompt_version, provider, model, temperature, max_tokens,
                 reasoning_effort, max_output_tokens, request_messages_json, status,
                 trigger_message_id, trigger_sequence, responded_through_sequence, created_at)
                VALUES (?, ?, 'oz_ai', ?, ?, ?, 0, ?, ?, ?, ?, 'preview_generating', ?, ?, ?, ?)""",
                (
                    room_id, trigger_reason, prompt_version, provider, model, max_output_tokens,
                    reasoning_effort, max_output_tokens, request_messages_json, trigger_message_id,
                    trigger_sequence, responded_through_sequence, utc_now(),
                ),
            ).lastrowid
            if previous:
                connection.execute(
                    "UPDATE ai_events SET superseded_by_event_id = ? WHERE id = ?",
                    (event_id, previous["id"]),
                )
            return int(event_id)

    def create_muca_event(
        self,
        room_id: int,
        trigger_message_id: int,
        trigger_sequence: int,
        prompt_version: str,
        provider: str,
        model: str,
        reasoning_effort: str,
        max_output_tokens: int,
        request_messages_json: str,
        responded_through_sequence: int | None,
    ) -> int | None:
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            latest = connection.execute(
                """SELECT id, sender_type, sequence FROM messages
                WHERE room_id = ? AND sender_type != 'system' ORDER BY sequence DESC LIMIT 1""",
                (room_id,),
            ).fetchone()
            if (
                not latest
                or latest["sender_type"] != "participant"
                or latest["id"] != trigger_message_id
                or latest["sequence"] != trigger_sequence
            ):
                return None
            if connection.execute(
                """SELECT id FROM ai_events WHERE room_id = ? AND trigger_sequence = ?
                AND status IN ('judge_generating', 'web_searching', 'web_search_error',
                'auto_generating', 'judge_stay_silent', 'sending', 'completed',
                'interrupted_delivery') LIMIT 1""",
                (room_id, trigger_sequence),
            ).fetchone():
                return None
            event_id = connection.execute(
                """INSERT INTO ai_events
                (room_id, trigger_reason, ai_mode, prompt_version, provider, model, temperature, max_tokens,
                 reasoning_effort, max_output_tokens, request_messages_json, status,
                 trigger_message_id, trigger_sequence, responded_through_sequence, created_at)
                VALUES (?, 'muca_intervention_judge', 'muca_ai', ?, ?, ?, 0, ?, ?, ?, ?,
                'judge_generating', ?, ?, ?, ?)""",
                (
                    room_id, prompt_version, provider, model, max_output_tokens, reasoning_effort,
                    max_output_tokens, request_messages_json, trigger_message_id, trigger_sequence,
                    responded_through_sequence, utc_now(),
                ),
            ).lastrowid
            return int(event_id)

    def start_web_search_attempt(
        self,
        ai_event_id: int,
        attempt: int,
        query: str,
        model: str,
    ) -> int:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            event = connection.execute(
                "SELECT id FROM ai_events WHERE id = ?", (ai_event_id,)
            ).fetchone()
            if not event:
                raise ValueError("The AI event no longer exists.")
            connection.execute(
                """INSERT INTO ai_web_searches
                (ai_event_id, attempt, query, model, status, started_at)
                VALUES (?, ?, ?, ?, 'searching', ?)
                ON CONFLICT(ai_event_id, attempt) DO UPDATE SET
                    query = excluded.query,
                    model = excluded.model,
                    status = 'searching',
                    response_text = NULL,
                    actions_json = NULL,
                    sources_json = NULL,
                    raw_response_json = NULL,
                    latency_ms = NULL,
                    error = NULL,
                    started_at = excluded.started_at,
                    completed_at = NULL""",
                (ai_event_id, attempt, query, model, now),
            )
            search_id = connection.execute(
                "SELECT id FROM ai_web_searches WHERE ai_event_id = ? AND attempt = ?",
                (ai_event_id, attempt),
            ).fetchone()["id"]
            connection.execute(
                "UPDATE ai_events SET status = 'web_searching', error = NULL WHERE id = ?",
                (ai_event_id,),
            )
            return int(search_id)

    def finish_web_search_attempt(
        self,
        search_id: int,
        *,
        response_text: str,
        actions_json: str,
        sources_json: str,
        raw_response_json: str,
        latency_ms: int,
    ) -> None:
        self.execute(
            """UPDATE ai_web_searches SET status = 'completed', response_text = ?,
            actions_json = ?, sources_json = ?, raw_response_json = ?, latency_ms = ?,
            error = NULL, completed_at = ? WHERE id = ?""",
            (
                response_text, actions_json, sources_json, raw_response_json,
                latency_ms, utc_now(), search_id,
            ),
        )

    def fail_web_search_attempt(
        self,
        search_id: int,
        *,
        error: str,
        raw_response_json: str | None,
        latency_ms: int | None,
    ) -> None:
        self.execute(
            """UPDATE ai_web_searches SET status = 'error', error = ?,
            raw_response_json = ?, latency_ms = ?, completed_at = ? WHERE id = ?""",
            (error[:2000], raw_response_json, latency_ms, utc_now(), search_id),
        )

    def web_searches_for_event(self, ai_event_id: int) -> list[dict[str, Any]]:
        return self.fetch_all(
            "SELECT * FROM ai_web_searches WHERE ai_event_id = ? ORDER BY attempt",
            (ai_event_id,),
        )

    def approve_preview_event(self, room_id: int, event_id: int) -> dict[str, Any] | None:
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            event = connection.execute(
                "SELECT * FROM ai_events WHERE id = ? AND room_id = ?",
                (event_id, room_id),
            ).fetchone()
            room = connection.execute("SELECT status FROM rooms WHERE id = ?", (room_id,)).fetchone()
            latest = connection.execute(
                """SELECT sender_type, sequence FROM messages
                WHERE room_id = ? AND sender_type != 'system' ORDER BY sequence DESC LIMIT 1""",
                (room_id,),
            ).fetchone()
            if (
                not event
                or not room
                or room["status"] != "active"
                or event["status"] != "preview_ready"
                or not latest
                or latest["sender_type"] != "participant"
                or latest["sequence"] != event["trigger_sequence"]
            ):
                return None
            try:
                connection.execute(
                    "UPDATE ai_events SET status = 'sending', approved_at = ? WHERE id = ?",
                    (utc_now(), event_id),
                )
            except sqlite3.IntegrityError:
                return None
            return dict(connection.execute("SELECT * FROM ai_events WHERE id = ?", (event_id,)).fetchone())

    def discard_preview_event(self, room_id: int, event_id: int) -> bool:
        with self._write_lock, self.connection() as connection:
            cursor = connection.execute(
                """UPDATE ai_events SET status = 'preview_discarded', discarded_at = ?
                WHERE id = ? AND room_id = ? AND status IN ('preview_generating', 'preview_ready', 'preview_stale')""",
                (utc_now(), event_id, room_id),
            )
            return cursor.rowcount == 1

    def stale_room_previews(self, room_id: int) -> None:
        self.execute(
            """UPDATE ai_events SET status = 'preview_stale', stale_at = ?
            WHERE room_id = ? AND status IN ('preview_generating', 'preview_ready')""",
            (utc_now(), room_id),
        )

    def add_message(
        self,
        room_id: int,
        sender_type: str,
        sender_label: str,
        content: str,
        participant_id: int | None = None,
        ai_event_id: int | None = None,
        reply_to_sequences_json: str | None = None,
        target_participants_json: str | None = None,
        sentence_index: int | None = None,
        citations_json: str | None = None,
    ) -> dict[str, Any]:
        with self._write_lock, self.connection() as connection:
            sequence = int(connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next_sequence FROM messages WHERE room_id = ?",
                (room_id,),
            ).fetchone()["next_sequence"])
            created_at = utc_now()
            message_id = connection.execute(
                """INSERT INTO messages
                (room_id, participant_id, sender_type, sender_label, content, sequence, ai_event_id,
                 reply_to_sequences_json, target_participants_json, sentence_index, citations_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    room_id, participant_id, sender_type, sender_label, content, sequence, ai_event_id,
                    reply_to_sequences_json, target_participants_json, sentence_index, citations_json, created_at,
                ),
            ).lastrowid
            return {
                "id": message_id,
                "room_id": room_id,
                "participant_id": participant_id,
                "sender_type": sender_type,
                "sender_label": sender_label,
                "content": content,
                "sequence": sequence,
                "ai_event_id": ai_event_id,
                "reply_to_sequences_json": reply_to_sequences_json,
                "target_participants_json": target_participants_json,
                "sentence_index": sentence_index,
                "citations_json": citations_json,
                "created_at": created_at,
            }

    def ensure_moderator_opening_message(
        self,
        room_id: int,
        moderator_text: str,
    ) -> dict[str, Any] | None:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT id FROM messages WHERE room_id = ? AND sender_type = 'system'
                AND sender_label = 'Moderator' AND content = ? LIMIT 1""",
                (room_id, moderator_text),
            ).fetchone()
            if existing:
                return None
            sequence = int(connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next_sequence FROM messages WHERE room_id = ?",
                (room_id,),
            ).fetchone()["next_sequence"])
            message_id = int(connection.execute(
                """INSERT INTO messages
                (room_id, sender_type, sender_label, content, sequence, citations_json, created_at)
                VALUES (?, 'system', 'Moderator', ?, ?, '[]', ?)""",
                (room_id, moderator_text, sequence, now),
            ).lastrowid)
            return dict(connection.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,),
            ).fetchone())

    def ensure_ai_opening_message(
        self,
        room_id: int,
        *,
        prompt_version: str,
        ai_mode: str,
        model: str,
        reasoning_effort: str,
        max_output_tokens: int,
        ai_text: str,
    ) -> dict[str, Any] | None:
        now = utc_now()
        with self._write_lock, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            event = connection.execute(
                "SELECT id FROM ai_events WHERE room_id = ? AND trigger_reason = 'room_opening'",
                (room_id,),
            ).fetchone()
            if event:
                return None
            response_json = json.dumps({
                "dialogue_act": "invite",
                "target_participants": ["A", "B"],
                "reply_to_sequences": [],
                "sentences": [{"text": ai_text, "source_ids": []}],
            }, ensure_ascii=False)
            event_id = int(connection.execute(
                """INSERT INTO ai_events
                (room_id, trigger_reason, ai_mode, prompt_version, provider, model,
                 temperature, max_tokens, request_messages_json, response_text,
                 response_json, status, target_participants_json, reply_to_sequences_json,
                 dialogue_act, reasoning_effort, max_output_tokens, citations_json, created_at)
                VALUES (?, 'room_opening', ?, ?, 'deterministic', ?, 0, ?, '{}', ?, ?,
                        'completed', '[\"A\", \"B\"]', '[]', 'invite', ?, ?, '[]', ?)""",
                (
                    room_id, ai_mode, prompt_version, model, max_output_tokens, ai_text,
                    response_json, reasoning_effort, max_output_tokens, now,
                ),
            ).lastrowid)
            sequence = int(connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next_sequence FROM messages WHERE room_id = ?",
                (room_id,),
            ).fetchone()["next_sequence"])
            message_id = int(connection.execute(
                """INSERT INTO messages
                (room_id, sender_type, sender_label, content, sequence, ai_event_id,
                 citations_json, created_at) VALUES (?, 'ai', 'C', ?, ?, ?, '[]', ?)""",
                (room_id, ai_text, sequence, event_id, now),
            ).lastrowid)
            return dict(connection.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,),
            ).fetchone())

    def ensure_room_opening_messages(
        self,
        room_id: int,
        *,
        include_ai_greeting: bool,
        prompt_version: str,
        ai_mode: str,
        model: str,
        reasoning_effort: str,
        max_output_tokens: int,
        moderator_text: str,
        ai_text: str,
    ) -> list[dict[str, Any]]:
        created: list[dict[str, Any]] = []
        moderator = self.ensure_moderator_opening_message(room_id, moderator_text)
        if moderator:
            created.append(moderator)
        if include_ai_greeting:
            ai_message = self.ensure_ai_opening_message(
                room_id,
                prompt_version=prompt_version,
                ai_mode=ai_mode,
                model=model,
                reasoning_effort=reasoning_effort,
                max_output_tokens=max_output_tokens,
                ai_text=ai_text,
            )
            if ai_message:
                created.append(ai_message)
        return created
