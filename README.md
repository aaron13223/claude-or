# claude-or

Launch Claude Code against OpenRouter with any model (GPT, Grok, Gemini, DeepSeek, ...),
against DeepSeek's own API, an OpenCode Go subscription, your ChatGPT subscription, or
your Google Antigravity subscription.

## Setup

```sh
cp .env.example .env
chmod 600 .env
# edit .env and set OPENROUTER_API_KEY
```

For the ChatGPT aliases only, skip `.env` and run `codex login` once instead.
For `deepseek-api`, set `DEEPSEEK_API_KEY` (no OpenRouter key needed).
For `deepseek-go`, set `OPENCODE_API_KEY` (no OpenRouter key needed).
For `antigravity`, sign in to the Antigravity app or run `agy` once (no key needed).
For `--inference`, set `INFERENCENET_API_KEY` (no OpenRouter key needed).

## Usage

```sh
./claude-or                 # interactive model picker
./claude-or gpt             # use an alias
./claude-or --list          # show aliases
./claude-or --version       # print version
./claude-or x-ai/grok-4.7 -p "hi"   # any OpenRouter model ID
./claude-or deepseek-api    # same DeepSeek model on DeepSeek's own API
./claude-or deepseek:deepseek-v4-pro # any DeepSeek API model
./claude-or deepseek-go     # same DeepSeek model on an OpenCode Go subscription
./claude-or opencode:kimi-k3        # any OpenCode Go model
./claude-or deepseek --inference    # same DeepSeek model on inference.net
./claude-or inference:glm-5.3       # any inference.net model
./claude-or chatgpt         # ChatGPT subscription instead of OpenRouter billing
./claude-or chatgpt:gpt-6-luna      # any ChatGPT/Codex model slug
./claude-or antigravity     # Google Antigravity plan (Gemini 4 Neon, xhigh)
./claude-or antigravity:gemini-4-carbon-high  # another Antigravity model/tier
./claude-or --doctor        # check keys, Codex/Antigravity login, version, status line
./claude-or --check-aliases # compare alias tables with OpenRouter (maintenance)
```

Set `CLAUDE_OR_DEFAULT_MODEL` (in your shell or `.env`) to choose what Enter
picks in the menu and what runs when you start with a flag (`./claude-or -p "hi"`).

The OpenRouter `deepseek` alias is pinned to `morph/fp8`. Use
`deepseek@provider` to choose another provider for one run.

Auto mode is the default: a small classifier judges each permission prompt. On
OpenRouter that is `anthropic/claude-haiku-5.5` on the `claude-on-aws`
provider; `--no-auto` skips permissions instead.

### Your own aliases

Add or replace aliases in `~/.config/claude-or/aliases` (or the file
`CLAUDE_OR_ALIASES_FILE` names) instead of editing the script:

```
# alias    model-id[@provider]                   options
mymodel    vendor/some-model@some-provider      context=128000
gpt        openai/gpt-6.2-sol                    effort=high
```

Options: `context=N`, `maxout=N`, `effort=LEVEL` (`effort=default` clears it).
Replacing a built-in alias drops its built-in context/output values; they are
then looked up from OpenRouter unless you give them.

### DeepSeek's own API

`deepseek-api` (and any `deepseek:<model>`, such as `deepseek:deepseek-v4-pro`)
runs the same model against DeepSeek's Anthropic-compatible endpoint instead of
OpenRouter. Set `DEEPSEEK_API_KEY` in `.env`; `deepseek-api` runs `deepseek-flash`,
which is the same model as the OpenRouter `deepseek` alias.

- Permission prompts are **skipped by default** here (`--dangerously-skip-permissions`):
  the auto-mode classifier would be a DeepSeek model judging its own tool calls.
  Pass `--auto` to use it anyway (classifier `deepseek-flash`; override with
  `CLAUDE_OR_CLASSIFIER_MODEL`).
- `@provider` pins don't apply, and no reasoning effort is sent by default
  (`effort=LEVEL` in your aliases file becomes `output_config.effort`).
- The status line shows your DeepSeek balance and this session's tokens.

### OpenCode Go subscription

