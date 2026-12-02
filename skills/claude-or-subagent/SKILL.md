---
name: claude-or-subagent
description: Delegate a self-contained task to a non-Claude model (GPT, Gemini, Grok, Kimi, DeepSeek, Qwen, GLM, or any OpenRouter model) by running `claude-or` headless as a subagent. Use when the user asks to have another model do, review, or second-opinion something, to get a cheaper or parallel worker, or names claude-or, OpenRouter, or one of its aliases for a task.
---

# Subagents on other models with claude-or

`claude-or` launches Claude Code against OpenRouter (or a ChatGPT/DeepSeek/OpenCode
subscription). Run with `-p` it is a complete headless Claude Code agent: it has its own
tools, works in the current directory, and prints only its final answer. That makes it a
subagent you start with Bash.

The built-in Agent tool cannot do this: every Agent-tool subagent shares the parent's
endpoint and credentials, so its `model:` only picks among the parent's models.

## Pick a model

Use the `deepseek` alias (the default DeepSeek one, on OpenRouter) unless the user
names another model or alias. Pick something else only when the user asks for it,
for example a second opinion from a named model.

Run `claude-or --list` for the current aliases. Any OpenRouter model ID also works
(`x-ai/grok-4.7`), as does `alias@provider` to pin an OpenRouter provider. Only use the
subscription aliases (`chatgpt`, `deepseek-api`, `deepseek-go`) if the user has said
those are set up; `claude-or --doctor` shows what is configured.

## Run it

Write the prompt to a file and pipe it in. This avoids shell quoting problems with long
or multi-line prompts:

```bash
task="$(mktemp)"   # or a file in your scratchpad directory
cat > "$task" <<'EOF'
<self-contained task: goal, relevant paths, constraints, what to return>
EOF
claude-or deepseek -p --output-format json < "$task" 2>/dev/null \
  | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(d["session_id"]); print(d["result"])'
```

- `--output-format json` returns `result`, `is_error`, `session_id`, `num_turns`.
  `total_cost_usd` is Claude Code's own estimate and is wrong for non-Claude models;
  real spend is on the OpenRouter dashboard. Use `--output-format text` for just the answer.
- stderr carries `→ ` launch status lines and model warnings; drop it with `2>/dev/null`
  unless the run fails, then rerun without it to see why.
- The run starts cold. It sees the files in its working directory, not this conversation,
  so the prompt must state everything it needs and what to return.
- Follow-up in the same conversation: `claude-or <alias> -p --resume <session_id> < next.md`
  (same alias).

## Permissions and safety

- `claude-or` defaults to auto mode: a Haiku classifier allows or denies each action,
  and nothing can prompt in `-p` mode, so denied actions just fail inside the run.
- Read-only work (reviews, research, questions): add
  `--disallowedTools Edit Write NotebookEdit` so it cannot change files (the flag takes
  every word after it, so put it last, before the `< file` redirect). It can still
  run Bash, so say "do not modify files" in the prompt too.
- Do not pass `--no-auto` (skips all permission checks) unless the user asks for it.
- Tasks that edit code: give the run its own git worktree or directory when other work
  is going on, and review its diff before reporting success. Treat its output as a
  claim to verify, not as fact.
- Never delegate from inside a delegated run (no `claude-or` calling `claude-or`).

## Time and parallelism

- The Bash tool's foreground limit is 10 minutes (`timeout: 600000`). For longer or
  parallel tasks, use `run_in_background: true` and write each result to its own file
  (`> /path/to/deepseek.json`); you are notified when each finishes.
- Several models on one question (second opinions): start one background run per alias
  with the same prompt file, then compare the answers.

## Report back

Tell the user which model ran, summarise its answer in your own words, and mark what
you checked versus what you are passing on unverified.
