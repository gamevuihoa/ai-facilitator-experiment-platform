"""Role-aware group questionnaire definitions and versioning."""

QUESTIONNAIRE_VERSION = "2026-07-19.v5"
CONSENT_VERSION = "2026-07-24.v6"

LIKERT_MIN = 1
LIKERT_MAX = 5


def _item(
    item_id: str,
    construct: str,
    ja: str,
    en: str,
    source: str,
    *,
    original: bool = False,
    reverse: bool = False,
) -> dict[str, object]:
    return {
        "id": item_id,
        "construct": construct,
        "ja": ja,
        "en": en,
        "source": source,
        "original": original,
        "reverse": reverse,
    }


COMMON_ITEMS: list[dict[str, object]] = [
    _item(
        "q01_opinion_reflected", "opinion_reflection",
        "私自身の意見は、グループの最終回答に反映されている。",
        "My own opinions are reflected in the group's final answer.",
        "Original item for this study; informed by the Habermas Machine's objective opinion-reflection analysis.",
        original=True,
    ),
    _item(
        "q02_author", "ownership",
        "私は、グループの最終回答の作成者の一人だと感じる。",
        "I feel that I am one of the authors of the group's final answer.",
        "Adapted from Avey et al. (2009), Psychological Ownership Questionnaire (self-identity/belongingness).",
    ),
    _item(
        "q03_contributor", "ownership",
        "最終回答の中身の主要な部分は、私のアイデアだ。",
        "The main parts of the final answer are my ideas.",
        "Adapted from Avey et al. (2009), Psychological Ownership Questionnaire (self-investment).",
    ),
    _item(
        "q04_accountable", "ownership",
        "私は、グループの最終回答に対して責任を感じる。",
        "I feel responsible for the group's final answer.",
        "Adapted from Avey et al. (2009), Psychological Ownership Questionnaire (accountability).",
    ),
    _item(
        "q05_control", "autonomy",
        "議論の方向性を、自分でコントロールできていた。",
        "I was able to control the direction of the discussion.",
        "Original item for this study, measuring autonomy in the discussion task.",
        original=True,
    ),
    _item(
        "q06_intention_aligned", "autonomy",
        "最終回答は、私自身の意図や意見と合っている。",
        "The final answer matches my own intentions and opinions.",
        "Original item for this study, measuring alignment between the outcome and personal intent.",
        original=True,
    ),
    _item(
        "q07_made_by_us", "agency",
        "意思決定は、人間のメンバーである私たち自身で行った。",
        "We, the human members, made the decisions ourselves.",
        "Adapted from Tapal et al. (2017), Sense of Positive Agency (control/authorship).",
    ),
    _item(
        "q08_went_along", "agency",
        "結論を作るというより、ただ流れに従っていると感じることが多かった。",
        "I often felt that I was merely following the flow rather than shaping the conclusion.",
        "Adapted from Tapal et al. (2017), Sense of Negative Agency.",
        reverse=True,
    ),
    _item(
        "q09_comfortable", "comfort",
        "自分の意見を安心して発言できた。",
        "I felt safe expressing my opinions.",
        "Original item for this study, measuring psychological comfort while speaking.",
        original=True,
    ),
    _item(
        "q10_heard", "feeling_heard",
        "自分の意見が聞かれ、理解されたと感じた。",
        "I felt that my opinions were heard and understood.",
        "Translated from Parisi et al. (2026): feeling heard and understood during the discussion.",
    ),
    _item(
        "q11_satisfied", "satisfaction",
        "議論の結果に満足している。",
        "I am satisfied with the outcome of the discussion.",
        "Translated from Parisi et al. (2026): satisfaction with the discussion outcome.",
    ),
    _item(
        "q12_effective", "group_effectiveness",
        "グループは効果的に協力できた。",
        "The group worked together effectively.",
        "Translated from Parisi et al. (2026): group effectiveness.",
    ),
]

AI_ITEMS: list[dict[str, object]] = [
    _item(
        "q13_ai_elicitation", "ai_information_elicitation",
        "Cは、全員が意見を出すことを助けた。",
        "C helped everyone contribute their opinions.",
        "Adapted from Alsobay et al. (2025), facilitator effectiveness (information elicitation).",
    ),
    _item(
        "q14_ai_productivity", "ai_productivity",
        "Cによって、グループの議論はより生産的になった。",
        "C made the group discussion more productive.",
        "Translated from Parisi et al. (2026): LLM mediator productivity.",
    ),
    _item(
        "q15_ai_synthesis", "ai_synthesis",
        "Cは、出された意見を整理してまとめることに役立った。",
        "C helped organize and synthesize the opinions that were shared.",
        "Adapted from Alsobay et al. (2025), facilitator effectiveness (synthesis).",
    ),
    _item(
        "q16_ai_distraction", "ai_distraction",
        "Cの発言は議論の妨げになった。",
        "C's comments interfered with the discussion.",
        "Adapted from Alsobay et al. (2025), facilitator distraction.",
        reverse=True,
    ),
    _item(
        "q17_ai_reliance", "ai_reliance",
        "私はCに頼りすぎた。",
        "I relied too much on C.",
        "Original item for this study, measuring over-reliance on the AI facilitator.",
        original=True,
        reverse=True,
    ),
    _item(
        "q18_ai_shaped", "opinion_reflection",
        "最終回答は、私たち自身のアイデアよりもCの枠組みを強く反映している。",
        "The final answer reflects C's framing more strongly than our own ideas.",
        "Original subjective item for this study, informed by Parisi et al. (2026) on algorithmic steering.",
        original=True,
        reverse=True,
    ),
]


def items_for_block(block: str) -> list[dict[str, object]]:
    if block == "human_only":
        return list(COMMON_ITEMS)
    if block == "ai":
        return [*COMMON_ITEMS, *AI_ITEMS]
    raise ValueError(f"Unknown questionnaire block: {block}")


def required_item_ids(block: str) -> set[str]:
    return {str(item["id"]) for item in items_for_block(block)}


def blocks_for_role(role: str) -> tuple[str, ...]:
    if role in {"A", "B"}:
        return ("human_only", "ai")
    if role == "C":
        return ("human_only",)
    raise ValueError(f"Unknown participant role: {role}")


def questionnaire_includes_c(version: str) -> bool:
    """Keep historical v4 groups on their original A/B-only protocol."""
    return version == QUESTIONNAIRE_VERSION


def items_for_condition(condition: str) -> list[dict[str, object]]:
    """Compatibility helper used by simulation-only code."""
    return items_for_block("ai" if condition == "facilitator" else "human_only")
