import json
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from .config import Settings


C_PREFIX = re.compile(r"^(?:(?:\s*Participant\s+C|\s*C)\s*:\s*)+", re.IGNORECASE)
PARTICIPANT_CITATION = re.compile(
    r"https?://|\bwww\.|\b(?:E\d+|J[1-4])-S\d+\b|\[(?:E\d+|J[1-4])-S\d+\]"
    r"|\[\d{1,3}\]|\[\^[^\]]+\]|\b(?:source|sources|citation)\s*[:：]|(?:出典|参照元)\s*[:：]",
    re.IGNORECASE,
)
PARTICIPANT_SOURCE_TRAILER = re.compile(
    r"(?:\s|^)(?:source|sources|citation|citations|出典|参照元)\s*[:：].*$",
    re.IGNORECASE,
)
PARTICIPANT_URL_TOKEN = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
PARTICIPANT_SOURCE_TOKEN = re.compile(
    r"(?:\[(?:E\d+|J[1-4])-S\d+\]|\b(?:E\d+|J[1-4])-S\d+\b|\[\d{1,3}\]|\[\^[^\]]+\])",
    re.IGNORECASE,
)

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "dialogue_act": {
            "type": "string",
            "enum": ["react", "opinion", "agree", "disagree", "connect", "challenge", "clarify", "invite"],
        },
        "target_participants": {
            "type": "array",
            "items": {"type": "string", "enum": ["A", "B", "group"]},
            "minItems": 1,
        },
        "reply_to_sequences": {
            "type": "array",
            "items": {"type": "integer"},
            "minItems": 1,
        },
        "sentences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "source_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 3,
                    },
                },
                "required": ["text", "source_ids"],
                "additionalProperties": False,
            },
            "minItems": 1,
            "maxItems": 3,
        },
    },
    "required": ["dialogue_act", "target_participants", "reply_to_sequences", "sentences"],
    "additionalProperties": False,
}

RESEARCH_BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "minLength": 1},
                    "context": {
                        "type": "string",
                        "enum": ["japan_practical"],
                    },
                    "evidence_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": 3,
                    },
                },
                "required": ["text", "context", "evidence_ids"],
                "additionalProperties": False,
            },
            "minItems": 4,
            "maxItems": 12,
        },
        "planning_considerations": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 3,
            "maxItems": 8,
        },
    },
    "required": ["facts", "planning_considerations"],
    "additionalProperties": False,
}

INTERVENTION_TYPES = [
    "clarify_decision_point",
    "offering_suggestion",
    "fact_correction",
    "knowledge_enrichment",
    "style_balancing",
    "summarize_agreement",
    "invite_quiet_participant",
    "point_out_tradeoff",
]

INTERVENTION_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["stay_silent", "respond"]},
        "intervention_type": {"type": "string", "enum": INTERVENTION_TYPES},
        "target_participants": {
            "type": "array",
            "items": {"type": "string", "enum": ["A", "B", "group"]},
            "minItems": 1,
        },
        "reply_to_sequences": {
            "type": "array",
            "items": {"type": "integer"},
            "minItems": 1,
        },
        "reason": {"type": "string", "minLength": 1},
    },
    "required": ["decision", "intervention_type", "target_participants", "reply_to_sequences", "reason"],
    "additionalProperties": False,
}


def clean_ai_sentence(sentence: str) -> str:
    return C_PREFIX.sub("", sentence).strip()


def sanitize_participant_ai_text(sentence: str) -> str:
    """Remove source metadata from participant-facing AI text."""
    cleaned = clean_ai_sentence(sentence)
    cleaned = PARTICIPANT_SOURCE_TRAILER.sub("", cleaned)
    cleaned = PARTICIPANT_URL_TOKEN.sub("", cleaned)
    cleaned = PARTICIPANT_SOURCE_TOKEN.sub("", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\s+([、。,.!?！？])", r"\1", cleaned)
    return cleaned.strip(" \t\r\n-:：")


def canonicalize_source_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    query = urlencode([
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
    ])
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, query, ""))


