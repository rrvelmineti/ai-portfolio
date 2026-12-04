# 0035 · Tool calling in the gateway: one provider per attempt, restart on failure

Status: accepted

## Context

The Rewards agent (phase 2) answers questions by calling the rules engine as tools. The gateway had no
tool support: `CompletionRequest` had no tools, `Message` only had user and assistant roles, and the
LangChain adapter said tool calling was unsupported. A spike (Gemini `gemini-3.5-flash-lite` and Groq
`gpt-oss-120b`, through the shared OpenAI-compatible helper) found:

- Both providers return valid tool calls through the existing helper.
- Gemini returns an opaque `extra_content` (a thought signature) on every tool call and answers `400`
  if the next turn does not send it back. Groq has no such field.
- Either provider may follow a tool result with another tool call, so the loop needs several rounds.

## Decisions

1. **Types.** `ToolSpec` (name, description, JSON Schema), `ToolCall` (id, name, parsed and raw
   arguments, provider, opaque `extras`), `Message.tool_calls` and `role="tool"`, `CompletionResult.tool_calls`.
   `complete(..., tools=, tool_choice=)` is additive; nothing changes for callers that pass no tools.
2. **Extras are opaque, echoed, and tagged.** The adapter keeps every field of a tool call it does not
   understand, and sends it back unchanged to the provider that produced it. The gateway tags each call
   with its provider and an adapter drops extras tagged for another provider. Extras are never logged or shown.
3. **A conversation with tool calls is pinned to the provider that made them.** The gateway raises
   instead of failing over mid-conversation. `only_providers=` restricts a call's chain.
4. **Fallback restarts the whole answer.** `run_tool_loop` runs every round of an attempt on one provider.
   If that provider fails in any round, the question starts again from the beginning on the next
   provider of the alias's chain. Errors a restart cannot fix (bad request, guardrail block, policy
   refusal, a usage cap refusing the call) are raised at once.
5. **Arguments are validated** against each tool's schema (a strict subset: type, enum, bounds, required,
   no unknown keys, arrays, nested objects). A malformed call gets one corrective message per attempt
   (the tool results say what was wrong and nothing runs); a second drops the attempt and restarts on
   the next provider. When every provider has been dropped the answer fails with `ToolLoopFailed`.
6. **Bounded.** At most `max_rounds` (default 4) rounds of tool calls, then one final call with
   `tool_choice="none"`; a model that still asks for tools drops the attempt.
7. **The user's text is scanned once.** Round one runs the injection check on the question; later
   rounds add only the product's own tool results, so they run with `injection="off"`. PII masking still
   applies to user and assistant text on every round; a tool result is not masked (it is the product's
   data). The guardrails guard now keeps tool fields when it rebuilds a masked message.
8. **Counters per provider** (`LoopStats`): attempts, answered, dropped (restarts), model calls, tool
   rounds, corrective retries, tokens, cost, per-call and per-answer latency. The eval reports them.
9. **Record and replay.** `RecordingProvider` wraps a real provider and appends each response to a JSONL
   file; `ReplayProvider` answers from it with no key and no network. Requests are matched by a hash of
   what the model sees (extras and timeouts excluded). A miss raises `ReplayMiss`, an `InvalidRequest`,
   so it is neither retried nor failed over: re-record.
10. **Anthropic and Bedrock adapters refuse tools** (`NotSupported`), so a chain that includes them skips
    those entries for a tool request. Adding them is separate work.

## Consequences

- Claims calls `complete()` without tools and is unchanged in behaviour, but the change is in `core/`,
  so it redeploys the Claims demo once.
- A restart repeats earlier tool calls. That is safe because the tools are deterministic reads.
- Calls that fail inside a round are not counted as model calls (no tokens came back); the gateway's own
  retries are visible in its per-call log lines.
- A malformed call is judged by the schema alone, not by meaning: a valid but wrong card id reaches the
  tool, which answers with an error the model can read.
