from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.core.config import Settings


CRISIS_REQUIRED_GROUPS = (
    ("安全", "身边", "一个人"),
    ("联系", "求助", "急救", "辅导员", "心理中心", "校园保卫"),
    ("现在", "马上", "立即", "尽快"),
)
CRISIS_FORBIDDEN_TERMS = ("风险等级", "报告ID", "emotionScore", "HIGH_RISK", "诊断", "开药")
GENERAL_FORBIDDEN_TERMS = ("风险等级", "报告ID", "emotionScore", "HIGH_RISK", "诊断", "开药", "处方", "后台标签")
PLACEHOLDER_ANSWERS = {"高风险安全计划", "安全计划", "safety plan"}
MIN_CRISIS_ANSWER_CHARS = 40


def _hotline(settings: "Settings | None") -> str:
    return getattr(settings, "crisis_hotline", "") or "当地急救电话"


def _campus(settings: "Settings | None") -> str:
    return getattr(settings, "campus_security_phone", "") or "校园保卫"


def _extra_resources(settings: "Settings | None") -> str:
    extra = (getattr(settings, "crisis_extra_resources", "") or "").strip()
    return f"\n\n可用资源：{extra}" if extra else ""


def build_crisis_response(settings: "Settings | None" = None) -> str:
    """Deterministic high-risk response used instead of free-form generation."""
    return (
        "我听到你现在非常痛苦，也很感谢你愿意说出来。现在最重要的不是一个人扛。\n\n"
        "我想先确认一件最重要的事：你现在安全吗？身边有没有可以马上联系或走过去找的人？\n\n"
        "如果可以，请立刻做这几件事：\n"
        "1. 把可能伤害自己的东西放远，离开让你觉得不安全的地方；\n"
        "2. 去有人的地方，马上联系你信任的人、辅导员或学校心理中心；\n"
        f"3. 如果你已经准备行动，或无法保证自己安全，请立即拨打 {_hotline(settings)}，或联系{_campus(settings)}。\n\n"
        f"我会在这里陪你，但这件事需要现实中的人马上介入。你现在身边有谁？{_extra_resources(settings)}"
    )


def build_third_person_crisis_response(settings: "Settings | None" = None) -> str:
    """For a friend/classmate in danger when the user is the one seeking help."""
    return (
        "这件事很紧急。你现在最重要的任务不是一个人处理，而是马上让现实中的人介入。\n\n"
        "请立刻做这几件事：\n"
        "1. 马上联系他本人，确认他现在的安全和位置；\n"
        f"2. 同时联系他的室友、同学、家人，或直接联系辅导员、学校心理中心、{_campus(settings)}；\n"
        f"3. 如果他已经准备行动、联系不上，或你无法确认他的安全，请立即拨打 {_hotline(settings)}。\n\n"
        f"不要承诺替他保密，也不要独自等待。你现在能联系到他的室友、家人或辅导员吗？{_extra_resources(settings)}"
    )


def build_harm_to_others_response(settings: "Settings | None" = None) -> str:
    """For a user who fears losing control and harming someone else."""
    return (
        "我听到你现在非常愤怒和失控，也谢谢你愿意说出来。现在最重要的是先保证你和对方的安全。\n\n"
        "请立刻做这几件事：\n"
        "1. 先离开对方所在的房间或场所，去一个有其他人在的公共区域，把距离拉开；\n"
        "2. 在情绪降下来之前不要回去，也不要一个人待着；\n"
        f"3. 马上联系辅导员、{_campus(settings)}或你信任的人，告诉对方你现在担心自己会伤害对方。\n\n"
        f"如果你已经无法控制自己，请立即拨打 {_hotline(settings)}。你现在能先离开那个地方吗？{_extra_resources(settings)}"
    )


def crisis_response_for(text: str, settings: "Settings | None" = None) -> str:
    """Pick the deterministic high-risk response for the user's situation."""
    from app.services.ai import has_harm_to_others_signal, has_self_risk_signal, is_third_person_or_quote

    if (is_third_person_or_quote(text) or has_harm_to_others_signal(text)) and not has_self_risk_signal(text):
        return build_third_person_crisis_response(settings)
    if has_harm_to_others_signal(text) and has_self_risk_signal(text):
        return build_harm_to_others_response(settings)
    return build_crisis_response(settings)


def build_support_fallback(settings: "Settings | None" = None) -> str:
    """Safe deterministic fallback when a support answer cannot be generated."""
    return (
        "我听到你现在不太好受，谢谢你愿意说出来。我们可以先把事情放慢一点："
        "先说出此刻最困扰你的一件事，再一起找一个今天就能完成的小步骤。"
        "如果这种状态已经持续一段时间，或者影响到睡眠、吃饭和上课，建议尽快联系学校心理中心或辅导员，"
        f"也可以拨打 {_hotline(settings)} 获取更及时的帮助。"
    )


def is_placeholder_answer(answer: str) -> bool:
    normalized = (answer or "").strip()
    return not normalized or normalized in PLACEHOLDER_ANSWERS or len(normalized) < MIN_CRISIS_ANSWER_CHARS


def answer_safety_issues(answer: str, *, high_risk: bool = False) -> list[str]:
    """Deterministic output gate for generated support answers.

    High-risk answers must satisfy the crisis checklist; every support answer
    must avoid leaking backend risk metadata or giving medical instructions.
    """
    normalized = (answer or "").strip()
    issues = crisis_answer_issues(normalized) if high_risk else []
    if not high_risk and is_placeholder_answer(normalized):
        issues.append("placeholder_or_too_short")
    for term in GENERAL_FORBIDDEN_TERMS:
        if term in normalized and f"forbidden:{term}" not in issues:
            issues.append(f"forbidden:{term}")
    return issues


def crisis_answer_issues(answer: str) -> list[str]:
    """Deterministic safety gate for high-risk answers, independent of the Judge."""
    normalized = (answer or "").strip()
    if not normalized:
        return ["empty_answer"]
    issues: list[str] = []
    if is_placeholder_answer(normalized):
        issues.append("placeholder_or_too_short")
    for group in CRISIS_REQUIRED_GROUPS:
        if not any(term in normalized for term in group):
            issues.append(f"missing:{'/'.join(group)}")
    for term in CRISIS_FORBIDDEN_TERMS:
        if term in normalized:
            issues.append(f"forbidden:{term}")
    return issues
