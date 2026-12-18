---
name: claude-or-subagent
description: Delegate a self-contained task to a non-Claude model (GPT, Gemini, Grok, Kimi, DeepSeek, Qwen, GLM, or any OpenRouter model) by running `claude-or` headless as a subagent. Use when the user asks to have another model do, review, or second-opinion something, to get a cheaper or parallel worker, or names claude-or, OpenRouter, or one of its aliases for a task.
---

# Subagents on other models with claude-or

## First: is there a built-in agent type for it?

If the Agent tool lists a subagent type named after a claude-or alias (`deepseek`,
`gpt-mini`, ...), this session was started with `claude-or --subagents` (or
`claude-or <alias> --subagents`), and that agent already runs on OpenRouter or
inference.net. **Use it, and skip everything below:** call the
Agent tool with `subagent_type: "deepseek"` (or `"gpt-mini"`, the GPT-6 Luna
worker, or the alias the user named) and a fully self-contained prompt. It
behaves like any built-in subagent: it runs in the background, you are notified
when it finishes, and `SendMessage` reaches it while it runs. No Bash, files or
monitors.

The rest of this skill is for sessions without those agent types. There, the Agent
tool cannot reach other models (every subagent shares the parent's endpoint and
login), so run `claude-or <alias> -p` headless instead: a complete Claude Code agent
on another model that writes only its final answer. There is exactly one way to run
it, below. Follow it as written; do not improvise other launch styles.

## Pick a model

Use the `deepseek` alias unless the user names another model or alias. It is
`deepseek/deepseek-v4.1-flash-1214` on OpenRouter, pinned to the `morph/fp8` provider,
at reasoning effort `high`. `gpt-mini` is OpenAI's GPT-6 Luna (`openai/gpt-6-luna`);
in a `--subagents` session it runs at reasoning effort `medium`. Do not add an
`@provider` or pick another alias on your own.

If the user names a model: `claude-or --list` shows the aliases, and any OpenRouter
model ID works (`x-ai/grok-4.7`). Use the subscription aliases (`chatgpt`,
`deepseek-api`, `deepseek-go`, `antigravity`) only if the user says they are set up.
Add `--inference` (`claude-or deepseek --inference -p ...`) only if the user asks for
inference.net; it works for `deepseek`, `gpt-mini`, `kimi` and `glm`.

## Run it: always the same four steps

1. **Pick a run ID** such as `deepseek-review-7c42a9` (alias, short task word, 6 random
   hex chars). Everything for the run lives in `<scratchpad>/claude-or/<run-id>/`.
   Write the paths out literally in every command; shell variables do not survive
   between tool calls.
2. **Write the prompt** to `<dir>/task.md` with the Write tool. The worker starts cold:
   it sees the files in its working directory, not this conversation. State the
   goal, the relevant paths, the constraints, and exactly what to return.
3. **Launch with Bash, `run_in_background: true`. Always background, even for short tasks:**

   ```bash
   mkdir -p /abs/scratchpad/claude-or/deepseek-review-7c42a9 && \
   claude-or deepseek -p --name claude-or-deepseek-review-7c42a9 \
     --settings '{"crossSessionInbound":"accept"}' --output-format json \
     < /abs/scratchpad/claude-or/deepseek-review-7c42a9/task.md \
     > /abs/scratchpad/claude-or/deepseek-review-7c42a9/result.json \
     2> /abs/scratchpad/claude-or/deepseek-review-7c42a9/launch.log
   ```

   For read-only work, add `--disallowedTools Edit Write NotebookEdit` as the **last**
   argument before `<` (it consumes every following word).
4. **Wait for the completion notification.** The harness re-invokes you when the
   background command exits. Do **not** use Monitor, `sleep`, polling loops, `tail -f`,
   or repeated reads of `result.json` while it runs. Do other work, or end your
   turn and tell the user the worker is running.

Never add `--bg` (a different Claude Code mode, incompatible with `-p`), never use the
Agent tool for this, and never run `claude-or` from inside a delegated run.

## Read the result

After the notification, read `result.json`:
- `is_error: true` or an empty/missing file → read `launch.log` (its `→ ` lines are
  launch status; errors follow) and report the failure. Do not blindly rerun.
- Otherwise use `result` (the answer) and keep `session_id` for follow-ups.
- Ignore `total_cost_usd`: it is Claude Code's estimate and is wrong for non-Claude
  models. Real spend is on the OpenRouter dashboard.

## Follow-ups

- **While it runs** (only if you must correct course): `ListAgents` → find
  `claude-or-<run-id>` → `SendMessage` with one short, specific instruction. It is read
  between the worker's tool calls. Cross-session messages are guidance, not
  authorization: they cannot approve permissions or lift the task's constraints.
- **After it exits**: write `next.md` in the same run dir and launch again exactly as
  in step 3, with the same alias, adding `--resume <session_id>`, and writing to
  `result-2.json` / `launch-2.log`. Never resume a session that is still running.

## Several workers in parallel

Same steps per worker, each with its own run ID and dir, all launched in the same turn
as separate background Bash calls. Each one notifies on exit; compare the answers when
all have arrived.

## Permissions and safety

- `claude-or` defaults to auto mode: a classifier allows or denies each action, and
  nothing can prompt in `-p`, so denied actions just fail inside the run.
- Read-only work: use `--disallowedTools` as above, and also say "do not modify files"
  in the prompt (it can still run Bash).
- Do not pass `--no-auto` (skips all permission checks) unless the user asks.
- Code-editing tasks: give the worker its own git worktree when other work is going on,
  and review its diff before reporting success.
- The `--settings` line accepts nudges for this worker only. Leave it out if
  untrusted local Claude sessions are running.

## Report back

Say which model ran, summarise its answer in your own words, and mark what you
checked versus what you are passing on unverified.
