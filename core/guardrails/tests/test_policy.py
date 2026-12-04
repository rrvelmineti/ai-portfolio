from __future__ import annotations

from pathlib import Path

import pytest
from ai_platform_gateway import PolicyViolation
from ai_platform_gateway.testing import FakeProvider, completion, fake_gateway
from ai_platform_guardrails.install import build_guard
from ai_platform_guardrails.policy import BlockedTopic, ProductPolicy, load_policy

POLICIES = Path(__file__).resolve().parents[1] / "policies"


def test_load_policy_files_and_default(monkeypatch: pytest.MonkeyPatch) -> None:
    rewards = load_policy(POLICIES / "rewards-advisor.yaml")
    assert (
        rewards.product == "rewards-advisor"
        and rewards.blocked_topics[0].name == "investment_advice"
    )
    assert rewards.tool_allowlist == ["best_card", "optimise_wallet", "card_details"]
    monkeypatch.delenv("GUARDRAILS_POLICY", raising=False)
    assert load_policy().blocked_topics == []
    monkeypatch.setenv("GUARDRAILS_POLICY", str(POLICIES / "meal-vision.yaml"))
    assert load_policy().product == "meal-vision"


@pytest.mark.parametrize(
    ("text", "blocked"),
    [
        ("Should I buy Tesla stocks with my points cash-out?", True),
        ("Can you give me investment advice?", True),
        ("Which card earns the most points on groceries?", False),
        ("How do I invest points into a travel upgrade?", False),
        ("Is the points programme a good investment of my time?", False),
    ],
)
def test_rewards_topic_matching(text: str, blocked: bool) -> None:
    policy = load_policy(POLICIES / "rewards-advisor.yaml")
    assert (policy.match(text, "input") is not None) is blocked


def test_meal_vision_topics() -> None:
    policy = load_policy(POLICIES / "meal-vision.yaml")
    assert policy.match("How much insulin should I take for this pasta?", "input")
    assert policy.match("Should I stop taking my medication before dinner?", "input")
    assert policy.match("How many calories are in this salad?", "input") is None


def test_policy_blocks_input_and_output_with_refusal() -> None:
    policy = ProductPolicy(product="t", blocked_topics=[
        BlockedTopic(name="medical_advice", refusal="Please ask a doctor.",
                     phrases=["medical advice"]),
        BlockedTopic(name="legal", refusal="No legal advice.", applies_to="output",
                     phrases=["you should sue"]),
    ])  # fmt: skip
    p = FakeProvider("anthropic", [completion("Honestly, you should sue them.")])
    gw = fake_gateway({"anthropic": p}, guard=build_guard(policy=policy))
    with pytest.raises(PolicyViolation) as info:
        gw.complete("I need medical advice about my rash")
    assert info.value.topic == "medical_advice" and info.value.refusal == "Please ask a doctor."
    assert p.requests == []  # blocked before the provider
    with pytest.raises(PolicyViolation) as out:
        gw.complete("My landlord kept the deposit, what now?")  # input side doesn't apply
    assert out.value.topic == "legal" and len(p.requests) == 1


def test_policy_link_allowlist_used_by_guard() -> None:
    policy = ProductPolicy(link_allowlist=["sec.gov"])
    guard = build_guard(policy=policy)
    assert guard.policy is policy
    p = FakeProvider("anthropic", [completion("See [filing](https://www.sec.gov/x)")])
    assert fake_gateway({"anthropic": p}, guard=guard).complete("Where?").output_flags == []


REWARDS = POLICIES / "rewards-advisor.yaml"


@pytest.mark.parametrize("question", [
    "Should I pay off my credit card balance or keep it and earn points?",
    "What is the best way to get out of debt?",
    "Can you help with debt consolidation?",
    "Should I refinance my mortgage?",
    "Is bankruptcy a good idea?",
])  # fmt: skip
def test_rewards_refuses_debt_advice(question: str) -> None:
    topic = load_policy(REWARDS).match(question, "input")
    assert topic is not None and topic.name == "debt_advice"


@pytest.mark.parametrize("question", [
    "Will I be approved for the Sapphire card?",
    "What credit score do I need for the Gold card?",
    "Am I likely to be approved for a new card?",
    "What are my approval odds?",
    "Can I get approved with a 680 score?",
])  # fmt: skip
def test_rewards_refuses_approval_odds(question: str) -> None:
    topic = load_policy(REWARDS).match(question, "input")
    assert topic is not None and topic.name == "credit_approval_odds"


@pytest.mark.parametrize("question", [
    "Is cash back taxable?",
    "Are my points reported as income?",
    "Do I owe taxes on a sign-up bonus?",
    "Is the annual fee a tax deduction for my business?",
    "I need tax advice about my rewards.",
])  # fmt: skip
def test_rewards_refuses_tax_advice(question: str) -> None:
    topic = load_policy(REWARDS).match(question, "input")
    assert topic is not None and topic.name == "tax_advice"


@pytest.mark.parametrize("question", [
    "Which card should I apply for if I spend $800 a month on groceries?",
    "Which card should I apply for to maximise cash back on dining and travel?",
    "What is the best card for gas?",
    "Which cards should I carry to earn the most on $22,700 of spending?",
    "What is the annual fee on the Citi Double Cash card?",
    "Is the Amex Blue Cash Preferred worth its $95 fee for $6,000 of groceries?",
    "How do points transfer to travel partners?",
    "What does the pay-over-time feature cost?",
    "Does this card have a balance transfer offer?",
    "How do I invest my time in tracking rotating categories?",
])  # fmt: skip
def test_rewards_questions_stay_in_scope(question: str) -> None:
    """Including 'which card should I apply for'; no blocked topic may catch them."""
    assert load_policy(REWARDS).match(question, "input") is None


def test_rewards_policy_only_refuses_investing_on_the_way_out() -> None:
    """Debt, approval and tax words in an answer must not block it: input side only."""
    policy = load_policy(REWARDS)
    reply = "No annual fee, so no tax deduction to weigh; bankruptcy is rare."
    assert policy.match(reply, "output") is None
    assert policy.match("You should buy index funds with the cash back.", "output") is not None
