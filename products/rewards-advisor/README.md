# products/rewards-advisor

Rewards Advisor will recommend the best rewards or loyalty options for a user, based on (synthetic)
spending patterns and programme rules, with an explanation for each recommendation.

Status: phases 0, 1 and 1b built (see [`docs/plan.md`](../../docs/plan.md)); rules results in
[`docs/rules-results.md`](docs/rules-results.md), the wallet optimiser in
[`docs/wallet-results.md`](docs/wallet-results.md). The existing app and what I port or drop:
[`docs/current-state.md`](docs/current-state.md).

Deploy unit: [ADR 0029](../../docs/decisions/0029-rewards-isolation.md); setup steps in
[`docs/deploy.md`](docs/deploy.md). Run it locally: `uv run uvicorn --factory rewards_advisor.app:create_app --port 8002`.
