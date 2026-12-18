# inference.net backend plan (2026-12-18)

Goal: run our models (deepseek, gpt-mini, ...) on inference.net instead of OpenRouter,
for both `claude-or deepseek` and `claude-or --subagents`, and let `claude-or deepseek`
carry the subagent types too. Fallback (OpenRouter <-> inference.net) comes later.

## Facts checked (2026-12-18, with INFERENCENET_API_KEY)
- `https://api.inference.net/v1/messages` is Anthropic-compatible (Bearer or x-api-key).
- `/v1/models` lists context_length / max_completion_tokens per model, and serves
  deepseek-v4.1-flash-1214, gpt-6-luna, moonshotai/kimi-k3.1-pro, glm-5.3-flash,
  claude-haiku-4-5 (classifier).
- `output_config.effort` works (deepseek none/low/max: 2/215/469 output tokens).
- A `provider` key is refused (400), so OpenRouter extras must be stripped.

## Steps
1. Backend `inference` (`inference:<model>` prefix): base `https://api.inference.net`,
   key `INFERENCENET_API_KEY`, effort in `output_config`, classifier `claude-haiku-4-5`,
   limits from `/v1/models` (cached a day), pass-through proxy for the status line (tokens).
2. `--inference` flag (or `CLAUDE_OR_INFERENCE=1`): map an OpenRouter alias/ID through the
   `INFERENCE_IDS` table to its inference.net ID; OpenRouter pins dropped.
   Flag + unmapped model = error; env default + unmapped = note, stays on OpenRouter.
3. Router routes carry `upstream` + upstream `model`; `--subagents --inference` sends
   subagents to inference.net (no `provider`, effort in output_config).
4. `claude-or <model> --subagents`: main session as usual, plus `--agents`/modelPicker;
   the proxy always runs and sends a request whose model is in ROUTES to that route,
   everything else to the main backend. No CLAUDE_CODE_SUBAGENT_MODEL then.
5. Tests, `.env.example`, header docs, CLAUDE.md, changelog, skill doc.

## TODO (later): fallback
- OpenRouter <-> inference.net fallback: on 402/429/5xx from one host, retry the same
  request on the other under its mapped ID (INFERENCE_IDS, reversed for the other way).
- Needs the proxy running whenever fallback is on (it already has `send_route` for
  either host); strip/restore OpenRouter extras (`provider`, `reasoning`) per host.
- Pick the order with a knob (e.g. `CLAUDE_OR_FALLBACK=inference,openrouter`).
- Motivation: 2026-12-18 OpenRouter returned 402 (out of credits) mid-test.
