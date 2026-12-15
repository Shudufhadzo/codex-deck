# Codex Deck

Run several Codex conversations in one terminal on **Windows or macOS**. Give each pane its own task, or give the lead one task and watch its helpers work alongside it.

![Codex Deck showing a four-pane checkout review with per-agent activity and token counts, using sample data](https://raw.githubusercontent.com/Shudufhadzo/codex-deck/shudu/main/docs/grid.svg)

## Install

Use [Node.js](https://nodejs.org/en/download) 22 or newer and a signed-in Codex CLI or compatible Codex desktop installation. In PowerShell or Terminal, run

```sh
npm i -g codex-deck-cli
codex-deck
```

To try it once without a global installation, run `npx codex-deck-cli`. The npm package is **codex-deck-cli** and the command is **codex-deck**. The shorter npm package name `codex-deck` belongs to another project.

New to [Codex](https://github.com/openai/codex)? Run `npm i -g @openai/codex` and `codex login` first. Start Deck from the folder you want to work in. A Git repository is optional.

[Installation guide](https://github.com/Shudufhadzo/codex-deck/blob/shudu/main/QUICKSTART.md) · [Controls and sessions](https://github.com/Shudufhadzo/codex-deck/blob/shudu/main/docs/guide.md) · [Contributing](https://github.com/Shudufhadzo/codex-deck/blob/shudu/main/CONTRIBUTING.md)

## Try a team

Type this in **Codex 1** to request three helpers.

```text
/team Review this project for correctness, accessibility and missing tests. Combine the findings into one report.
```

The lead stays in the first pane. Active helpers come next, then completed helpers in order of most recent finish. Use `/team 5` followed by a task to request five helpers. Deck expands from 2×2 to 3×2 for six conversations, then 3×3 for nine and larger grids as needed. The number of helpers Codex starts depends on your account and runtime.

| What you want to do | How |
| --- | --- |
| Work independently in each pane | Start with `codex-deck --mode solo` |
| Pick up recent sessions | Start with `codex-deck --latest` or press **F2** |
| Move between panes | Click a pane or press **Tab** and **Shift+Tab** |
| Adjust the layout or command output | **F4** or **F5** |
| Change the model and reasoning level together | **F7** |
| Focus on one conversation | **F10** |
| Show token usage per conversation | **F12** |
| Open help or quit | **F1** or **Ctrl+Q** |

Every pane follows its latest output. Deck shows activity and the summaries Codex provides. Run `codex-deck --models` to see the model and reasoning options available to your sign-in.

## Before you start

- New sessions can edit the selected workspace. Use `codex-deck --read-only` for a review. If multiple agents edit one project, assign different files or separate working folders.
- Deck keeps preferences, previews and imported chats on this computer. The optional [ChatGPT browser reader](https://github.com/Shudufhadzo/codex-deck/blob/shudu/main/docs/guide.md#follow-a-chatgpt-browser-conversation) follows a conversation only after you enable it. Prompts you send use your Codex account.
- The Python interface libraries are included. On first use, Deck looks for CPython 3.11 or newer and can download a verified runtime for your user account. [Setup options](https://github.com/Shudufhadzo/codex-deck/blob/shudu/main/QUICKSTART.md#python-runtime) let you disable downloads.

Codex Deck is an independent project. It is distributed under the [MIT licence](https://github.com/Shudufhadzo/codex-deck/blob/shudu/main/LICENSE). Included dependencies retain their [own licences](https://github.com/Shudufhadzo/codex-deck/blob/shudu/main/THIRD-PARTY-NOTICES.md).