`deepseek-go` (and any `opencode:<model>`, such as `opencode:kimi-k3`) bills your
[OpenCode Go](https://opencode.ai/docs/go) plan through its Anthropic-compatible
endpoint. Set `OPENCODE_API_KEY` in `.env`; `deepseek-go` runs
`deepseek-v4.1-flash`, the same model as the OpenRouter `deepseek` alias, at
reasoning effort `high`. Model IDs are Go's own (`GET
https://opencode.ai/inference/go/v1/models`).

- DeepSeek models need **Settings → Privacy → Regions** set to Global in the
  OpenCode console.
- Auto mode stays on: the classifier is Go's `claude-haiku-5-5`. Go gives Haiku
  a small allowance ($15/month on Go vs $100 for DeepSeek Flash); if it runs out,
  the classifier fails and Claude Code asks you instead. Set
  `CLAUDE_OR_CLASSIFIER_MODEL=deepseek-v4.1-flash` for more headroom.
- Go bills DeepSeek at 2× allowance on weekdays 01:00–04:00 and 06:00–10:00 UTC
  (6:30–9:30 AM and 11:30 AM–3:30 PM IST). The status line shows whether a peak
  multiplier applies now and when that changes, in your local time zone (set
  `TZ` to pick another), read from the rules in Go's model list.
- Context and output limits come from Go's model list (cached a day).
- `@provider` pins don't apply.
- The status line shows Go's 5h, weekly and monthly usage and this session's
  tokens and allowance drawn.

### inference.net

`--inference` (anywhere on the command line) runs an OpenRouter alias on
[inference.net](https://inference.net)'s Anthropic-compatible API under the same
model, with `INFERENCENET_API_KEY` from `.env`. `deepseek`, `gpt-mini`, `kimi`
and `glm` have a mapping (`INFERENCE_IDS` in the script); any other alias is an
error with `--inference`. `inference:<model>` runs any model from
`GET https://api.inference.net/v1/models`.

- `CLAUDE_OR_INFERENCE=1` (shell or `.env`) makes it the default. Then a model
  with no mapping, or a typed `@provider`, stays on OpenRouter with a note, and
  `--no-inference` turns it off for one run.
- `@provider` pins don't apply; the alias's own pin is dropped.
- Auto mode stays on: the classifier is inference.net's `claude-haiku-4-5`.
- Reasoning effort goes in `output_config.effort` (`deepseek` stays at `high`).
- Context and output limits come from inference.net's model list (cached a day).
- The status line shows this session's tokens (inference.net reports no cost).
- With `--subagents`, the agent types run on inference.net too.

### ChatGPT subscription

The `chatgpt` aliases and `chatgpt:<slug>` IDs bill your ChatGPT plan's Codex
usage instead of OpenRouter. They reuse the Codex CLI login (`codex login`, stored
in `~/.codex/auth.json`); no OpenRouter key is needed. A small local proxy,
started and stopped with each run, translates between Claude Code and the Codex
backend.

- `chatgpt` runs `gpt-6-sol`; `chatgpt-mini` runs `gpt-6-luna`.
- Auto mode's safety classifier runs on `gpt-6-luna`, on the same subscription
  (override with `CLAUDE_OR_CLASSIFIER_MODEL=<slug>`).
- `@provider` pins don't apply, and Claude Code's WebSearch tool is not available.
- `CLAUDE_OR_PROXY_LOG=<file>` logs proxy requests and errors.

### Google Antigravity subscription

`antigravity` and `antigravity:<model>` IDs bill your
[Google Antigravity](https://antigravity.google/) plan instead of OpenRouter. They
reuse the Antigravity app / `agy` login; no API key is needed. A local proxy
translates Claude Code's Anthropic Messages requests to Cloud Code Assist's
Gemini endpoint.

The login is read from the first source that works:

1. `CLAUDE_OR_ANTIGRAVITY_AUTH` — a JSON token file.
2. `CLAUDE_OR_ANTIGRAVITY_KEYRING` — the OS keyring, through `secret-tool`
   (install `libsecret-tools`).
3. `$ANTIGRAVITY_HOME/antigravity-oauth-token`, then
   `~/.gemini/oauth_creds.json`.

The keyring default is the item `agy` creates:

```sh
CLAUDE_OR_ANTIGRAVITY_KEYRING=service=gemini,username=antigravity
```

Set it empty to disable the keyring. If your item uses other attributes, give
the pairs as `k=v,k=v`.

The token is copied at launch to a private cache file, leaving the CLI's keyring
item untouched. A refresh updates that cache; set
`CLAUDE_OR_ANTIGRAVITY_KEYRING_STORE=1` to write the refreshed token back to the
keyring too. A token file holds `{"token": {"access_token": "...",
"refresh_token": "...", "expiry": "..."}}`; the inner object may also be the top
level.

- `antigravity` runs `gemini-4-neon-xhigh`. Neon, Carbon and Hydrogen each have
  one ID per thinking level (`-low`, `-medium`, `-high`, `-xhigh`); a bare
  `gemini-4-neon` becomes `-high`. An alias with
  `effort=low|medium|high|xhigh` rewrites the tier.
- The backend chooses the account's model catalog by User-Agent. The proxy sends
  the CLI's string, which exposes Neon/Carbon and the tiered IDs;
  `CLAUDE_OR_ANTIGRAVITY_USER_AGENT` overrides it.
- Auto mode's safety classifier runs on `gemini-3.5-flash-lite` on the same plan
  (override with `CLAUDE_OR_CLASSIFIER_MODEL=<model>`).
- `@provider` pins don't apply, and Claude Code's WebSearch tool is not available.
- The plan's Cloud project comes from `CLAUDE_OR_ANTIGRAVITY_PROJECT`, the CLI's
  `settings.json`, or `loadCodeAssist`, in that order.
- The proxy refreshes an expired token into its private cache; the CLI's own
  keyring item is left alone unless `CLAUDE_OR_ANTIGRAVITY_KEYRING_STORE=1`.
  Google wants the desktop client's secret for a refresh: set
  `ANTIGRAVITY_OAUTH_CLIENT_SECRET` if one fails. Normally the app or `agy`
  refreshes first, so this is rarely needed.
- The status line shows the plan's quota windows and this session's tokens.
- `CLAUDE_OR_PROXY_LOG=<file>` logs proxy requests and errors.

### Browser automation with custom models

Claude in Chrome is not available through this wrapper's OpenRouter or ChatGPT
credentials. Its native extension needs a Claude Code subscription sign-in; adding
its `chrome-browser` skill would add instructions, not the browser tools. Passing
`--chrome` to `claude-or` does not remove that authentication requirement.

For browser automation with a custom model, configure an independent browser MCP
server, such as [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp).
Then start `./claude-or gpt` (or another model), check the connection with `/mcp`,
and ask Claude to use Chrome DevTools. If you have its plugin installed, you can
also invoke `/chrome-devtools-mcp:chrome-devtools`. This uses Chrome DevTools MCP,
not the Claude in Chrome extension; follow the MCP server's setup instructions to
connect it to the browser.

For native Claude in Chrome, start a separate, direct subscription session with
`claude --chrome`, signed in to the same Claude account as the extension. See
[Claude in Chrome requirements](https://code.claude.com/docs/en/chrome).

### Usage status line

Each run shows usage at the bottom of Claude Code, refreshed every 30 seconds:

```
gpt-6-luna · session $0.0027, 26k in (1.1M cached) + 3k out · OpenRouter $1.09 credits left · key $33.70/$50 left (monthly)
gpt-6-sol · session 26k in (1.1M cached) + 3k out, +0% 5h · ChatGPT Plus · 5h 18% used, resets 4h24m · week 3% used, resets 6d23h
deepseek-flash · session 2.0M in (109.9M cached) + 172k out · DeepSeek $12.34 left
deepseek-v4.1-flash · session 80k in (1.0M cached) + 4k out, $0.0123 of allowance · OpenCode Go · 5h 12% used, resets 2h01m · week 3% used, resets 1d11h · month 1% used, resets 29d18h · off-peak, 2x from Mon 6:30 AM IST
gemini-4-hydrogen · session 80k in (1.0M cached) + 4k out · Antigravity Google Ai Pro · 5h 12% used, resets 2h01m · week 3% used
```

- **session**: what this session has used so far, including side requests
  (safety classifier, titles, subagents). Every backend shows tokens split into
  fresh input, cached input and output, since cache reads dominate long sessions
  and cost far less. On top of that: on OpenRouter, the exact dollar cost
  OpenRouter reports per response; on ChatGPT, the points of each plan window
  used since the session started (whole percents only); on OpenCode Go, the
  allowance dollars Go reports per response. DeepSeek and Antigravity show tokens
  only (they bill from a plan/balance, not per response). Totals are kept in
  `~/.cache/claude-or/sessions/`.
- On OpenRouter, DeepSeek and OpenCode Go, this sends requests through a small local
  pass-through that forwards them unchanged; with the status line off they go
  direct. ChatGPT and Antigravity always use their translating proxy.

Results are cached in `~/.cache/claude-or/` (60s, kept across runs). If you
already configure a `statusLine` or pass `--settings`, yours is used instead.
`CLAUDE_OR_STATUSLINE=0` turns it off.

### Prompt caching

Cache hits need the same provider and the same prompt prefix. You get both for
free; these are the levers when hits look low:

- **OpenRouter pins a conversation to one provider** so it can read that
  provider's cache, but only after it has seen a hit. Each run sends a per-launch
  `x-session-id`, so it pins from the first request. If you set
  `ANTHROPIC_CUSTOM_HEADERS` yourself, the header is appended; your own
  `x-session-id` line wins.
- **Pin the provider** for a model served by many: `deepseek` uses `morph/fp8`
  by default; `./claude-or deepseek@deepinfra/fp8` overrides it for one run.
  A reroute is always a cache miss.
- **Auto mode's classifier pin works against this.** The default Haiku
  classifier is pinned to `claude-on-aws`, and the pin goes out as
  `provider.order` on every request; OpenRouter turns sticky routing off when a
  manual order is set. Set `CLAUDE_OR_CLASSIFIER_PROVIDER=` (empty) to send no
  preference, or run `--no-auto` (no classifier). A classifier model you name
  yourself sends no preference unless you name a provider too.
- **Keep the prefix stable**: do not switch model, edit `system-prompt.md`, or
  change MCP servers mid-session. Do not put dates or branch names in a custom
  system prompt.
- **Long pauses**: the cache TTL is 5 minutes on an API key. For Anthropic
  models, `CLAUDE_CODE_PROMPT_CACHE_TTL=1h` keeps it warm across longer breaks
  (1-hour cache writes cost 2x input; reads still cost 0.1x).

DeepSeek, OpenCode Go and the ChatGPT backend use one route each; only prefix
stability applies there (the ChatGPT proxy already sends a per-session cache
key). Claude Code's own cache keepalive needs a first-party account and does not
apply here.

### Subagents on other models

The best way: start your normal Claude session with

```sh
./claude-or --subagents            # any claude args follow, e.g. -p "..."
```

That is plain Claude Code, on your own Claude login and models, plus `deepseek`
and `gpt-mini` (GPT-6 Luna, `openai/gpt-6-luna`) subagent types that run on
OpenRouter (the same model and pin as `./claude-or deepseek` and
`./claude-or gpt-mini`; in `--subagents`, `gpt-mini` uses effort `medium`).
Ask for them in plain words ("have deepseek check
this", "have GPT-6 Luna review this"). They work like any built-in subagent:
they run in the background, report back when done, and take `SendMessage`
follow-ups. Behind them, a local router sends Claude model requests to Anthropic
unchanged and OpenRouter model requests to OpenRouter with your key. Your Claude
login never goes to OpenRouter. `CLAUDE_OR_SUBAGENTS` picks the agents: a comma
or space list of OpenRouter aliases (`deepseek gpt-mini`,
`gpt,deepseek@deepinfra/fp8`) or `all`; the default is `deepseek gpt-mini`.
Add `--inference` to run them on inference.net instead (an `alias@provider`
in the list stays on OpenRouter).

After a model, `--subagents` adds the same agent types to that model's session:
`./claude-or deepseek --subagents` runs DeepSeek as usual and adds `gpt-mini`
(the `deepseek` type is left out, since the session and its built-in agents
already run DeepSeek). `./claude-or deepseek --inference --subagents` puts all of
it on inference.net. The local proxy always runs then: it sends each agent model
to its host and everything else to the session's backend.

The same models appear in `/model` as "deepseek (OpenRouter)", "GPT-6 Luna
(OpenRouter)" and so on, so you can also make one the main model mid-session.
Claude Code treats them like Claude Sonnet 4.5 (`behavesAs` in `modelPicker`),
so it doesn't flag them as
unrecognized and keeps them within a 200k context window. That's under every
alias's real window, so long subagent runs compact early instead of
overflowing. This is skipped if you pass your own `--settings` or your
`~/.claude/settings.json` has its own `modelPicker`.

Without `--subagents`, Claude Code's own subagents can't reach another endpoint,
because they share the parent's login. For those sessions,
`skills/claude-or-subagent/` teaches the model to run `claude-or <alias> -p`
headless in the background instead: prompt from a file, JSON result, read-only
and parallel runs, `SendMessage` nudges or `--resume` follow-ups. In a
`--subagents` session the same skill points the model at the built-in agent
instead. Install it for every session with:

```sh
ln -s "$PWD/skills/claude-or-subagent" ~/.claude/skills/claude-or-subagent
```

Then ask for it in plain words ("have kimi review this diff", "get a second
opinion from gpt and gemini"). With no model named, it uses the `deepseek`
alias. It needs `claude-or` on your `PATH`.

### Tests

```sh
python3 -m unittest discover -s tests
```

Stdlib only and offline: launch tests run a copy of the script with a fake
`claude` on `PATH`, so your `.env` is never read.

`system-prompt.md` next to the script is appended to Claude Code's system prompt.
See the header comment in `claude-or` for all options.

See `changelog.txt` for release history.
