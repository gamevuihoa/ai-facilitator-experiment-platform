/* eslint-disable react-refresh/only-export-components -- the language provider and its hooks belong together */
import { ReactNode, createContext, useContext, useEffect, useState } from "react";

export type Language = "en" | "ja";

const STORAGE_KEY = "app_language";

const translations = {
  en: {
    app_title: "Group Discussion Study",
    // Home
    home_eyebrow: "Choose how to continue",
    home_welcome: "Welcome to the Group Discussion Study",
    home_admin: "Admin",
    home_admin_hint: "Log in to create and manage discussion rooms.",
    home_participant: "Participant",
    home_participant_hint: "Join a discussion room.",
    about_eyebrow: "Before you join",
    about_title: "About this experiment",
    about_purpose_title: "Purpose",
    about_purpose: "This study compares group discussions with and without an AI facilitator.",
    about_roles_title: "Group and roles",
    about_roles: "Each group has three people, randomly assigned A, B, or C through shuffled invite codes. The participant screen shows only A/B/C, not real names. During the discussion, refer to yourself and the others as A, B, and C, and do not use real names. A joins both rounds and enters and submits the group's final answer. B joins both rounds, discusses the task, and confirms the final answer. The human C joins only the human-only round, discusses the task, and confirms the final answer. In the AI round, the AI facilitator participates as C.",
    about_tasks_title: "What you will do",
    about_tasks: "You will submit a private initial opinion, discuss a planning topic for 15 minutes, help produce one group answer, submit a private post-discussion opinion, and answer a questionnaire. You may use the Internet while preparing your initial opinion. Once the discussion starts, focus on the group's conversation and exchange of ideas instead of searching online. Participants A and B complete two rounds and the paired questionnaire after round 2. Participant C completes only the human-only round and answers a shorter questionnaire about that round.",
    about_time_title: "Time required",
    about_time: "Approximately 50-55 minutes for participants A and B, or approximately 30 minutes for participant C.",
    about_data_title: "Data recorded",
    about_data: "The app records consent, chat messages and replies, opinions, the group answer, timestamps, questionnaire responses for A/B/C, AI actions, and the sources in the fixed research brief. In the AI round, the AI service processes the A/B chat and uses a web research brief prepared before the experiment. Participant chat is not sent to the web-search task. Your private initial opinion is not shown to other participants or the AI.",
    about_rights_title: "Voluntary participation",
    about_rights: "Participation is voluntary. You may stop at any time without disadvantage. Ask the experimenter before continuing if anything is unclear.",
    about_continue: "Continue to participant form",
    // Join form
    join_title: "Join a discussion",
    join_room_code: "Room code",
    join_name: "Name (visible only to the experimenter)",
    join_submit: "Join room",
    join_back: "Back",
    join_invite_code: "Invite code",
    consent_title: "Participation consent",
    consent_purpose: "I received and understood an explanation of the study purpose.",
    consent_procedure: "I received and understood an explanation of the rounds, procedure, and time required.",
    consent_ai: "I understand that an AI facilitator processes the A/B chat and uses a fixed web research brief in one of the two rounds for A/B.",
    consent_data: "I understand that messages, answers, actions, timestamps, web-search records and sources, and related research data are stored.",
    consent_withdrawal: "I understand that I may stop participating without disadvantage.",
    consent_agree: "Having understood the above, I consent to participate in this study.",
    session_restoring: "Restoring your session...",
    // Closed room
    closed_eyebrow: "Discussion closed",
    closed_title: "Thank you for participating.",
    closed_body: "The admin has closed this discussion.",
    leave: "Leave",
    // Room panel
    room_label: "Room {code}",
    discussion_active: "Discussion active",
    discussion_opening: "Opening the discussion",
    waiting_for_admin: "Waiting for the admin to start",
    connection_connected: "Connected",
    connection_reconnecting: "Reconnecting",
    connection_disconnected: "Disconnected",
    topic: "Topic",
    participants: "Participants",
    you_suffix: " (you)",
    ai_member: "C (AI)",
    leave_room: "Leave room",
    // Timer
    time_remaining: "Time remaining: {time}",
    time_up: "The 15-minute discussion time has ended. You may continue discussing to complete the final answer. Please do not worry too much about the timer and finish your answer calmly.",
    // Initial opinion
    initial_opinion_title: "Your initial opinion",
    initial_opinion_intro: "Before the discussion starts, please write your own opinion about the topic. You may use the Internet if needed. Once the discussion starts, focus on talking with the group rather than searching online. The other participants cannot see your initial opinion.",
    initial_opinion_placeholder: "Write your personal initial opinion about the topic...",
    initial_opinion_submit: "Submit initial opinion",
    initial_opinion_update: "Update initial opinion",
    initial_opinion_saved: "Saved. You can edit it until the discussion starts.",
    initial_opinion_locked: "Your initial opinion is locked because the discussion has started.",
    initial_opinion_required: "Please submit your initial opinion before joining the discussion.",
    participant_ready: "{name} is ready.",
    // Final answer
    final_answer_title: "Final answer",
    final_answer_placeholder: "Write your group's final answer for the topic...",
    final_answer_submit: "Submit final answer",
    final_answer_update: "Update final answer",
    final_answer_saved: "Submitted at {time}. You can update it until the room closes.",
    final_answer_peer: "{name} submitted a final answer.",
    // Composer
    composer_placeholder: "Write your message...",
    composer_waiting: "Waiting for the discussion to start",
    composer_opening: "Opening messages are being delivered",
    composer_reconnecting: "Reconnecting...",
    send: "Send",
    // Post-discussion opinion
    post_opinion_title: "Your opinion after the discussion",
    post_opinion_intro: "Now that the discussion is over, please write your own answer to the topic in your own words. This is your personal view, not the group's answer. The other participants cannot see it.",
    post_opinion_placeholder: "Write your own answer to the topic after the discussion...",
    post_opinion_submit: "Submit and continue",
    // Questionnaire
    questionnaire_title: "Post-discussion questionnaire",
    questionnaire_intro: "Please rate how much you agree with each statement (1 = strongly disagree, 5 = strongly agree).",
    questionnaire_intro_c: "Please answer about the human-only round you just completed (1 = strongly disagree, 5 = strongly agree).",
    questionnaire_human_block: "Human-only round",
    questionnaire_ai_block: "AI round",
    questionnaire_preference: "For a similar task next time, which facilitator would you prefer?",
    questionnaire_preference_none: "None",
    questionnaire_preference_human: "Human",
    questionnaire_preference_ai: "AI",
    questionnaire_comment: "Comments (optional)",
    questionnaire_comment_placeholder: "Anything you noticed during the discussion...",
    questionnaire_submit: "Submit questionnaire",
    questionnaire_incomplete: "Please answer all items before submitting.",
    questionnaire_saved: "Your answers have been recorded. Thank you for participating!",
    scale_low: "Strongly disagree",
    scale_high: "Strongly agree",
  },
  ja: {
    app_title: "グループディスカッション研究",
    // Home
    home_eyebrow: "続行方法を選択してください",
    home_welcome: "グループディスカッション研究へようこそ",
    home_admin: "管理者",
    home_admin_hint: "ログインしてディスカッションルームを作成・管理します。",
    home_participant: "参加者",
    home_participant_hint: "ディスカッションルームに参加します。",
    about_eyebrow: "参加する前に",
    about_title: "実験について",
    about_purpose_title: "目的",
    about_purpose: "この研究では、AIファシリテーターがいる場合といない場合のグループディスカッションを比較します。",
    about_roles_title: "グループと役割",
    about_roles: "1グループは3名です。招待コードを混ぜて配り、A・B・Cをランダムに決めます。参加者の画面には実名ではなく、A・B・Cだけを表示します。話し合いでも実名を使わず、自分とほかの参加者をA・B・Cと呼んでください。Aは2ラウンドに参加し、グループの最終回答を入力して提出します。Bも2ラウンドに参加し、話し合いと最終回答の確認を行います。人間のCは人間のみラウンドに参加し、話し合いと最終回答の確認を行います。AIラウンドでは、AIファシリテーターがCとして参加します。",
    about_tasks_title: "実験で行うこと",
    about_tasks: "個人の初期意見を提出し、計画課題について15分間話し合い、グループで1つの回答を作成した後、個人の事後意見とアンケートを提出します。初期意見を書くときは、必要に応じてインターネットで調べてもかまいません。ディスカッションが始まった後は、ネット検索よりもグループ内の会話と意見交換に集中してください。A・Bは2ラウンドに参加し、ラウンド2の後に両ラウンドのアンケートへ回答します。Cは人間のみラウンドに参加し、そのラウンドだけについて短いアンケートへ回答します。",
    about_time_title: "所要時間",
    about_time: "A・Bは約50〜55分、Cは約30分です。",
    about_data_title: "保存するデータ",
    about_data: "同意、チャットの発言と返信、個人意見、グループの最終回答、操作時刻、A・B・Cのアンケート回答、AIの動作、固定research briefとその情報源を保存します。AIラウンドではAIサービスがA・Bのチャットを処理し、実験前に準備したWeb調査briefを使用します。参加者のチャットはWeb検索タスクには送信されません。非公開の初期意見は、他の参加者やAIには表示されません。",
    about_rights_title: "自由意思と参加の中止",
    about_rights: "参加は自由意思によるものです。不利益を受けることなく、いつでも参加を中止できます。不明な点がある場合は、先に実験担当者へ確認してください。",
    about_continue: "参加フォームへ進む",
    // Join form
    join_title: "ディスカッションに参加",
    join_room_code: "ルームコード",
    join_name: "氏名（実験担当者だけが確認します）",
    join_submit: "ルームに参加",
    join_back: "戻る",
    join_invite_code: "招待コード",
    consent_title: "参加同意",
    consent_purpose: "研究の目的について説明を受け、理解しました。",
    consent_procedure: "ラウンド、手順、所要時間について説明を受け、理解しました。",
    consent_ai: "A・Bの2ラウンドのうち一方で、AIファシリテーターがA・Bのチャットを処理し、実験前に準備した固定Web調査briefを使うことを理解しました。",
    consent_data: "発言、回答、操作、時刻、固定research briefと情報源などの研究データが保存されることを理解しました。",
    consent_withdrawal: "不利益なく参加を取りやめられることを理解しました。",
    consent_agree: "上記を理解したうえで、この研究への参加に同意します。",
    session_restoring: "セッションを復元しています...",
    // Closed room
    closed_eyebrow: "ディスカッション終了",
    closed_title: "ご参加ありがとうございました。",
    closed_body: "管理者がこのディスカッションを終了しました。",
    leave: "退出",
    // Room panel
    room_label: "ルーム {code}",
    discussion_active: "ディスカッション進行中",
    discussion_opening: "開始メッセージを送信中",
    waiting_for_admin: "管理者の開始を待っています",
    connection_connected: "接続中",
    connection_reconnecting: "再接続中",
    connection_disconnected: "切断",
    topic: "テーマ",
    participants: "参加者",
    you_suffix: "(あなた)",
    ai_member: "C(AI)",
    leave_room: "ルームを退出",
    // Timer
    time_remaining: "残り時間: {time}",
    time_up: "15分が経過しました。時間は終了しましたが、最終回答を完成させるため、このまま話し合いを続けてもかまいません。時間を気にしすぎず、落ち着いてまとめてください。",
    // Initial opinion
    initial_opinion_title: "あなたの初期意見",
    initial_opinion_intro: "ディスカッションを始める前に、テーマについてあなた自身の意見を書いてください。必要に応じてインターネットで調べてもかまいません。ディスカッションが始まった後は、ネット検索よりもグループ内の会話と意見交換に集中してください。初期意見は他の参加者には表示されません。",
    initial_opinion_placeholder: "テーマについて、あなた個人の初期意見を書いてください...",
    initial_opinion_submit: "初期意見を提出",
    initial_opinion_update: "初期意見を更新",
    initial_opinion_saved: "保存しました。ディスカッション開始まで編集できます。",
    initial_opinion_locked: "ディスカッションが開始されたため、初期意見は編集できません。",
    initial_opinion_required: "ディスカッションに参加する前に、初期意見を提出してください。",
    participant_ready: "{name} さんの準備ができました。",
    // Final answer
    final_answer_title: "最終回答",
    final_answer_placeholder: "テーマに対するグループの最終回答を書いてください...",
    final_answer_submit: "最終回答を提出",
    final_answer_update: "最終回答を更新",
    final_answer_saved: "{time} に提出しました。ルームが終了するまで更新できます。",
    final_answer_peer: "{name} さんが最終回答を提出しました。",
    // Composer
    composer_placeholder: "メッセージを入力...",
    composer_waiting: "ディスカッションの開始を待っています",
    composer_opening: "開始メッセージを送信しています",
    composer_reconnecting: "再接続中...",
    send: "送信",
    // Post-discussion opinion
    post_opinion_title: "ディスカッション後のあなたの意見",
    post_opinion_intro: "ディスカッションが終わりました。テーマに対するあなた自身の回答を、あなたの言葉で書いてください。これはグループの回答ではなく、あなた個人の考えです。他の参加者には表示されません。",
    post_opinion_placeholder: "ディスカッション後の、テーマに対するあなた自身の回答を書いてください...",
    post_opinion_submit: "送信して次へ",
    // Questionnaire
    questionnaire_title: "ディスカッション後アンケート",
    questionnaire_intro: "各項目について、どの程度そう思うかを選んでください(1 = 全くそう思わない、5 = 非常にそう思う)。",
    questionnaire_intro_c: "今終わった人間のみラウンドについて回答してください(1 = 全くそう思わない、5 = 非常にそう思う)。",
    questionnaire_human_block: "人間のみラウンド",
    questionnaire_ai_block: "AIラウンド",
    questionnaire_preference: "次に同じような課題をやるなら、どのファシリテーターがよいですか？",
    questionnaire_preference_none: "なし",
    questionnaire_preference_human: "人間",
    questionnaire_preference_ai: "AI",
    questionnaire_comment: "自由記述(任意)",
    questionnaire_comment_placeholder: "ディスカッション中に気づいたことなど...",
    questionnaire_submit: "アンケートを送信",
    questionnaire_incomplete: "すべての項目に回答してから送信してください。",
    questionnaire_saved: "回答を記録しました。ご協力ありがとうございました。",
    scale_low: "全くそう思わない",
    scale_high: "強くそう思う",
  },
} as const;

export type TranslationKey = keyof (typeof translations)["en"];

interface LanguageContextValue {
  language: Language;
  setLanguage: (language: Language) => void;
}

const LanguageContext = createContext<LanguageContextValue>({
  language: "en",
  setLanguage: () => undefined,
});

export function LanguageProvider({ children }: { children: ReactNode }) {
  const [language, setLanguage] = useState<Language>(() => {
    try {
      return window.localStorage.getItem(STORAGE_KEY) === "ja" ? "ja" : "en";
    } catch {
      return window.navigator.language.toLowerCase().startsWith("ja") ? "ja" : "en";
    }
  });

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, language);
    } catch {
      // Keep the in-memory language when browser storage is unavailable.
    }
  }, [language]);

  return <LanguageContext.Provider value={{ language, setLanguage }}>{children}</LanguageContext.Provider>;
}

export function useLanguage() {
  return useContext(LanguageContext);
}

export function useT() {
  const { language } = useLanguage();
  return (key: TranslationKey, vars?: Record<string, string | number>) => {
    let text: string = translations[language][key] ?? translations.en[key];
    if (vars) {
      for (const [name, value] of Object.entries(vars)) {
        text = text.replace(`{${name}}`, String(value));
      }
    }
    return text;
  };
}