def citation_evidence_from_text(
    text: str,
    annotations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    grouped: dict[str, list[str]] = {}
    for annotation in annotations:
        if annotation.get("type") != "url_citation":
            continue
        url = annotation.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        start = max(0, min(int(annotation.get("start_index") or 0), len(text)))
        end = max(start, min(int(annotation.get("end_index") or start), len(text)))
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        if line_end < 0:
            line_end = len(text)
        excerpt = text[line_start:line_end]
        excerpt = re.sub(r"\s*\(\[[^\]]*\]\(https?://[^)]+\)\)", "", excerpt)
        excerpt = re.sub(r"\s+", " ", excerpt).strip(" \t\r\n-*#")
        if not excerpt:
            excerpt = re.sub(r"\s+", " ", text[max(0, start - 300):start]).strip()
        if not excerpt:
            continue
        canonical_url = canonicalize_source_url(url)
        grouped.setdefault(excerpt, [])
        if canonical_url not in grouped[excerpt]:
            grouped[excerpt].append(canonical_url)
    return [
        {"text": excerpt, "urls": urls}
        for excerpt, urls in grouped.items()
        if urls
    ]


@dataclass
class AISentence:
    text: str
    source_ids: list[str]


@dataclass
class AIResult:
    target_participants: list[str]
    reply_to_sequences: list[int]
    sentences: list[AISentence]
    raw_text: str
    latency_ms: int
    dialogue_act: str = "opinion"


@dataclass
class InterventionDecision:
    decision: str
    intervention_type: str
    target_participants: list[str]
    reply_to_sequences: list[int]
    reason: str
    raw_text: str
    latency_ms: int


@dataclass
class WebSearchResult:
    text: str
    sources: list[dict[str, str]]
    actions: list[dict[str, Any]]
    raw_response: dict[str, Any]
    latency_ms: int
    evidence: list[dict[str, Any]] | None = None


class StructuredOutputError(RuntimeError):
    def __init__(self, message: str, *, raw_text: str = "", latency_ms: int | None = None):
        super().__init__(message)
        self.raw_text = raw_text
        self.latency_ms = latency_ms


class AIRequestError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool,
        raw_text: str = "",
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.raw_text = raw_text


class AIProvider:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def complete(
        self,
        instructions: str,
        input_items: list[dict[str, Any]],
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_output_tokens: int | None = None,
        allowed_source_ids: set[str] | None = None,
        require_source: bool = False,
    ) -> AIResult:
        started = time.perf_counter()
        try:
            text = await self._post_structured(
                instructions=instructions,
                input_items=input_items,
                schema=OUTPUT_SCHEMA,
                schema_name="discussion_response",
                max_output_tokens=max_output_tokens or self.settings.ai_max_output_tokens,
                model=model,
                reasoning_effort=reasoning_effort,
            )
        except StructuredOutputError as error:
            error.latency_ms = int((time.perf_counter() - started) * 1000)
            raise
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as error:
            raise StructuredOutputError(
                "The AI API returned invalid structured output.", raw_text=text,
                latency_ms=int((time.perf_counter() - started) * 1000),
            ) from error

        if not isinstance(parsed, dict):
            raise StructuredOutputError(
                "The AI API returned a structured value that is not an object.", raw_text=text,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

        targets = parsed.get("target_participants", [])
        replies = parsed.get("reply_to_sequences", [])
        raw_sentences = parsed.get("sentences", [])
        dialogue_act = parsed.get("dialogue_act")
        valid_acts = set(OUTPUT_SCHEMA["properties"]["dialogue_act"]["enum"])
        if (
            set(parsed) != set(OUTPUT_SCHEMA["required"])
            or dialogue_act not in valid_acts
            or not isinstance(targets, list) or not targets
            or any(target not in {"A", "B", "group"} for target in targets)
            or not isinstance(replies, list) or not replies
            or any(not isinstance(sequence, int) for sequence in replies)
            or not isinstance(raw_sentences, list) or not 1 <= len(raw_sentences) <= 3
            or any(
                not isinstance(sentence, dict)
                or set(sentence) != {"text", "source_ids"}
                or not isinstance(sentence.get("text"), str)
                or not isinstance(sentence.get("source_ids"), list)
                or len(sentence.get("source_ids", [])) > 3
                or any(not isinstance(source_id, str) for source_id in sentence.get("source_ids", []))
                for sentence in raw_sentences
            )
        ):
            raise StructuredOutputError(
                "The AI response did not match the required schema.", raw_text=text,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        sentences: list[AISentence] = []
        for sentence in raw_sentences:
            cleaned = clean_ai_sentence(sentence["text"])
            source_ids = list(dict.fromkeys(sentence["source_ids"]))
            if allowed_source_ids is not None and any(
                source_id not in allowed_source_ids for source_id in source_ids
            ):
                raise StructuredOutputError(
                    "The AI response cited an unknown source ID.", raw_text=text,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            if PARTICIPANT_CITATION.search(cleaned):
                raise StructuredOutputError(
                    "Participant-facing AI text contained a URL or source marker.", raw_text=text,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            if cleaned:
                sentences.append(AISentence(text=cleaned, source_ids=source_ids))
        if not sentences:
            raise StructuredOutputError(
                "The AI response did not contain a usable sentence.", raw_text=text,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        if require_source and not any(sentence.source_ids for sentence in sentences):
            raise StructuredOutputError(
                "The live-web AI response did not cite any valid source metadata.", raw_text=text,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        return AIResult(
            target_participants=[str(target) for target in targets],
            reply_to_sequences=[int(sequence) for sequence in replies if isinstance(sequence, int)],
            sentences=sentences,
            raw_text=text,
            latency_ms=int((time.perf_counter() - started) * 1000),
            dialogue_act=str(dialogue_act),
        )

    async def web_search(
        self,
        query: str,
        *,
        model: str | None = None,
        timeout_seconds: float | None = None,
        country: str = "JP",
        timezone: str = "Asia/Tokyo",
    ) -> WebSearchResult:
        started = time.perf_counter()
        payload = {
            "model": model or self.settings.openai_model,
            "reasoning": {"effort": self.settings.openai_reasoning_effort},
            "tools": [{
                "type": "web_search",
                "search_context_size": "medium",
                "user_location": {
                    "type": "approximate",
                    "country": country,
                    "timezone": timezone,
                },
            }],
            "tool_choice": "required",
            "include": ["web_search_call.action.sources"],
            "input": query,
            "store": False,
        }
        data = await self._post_response(
            payload,
            timeout=timeout_seconds or self.settings.live_web_search_timeout_seconds,
        )
        text_parts: list[str] = []
        actions: list[dict[str, Any]] = []
        citation_sources_by_url: dict[str, dict[str, str]] = {}
        evidence: list[dict[str, Any]] = []
        for output in data.get("output", []):
            if output.get("type") == "web_search_call":
                action = output.get("action")
                if isinstance(action, dict):
                    actions.append(action)
            if output.get("type") != "message":
                continue
            for content in output.get("content", []):
                if content.get("type") == "output_text" and isinstance(content.get("text"), str):
                    text_parts.append(content["text"])
                annotations = [
                    annotation for annotation in content.get("annotations", [])
                    if isinstance(annotation, dict)
                ]
                evidence.extend(citation_evidence_from_text(content.get("text") or "", annotations))
                for annotation in annotations:
                    self._collect_source(citation_sources_by_url, annotation)
        text = "".join(text_parts).strip()
        ordered_sources = list(citation_sources_by_url.values())
        if not actions or not text or len(citation_sources_by_url) < 2 or len(evidence) < 2:
            raise StructuredOutputError(
                "Web research did not return text and evidence from at least two cited sources.",
                raw_text=json.dumps(data, ensure_ascii=False),
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        return WebSearchResult(
            text=text,
            sources=ordered_sources,
            actions=actions,
            raw_response=data,
            latency_ms=int((time.perf_counter() - started) * 1000),
            evidence=evidence,
        )

    async def normalize_research_brief(
        self,
        topic: str,
        web_text: str,
        sources: list[dict[str, str]],
        evidence: list[dict[str, Any]],
        *,
        model: str | None = None,
    ) -> dict[str, Any]:
        evidence_ids = {item["id"] for item in evidence}
        source_catalog = "\n".join(
            f"{source['id']} [context: {source.get('context', 'japan_practical')}]: "
            f"{source['title']} - {source['url']}"
            for source in sources
        )
        evidence_catalog = "\n".join(
            f"{item['id']} [context: {item['context']}; sources: {', '.join(item['source_ids'])}]: "
            f"{item['text']}"
            for item in evidence
        )
        text = await self._post_structured(
            instructions=(
                "大学の統制されたグループディスカッション実験のため、日本語で簡潔な調査メモを"
                "作成してください。提供されたevidenceだけから、計画に役立つ事実、価格・費用、"
                "規則、実行上の注意を抽出してください。すべてのfactはcontextをjapan_practical"
                "とし、catalogにあるevidence IDだけを付けてください。source IDはbackendが"
                "evidenceから決定します。課題文の条件をWeb上の事実として扱わず、fact内の数値は"
                "選んだevidenceにそのまま含まれるものだけを使ってください。商品・活動をグループ"
                "の代わりに選ばず、完成した回答、候補一覧、具体的な時刻表、販売目標数、総費用・"
                "売上・利益を計算した案を作らないでください。各factは一つの根拠に基づく短い"
                "事実にしてください。"
            ),
            input_items=[{
                "role": "user",
                "content": (
                    f"Topic:\n{topic}\n\nSource catalog:\n{source_catalog}"
                    f"\n\nEvidence catalog:\n{evidence_catalog}"
                ),
            }],
            schema=RESEARCH_BRIEF_SCHEMA,
            schema_name="topic_research_brief",
            max_output_tokens=self.settings.ai_max_output_tokens,
            model=model,
        )
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as error:
            raise StructuredOutputError(
                "The normalized research brief was not valid JSON.", raw_text=text,
            ) from error
        if not isinstance(parsed, dict) or set(parsed) != set(RESEARCH_BRIEF_SCHEMA["required"]):
            raise StructuredOutputError("The normalized research brief did not match its schema.", raw_text=text)
        for fact in parsed.get("facts", []):
            if any(evidence_id not in evidence_ids for evidence_id in fact.get("evidence_ids", [])):
                raise StructuredOutputError(
                    "The normalized research brief cited an unknown evidence ID.", raw_text=text,
                )
        return parsed

    @staticmethod
    def _collect_source(target: dict[str, dict[str, str]], source: dict[str, Any]) -> None:
        nested = source.get("url_citation") if isinstance(source.get("url_citation"), dict) else source
        url = nested.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return
        url = canonicalize_source_url(url)
        title = nested.get("title")
        target.setdefault(url, {"url": url, "title": title if isinstance(title, str) else url})

    async def judge_intervention(
        self,
        instructions: str,
        input_items: list[dict[str, Any]],
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_output_tokens: int = 512,
    ) -> InterventionDecision:
        started = time.perf_counter()
        try:
            text = await self._post_structured(
                instructions=instructions,
                input_items=input_items,
                schema=INTERVENTION_SCHEMA,
                schema_name="intervention_judge",
                max_output_tokens=max_output_tokens,
                model=model,
                reasoning_effort=reasoning_effort,
            )
        except StructuredOutputError as error:
            error.latency_ms = int((time.perf_counter() - started) * 1000)
            raise
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as error:
            raise StructuredOutputError(
                "The intervention judge returned invalid structured output.", raw_text=text,
                latency_ms=int((time.perf_counter() - started) * 1000),
            ) from error
        if not isinstance(parsed, dict):
            raise StructuredOutputError(
                "The intervention judge returned a structured value that is not an object.", raw_text=text,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        targets = parsed.get("target_participants", [])
        replies = parsed.get("reply_to_sequences", [])
        decision = parsed.get("decision")
        intervention_type = parsed.get("intervention_type")
        reason = parsed.get("reason")
        if (
            set(parsed) != set(INTERVENTION_SCHEMA["required"])
            or decision not in {"stay_silent", "respond"}
            or intervention_type not in INTERVENTION_TYPES
            or not isinstance(targets, list) or not targets
            or any(target not in {"A", "B", "group"} for target in targets)
            or not isinstance(replies, list) or not replies
            or any(not isinstance(sequence, int) for sequence in replies)
            or not isinstance(reason, str) or not reason.strip()
        ):
            raise StructuredOutputError(
                "The intervention judge did not match the required schema.", raw_text=text,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        return InterventionDecision(
            decision=str(decision),
            intervention_type=str(intervention_type),
            target_participants=[str(target) for target in targets],
            reply_to_sequences=[
                int(sequence) for sequence in replies
                if isinstance(sequence, int)
            ],
            reason=reason,
            raw_text=text,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    async def _post_structured(
        self,
        *,
        instructions: str,
        input_items: list[dict[str, Any]],
        schema: dict[str, Any],
        schema_name: str,
        max_output_tokens: int,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        payload = {
            "model": model or self.settings.openai_model,
            "instructions": instructions,
            "input": input_items,
            "reasoning": {"effort": reasoning_effort or self.settings.openai_reasoning_effort},
            "text": {
                "verbosity": "low",
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "strict": True,
                    "schema": schema,
                },
            },
            "max_output_tokens": max_output_tokens,
            "store": False,
        }
        data = await self._post_response(payload)

        text_parts: list[str] = []
        for output in data.get("output", []):
            if output.get("type") != "message":
                continue
            for content in output.get("content", []):
                if content.get("type") == "output_text" and isinstance(content.get("text"), str):
                    text_parts.append(content["text"])
        text = "".join(text_parts).strip()
        if not text:
            raise StructuredOutputError("The AI API returned no structured output.")
        return text

    async def _post_response(self, payload: dict[str, Any], *, timeout: float = 90) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f"{self.settings.openai_base_url.rstrip('/')}/responses",
                    json=payload,
                    headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as error:
            status_code = error.response.status_code
            raise AIRequestError(
                f"AI API returned {status_code}: {error.response.text[:500]}",
                status_code=status_code,
                retryable=status_code == 429 or status_code >= 500,
                raw_text=error.response.text[:5000],
            ) from error
        except httpx.HTTPError as error:
            raise AIRequestError(
                f"AI API request failed: {error}", retryable=True,
            ) from error
        if not isinstance(data, dict):
            raise AIRequestError(
                "AI API returned a non-object response.", retryable=True,
                raw_text=json.dumps(data, ensure_ascii=False),
            )
        return data
