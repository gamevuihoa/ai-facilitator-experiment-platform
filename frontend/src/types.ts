export type RoomStatus = "waiting" | "active" | "closed";
export type ParticipantRole = "A" | "B" | "C";

export interface Participant {
  public_id: ParticipantRole;
  joined_at: string | null;
}

export interface AdminParticipant extends Participant {
  display_name: string | null;
}

export interface Room {
  id?: number;
  experiment_group_id?: number | null;
  round_number?: number | null;
  code: string;
  topic_id?: string | null;
  topic_version?: string | null;
  topic: string;
  condition?: "facilitator" | "passive" | "human_only";
  ai_mode?: "oz_ai" | "muca_ai" | "none";
  capacity?: number;
  language?: "en" | "ja";
  status: RoomStatus;
  discussion_phase?: "waiting" | "opening" | "discussion" | "closed";
  opening_scheduled_at?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  discussion_duration_seconds?: number;
  participants?: Participant[];
  participant_count?: number;
  initial_opinion_count?: number;
  post_opinion_count?: number;
  final_answer_status?: string | null;
  experiment_name?: string;
  ai_event_count?: number;
  latest_ai_error?: string | null;
  has_pending_participant_message?: boolean;
  ai_in_progress?: boolean;
  latest_preview_id?: number | null;
  latest_preview_status?: string | null;
}

export interface AdminRoom extends Omit<Room, "participants"> {
  participants?: AdminParticipant[];
}

export interface ExperimentGroupSummary {
  code: string;
  experiment_name: string;
  data_classification?: "test" | "main";
  counterbalance_cell: "G1" | "G2" | "G3" | "G4";
}

export interface InviteCard {
  role: ParticipantRole;
  invite_code: string;
  stable_id: string;
  display_name: string | null;
  consent_version: string | null;
  consented_at: string | null;
  joined_at: string | null;
}

export interface GroupExportStatus {
  state: "saved" | "pending" | "error";
  directory: string;
  last_saved_at: string | null;
  files: { name: string; size_bytes: number }[];
  last_error: string | null;
}

export interface ExperimentGroup extends ExperimentGroupSummary {
  id: number;
  data_classification: "test" | "main";
  ai_mode: "oz_ai" | "muca_ai";
  language: "ja";
  created_at: string;
  rooms: AdminRoom[];
  invite_cards: InviteCard[];
  export_status: GroupExportStatus;
}

export interface AIPreview {
  id: number;
  status: string;
  trigger_sequence: number;
  response_text: string | null;
  response: {
    dialogue_act: string;
    target_participants: string[];
    reply_to_sequences: number[];
    sentences: ({ text: string; source_ids: string[] } | string)[];
  } | null;
  citations: Citation[];
  web_searches: AIWebSearchAttempt[];
  ai_mode?: "oz_ai" | "muca_ai" | null;
  intervention_decision?: string | null;
  intervention_type?: string | null;
  intervention_reason?: string | null;
  judge_response_json?: string | null;
  model: string;
  reasoning_effort: string | null;
  max_output_tokens: number | null;
  error: string | null;
  created_at: string;
}

export interface Message {
  id: number;
  sender_label: string;
  content: string;
  sequence: number;
  created_at: string;
  reply_to_sequence?: number | null;
}

export interface AdminMessage extends Message {
  citations?: Citation[];
}

export interface Citation {
  id: string;
  title: string;
  url: string;
  context?: "japan_practical";
}

export interface AIWebSearchAttempt {
  attempt: number;
  query: string;
  model: string;
  status: "searching" | "completed" | "error";
  sources: Citation[];
  latency_ms: number | null;
  error: string | null;
  started_at: string;
  completed_at: string | null;
}

export interface TopicResearchBrief {
  id?: number;
  topic_id: "J1" | "J2";
  topic_version: string;
  status: "missing" | "preparing" | "ready" | "locked" | "error";
  model: string;
  search_query: string;
  brief: {
    facts: Array<{
      text: string;
      context?: "japan_practical";
      evidence_ids?: string[];
      source_ids: string[];
    }>;
    planning_considerations: string[];
    evidence?: Array<{
      id: string;
      text: string;
      source_ids: string[];
      context: "japan_practical";
    }>;
  } | null;
  sources: Citation[];
  updated_at: string | null;
  completed_at: string | null;
  locked_at: string | null;
  error: string | null;
}

export interface AILogEntry {
  sequence: number;
  created_at: string;
  level: "info" | "warning" | "error";
  stage: string;
  message: string;
  room_id: number | null;
  room_code: string | null;
  ai_event_id: number | null;
  details: Record<string, unknown>;
}

export interface FinalAnswerConfirmation {
  public_id: ParticipantRole;
  answer_version: number;
  confirmed_at: string;
}

export interface FinalAnswer {
  content: string;
  status: "draft" | "finalized" | "draft_unconfirmed";
  version: number;
  created_at: string;
  updated_at: string;
  finalized_at: string | null;
  recorder: { public_id: ParticipantRole };
  required_confirmations: ParticipantRole[];
  confirmations: FinalAnswerConfirmation[];
  can_finalize: boolean;
}

export interface Opinion {
  content: string;
  created_at: string;
  updated_at: string;
}

export type InitialOpinion = Opinion;

export interface RoomFinalAnswer {
  content: string;
  status: string;
  version: number;
  created_at: string;
  updated_at: string;
  finalized_at?: string | null;
  public_id: ParticipantRole;
  display_name: string;
  stable_id?: string;
}

export type RoomInitialOpinion = Opinion & {
  public_id: ParticipantRole;
  display_name: string;
  stable_id?: string;
};

export interface QuestionnaireItem {
  id: string;
  construct: string;
  reverse: boolean;
  original: boolean;
  source: string;
  en: string;
  ja: string;
}

export interface QuestionnaireResponse {
  human_answers: Record<string, number>;
  ai_answers: Record<string, number>;
  facilitator_preference: "none" | "human" | "ai" | null;
  response_scope: "paired" | "human_only";
  comment: string | null;
  questionnaire_version: string;
  created_at: string;
  updated_at: string;
}

export interface RoomQuestionnaireResponse extends QuestionnaireResponse {
  public_id: ParticipantRole;
  display_name: string;
  stable_id?: string;
  likert_response_count?: number;
}

export interface SimulationListItem {
  code: string;
  topic: string;
  condition: string;
  ai_mode: string;
  language: string;
  status: string;
  created_at: string;
  ended_at: string | null;
  muca_max_interventions: number | null;
  muca_min_gap_messages: number | null;
  message_count: number;
  judge_count: number;
}

export interface SimulationTranscriptItem {
  kind: "opinion" | "message" | "info";
  label?: string;
  sequence?: number;
  content: string;
}
