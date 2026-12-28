# DeepSeek Deck

This is a local fork of [codex-deck](https://github.com/Shudufhadzo/codex-deck) 2.0.0 that swaps the
OpenAI Codex CLI backend for **DeepSeek**. The whole terminal dashboard (multi-pane grid, teams of
panes, F-key controls, command palette, inbox, layout picker, live transcripts, token usage) is the
original Deck code; only the backend process is replaced.

## How it works

Codex Deck talks to `codex app-server --stdio` over newline-delimited JSON-RPC.
This fork ships `deepseek_app_server.py`: a small stdio JSON-RPC server that implements the same
protocol surface and answers turns by calling the DeepSeek API (OpenAI-compatible
`/chat/completions`, streaming, function calling).

`deck/rpc.py` now launches `python deepseek_app_server.py app-server --stdio` instead of the
Codex binary; everything else (engine, TUI, views) is unchanged.

## Setup

```sh
export DEEPSEEK_API_KEY=sk-...          # or: echo '{"api_key":"sk-..."}' > ~/.deepseek-deck/config.json
cd /home/deploy/repos/deepseek-deck
python3 launch.py /path/to/project       # launch the TUI
python3 launch.py --check                # connect + list model count
python3 launch.py --models               # show model catalog / reasoning levels
```

### Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | – | API key (fallback: `~/.deepseek-deck/config.json`) |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI-compatible endpoint base URL |
| `DEEPSEEK_MODELS` | `deepseek-chat,deepseek-reasoner` | Comma-separated model list shown in F7 |
| `DEEPSEEK_DEFAULT_MODEL` | `deepseek-chat` | Model used when none is chosen |
| `DEEPSEEK_DECK_HOME` | `~/.deepseek-deck` | Where threads/history JSON is stored |
| `DEEPSEEK_MAX_STEPS` | `24` | Max model/tool loop steps per turn |
| `DEEPSEEK_COMMAND_TIMEOUT` | `180` | Seconds before a shell tool command is killed |
| `DEEPSEEK_CONTEXT_WINDOW` | `65536` | Value reported as modelContextWindow |

## Tools the model can call

The shim exposes three function-calling tools to DeepSeek:

- `run_command` — run a shell command in the project folder (streamed live into a commandExecution item)
- `read_file` — read a text file (with optional start_line / lines window)
- `write_file` — create or overwrite a text file (reported as a fileChange item)

Sandbox / access mode (F11) maps to the shim:

- **read-only** → tools refuse commands and writes; reads allowed
- **workspace** (default) → write inside project folder; commands ask for approval when `approvalPolicy` is `on-request`
- **full access** → write anywhere, no approved prompt for in-folder writes

Approvals are sent as `item/commandExecution/requestApproval` / `item/fileChange/requestApproval`
server→client requests, so they appear in the Deck **Inbox (Ctrl+B)** with Allow once / Decline.

## What works vs. original Codex Deck

Works unchanged (TUI side + DeepSeek backend):
- multi-pane adaptive grid, layouts (F4/F5), single view (F10), pane switching (Tab), expand (Ctrl+E)
- models & reasoning picker (F7), per-pane model (deepseek-chat / deepseek-reasoner)
- streaming message deltas, reasoning summaries (deepseek-reasoner reasoning_content)
- thread start/resume/fork, saved thread list, turns history (thread/list, thread/turns/list, thread/read)
- token usage per pane (F12) — cumulative totals + context window from real API usage
- inbox approvals (Ctrl+B), read-only / workspace / full access (F11)
- /queue, /workspace save-load, Ctrl+K command menu, Ctrl+N new chat, --latest, etc.

Not available / different (no Codex equivalents):
- **/team autonomous helper spawning** — the lead is told to call `spawn_agent`, which is not a
  DeepSeek tool here; the model works in its own pane instead. (Multiple panes each with their own
  task still work in parallel.)
- **Image generation / gallery (Ctrl+G) / image attachments** — DeepSeek text-only; attachments show
  as `[image attachment]` placeholders.
- **turn/diff/updated** — no Codex-style diff notifications, so /diff has nothing to show.
- **Codex Cloud tasks** (`--chats`, cloud list) — stubbed to empty.
- **ChatGPT browser follow / import** — left in place but Codex/ChatGPT-specific.
- **skills/list, mcpServerStatus/list** — empty lists (Codex skills/MCP not bridged).
- **account login** — no browser login; use `DEEPSEEK_API_KEY` (account/read reports an API-key account).
- DeepSeek reasoner runs without tool calling (`deepseek-chat` gets the tool toolset).

## Tests

```sh
python3 tests/test_deepseek_server.py -v
```

Covers initialize, account/read, model/list, thread start, streaming text turn, run_command tool with
approval request, write_file + read_file round trip, thread/list and thread/turns/list against a
mock DeepSeek HTTP server. The same flow was also verified live against api.deepseek.com.

