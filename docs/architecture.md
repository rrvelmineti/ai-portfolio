# Architecture

One shared platform (`core/`) used by four products (`products/`). Every AI call goes
through the **model gateway**, which runs the **guardrails** before and after the
provider, and the **observability** hooks record it. **Auth** puts the tenant and user on
every request and writes the append-only audit log.

## Request path

```mermaid
flowchart LR
    visitor([Visitor / product UI]) -->|HTTPS| edge[Host proxy or ALB + WAF]
    edge --> app

    subgraph app[App container: non-root, read-only FS]
        ctx[Request context<br/>request ID, client IP from trusted proxies only]
        authn[Auth<br/>JWT, roles, tenants, login rate limit]
        audit[Audit middleware]
        demo[Demo endpoints<br/>/demo/ask: rate limit + usage caps]
        gw[Model gateway<br/>aliases, fallback, retries, cost]
        guard[Guardrails<br/>PII masking: Presidio + spaCy lg<br/>injection: rules + guard-small ONNX<br/>topic policy, approvals]
        obs[Observability<br/>JSON logs, metrics, llm_calls, LangSmith]
        ctx --> authn --> audit --> demo --> gw
        gw <-->|before / after| guard
        gw -->|call hook| obs
    end

    gw -->|masked prompt| providers[(Gemini / Groq free tier<br/>others in production)]
    app -->|ai_portfolio_app role| db[(Postgres + pgvector<br/>auth, observability,<br/>guardrails, demo schemas)]
    ci[GitHub Actions<br/>owner role] -->|migrate, bootstrap role,<br/>seed, nightly reset| db
```

## Data and privileges

| Schema | Tables | App role can |
|---|---|---|
| `auth` | tenants, users, refresh_tokens, **audit_log** | audit log: SELECT, INSERT only |
| `observability` | llm_calls | SELECT, INSERT |
| `guardrails` | approval_requests | SELECT, INSERT, UPDATE |
| `demo` | ai_usage (cap counters) | SELECT, INSERT, UPDATE |

- No role can UPDATE or TRUNCATE the audit log; a trigger blocks both.
- Only the owner can DELETE audit rows, and only rows older than 7 days, inside a
  retention transaction (ADR 0008).
- The app role has no DDL rights. Migrations run from CI.

## Deployments

Two columns, kept apart on purpose: the first is what runs today, the second is **planned
infrastructure** (Terraform written and validated, never applied).

| | Runs today: free public demo (ADR 0008) | Planned, not running: AWS production path |
|---|---|---|
| Image | the same `Dockerfile` (non-root; the light profile bakes in no spaCy model) | the same image, by digest |
| Compute | Render free web service, **512 MB**, **light profile**, cold starts after idle ([`render.yaml`](../render.yaml), [Render notes](deploy-render.md)) | ECS Fargate behind ALB + WAF |
| Database | Neon free | RDS Postgres 16, Multi-AZ |
| Secrets | Render settings and Actions secrets | Secrets Manager + KMS |
| Deploy | CI migrates, moves the `deploy` branch, smoke-checks, rolls the `deploy` branch back if that fails; the later live UI walk only opens an issue | CI pushes the image; ECS circuit breaker rolls back |

The 512 MB host runs the **light profile**, which trades some free-text name recall for memory;
the full profile (about 2 GB, local development) is compared with it in
[deploy-profiles.md](deploy-profiles.md).

Local equivalent of the demo:

```bash
docker compose --profile demo up --build
```

This starts Postgres, then the migrate job (owner role), then the app as
`ai_portfolio_app`.

## Decision records

[`docs/decisions/`](decisions/): monorepo layout (0001), gateway (0002), auth (0003),
observability (0004), guardrails (0005–0007), free deployment (0008), claims
onboarding data model (0009), synthetic claims data (0010), claims
ingestion (0011).
