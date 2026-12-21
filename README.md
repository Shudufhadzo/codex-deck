# Codex Deck

Run several Codex conversations in one terminal on **Windows or macOS**. Give each pane its own task, or give the lead one task and watch its helpers work alongside it.

![Codex Deck showing a four-pane checkout review with per-agent activity and token counts, using sample data](https://raw.githubusercontent.com/Shudufhadzo/codex-deck/main/docs/grid.svg)

## Install

With [Node.js](https://nodejs.org/en/download) 22 or newer and npm, install Deck from PowerShell or Terminal in one command.

```sh
npm i -g codex-deck-cli
```

Run `codex-deck` in your project folder. Deck 2.0 includes the Codex CLI and image decoders as npm dependencies. The installer finds a compatible Python or prepares a verified private copy automatically. If you don't already use Codex, choose **Open browser** in Deck and sign in to your own account. You can also run `codex-deck login`.

If you received a 2.0 archive before publication, install it with `npm i -g ./codex-deck-cli-2.0.0.tgz`. A plain registry install always gets the latest **published** version.

Starting with 1.7.0, Deck checks npm in the background when it opens and every six hours. When a newer version is available, choose **Update on exit** to review the npm command and confirm, or **Later** to keep working. Quit with **Ctrl+Q** to install a scheduled update, then reopen Deck. Type **/update** to check manually or cancel a scheduled update.

For older installations, run `npm i -g codex-deck-cli@latest` once 1.7.0 or later is available on npm. To try it without installing globally, run `npx codex-deck-cli@latest`. The npm package is **codex-deck-cli** and the command is **codex-deck**. The shorter npm package name `codex-deck` belongs to another project.

Start Deck from the folder you want to work in. A Git repository is optional.

[Installation guide](https://github.com/Shudufhadzo/codex-deck/blob/main/QUICKSTART.md) · [Controls and sessions](https://github.com/Shudufhadzo/codex-deck/blob/main/docs/guide.md) · [Contributing](https://github.com/Shudufhadzo/codex-deck/blob/main/CONTRIBUTING.md)

## Try a team

**Ctrl+K** searches the command menu. **Ctrl+B** collects approvals, questions and tool forms from all panes. **Ctrl+G** opens the image gallery while agents continue working. Use **Space** to mark pictures, **C** to compare, **A** to attach a selection or **V** to annotate in your browser.

Type this in **Codex 1** to request three helpers.

```text
/team Review this project for correctness, accessibility and missing tests. Combine the findings into one report.
```

The lead stays in the first pane. Active helpers come next, then completed helpers in order of most recent finish. Use `/team 5` followed by a task to request five helpers. Deck expands from 2×2 to 3×2 for six conversations, then 3×3 for nine and larger grids as needed. The number of helpers Codex starts depends on your account and runtime.

| What you want to do | How |
| --- | --- |
| Work independently in each pane | Start with `codex-deck --mode solo` |
| Attach images, audio or local references | **Ctrl+O** for a path or **Ctrl+Y** for a screenshot. Review with `/attachments`. |
| Prepare follow-up work | Use `/queue` with a message while a local turn runs. Enter alone steers the running turn. |
| Reuse a team and layout | `/workspace save work` and `/workspace load work` |
| Review results and share evidence | `/results`, `/diff`, `/search` |
| Discover integrations | `/tools`, `/skills`, `/workflow`, `/role` |
| Start a new chat in a saved project | **Ctrl+N**, or **F3** in a fresh pane. Search by name or folder. |
| Pick up recent sessions | Start with `codex-deck --latest` or press **F2** |
| Move between panes | Click a pane or press **Tab** and **Shift+Tab** |
| Adjust the layout or command output | **F4** or **F5** |
| Change the model and reasoning level together | **F7** |
| Expand a chat beside the others | Click its title or press **Ctrl+E**. Drag the bright right edge to resize |
| Review a pending question | Click the amber question bar or press **Ctrl+R** |
| Show just one conversation | **F10** |
| Choose access for the selected folder | **F11** or **/access** |
| Show token usage per conversation | **F12** |
| Open help or quit | **F1** or **Ctrl+Q** |

Questions reported by Codex stay above the editor as new output arrives. You can answer connected requests in Deck. For read-only ChatGPT copies, Deck shows the choices and offers to open the original chat.

Every pane follows its latest output. Deck shows activity and the summaries Codex provides. Run `codex-deck --models` to see the model and reasoning options available to your sign-in.

## Before you start

- Deck inherits the selected project's local Codex permissions, including Full Access. Check the bottom bar before sending a message. **F11** changes access for this folder until Deck closes. Full Access permits commands without routine approval and changes outside the workspace. Use `codex-deck --read-only` for a review.
- Deck keeps preferences, previews and imported chats on this computer. The optional [ChatGPT browser reader](https://github.com/Shudufhadzo/codex-deck/blob/main/docs/guide.md#follow-a-chatgpt-browser-conversation) follows a conversation only after you enable it. Prompts you send use your Codex account.
- Python interface libraries are included. If npm skips install scripts, Deck completes runtime setup on first launch. [Setup options](https://github.com/Shudufhadzo/codex-deck/blob/main/QUICKSTART.md#python-runtime) let you disable downloads.

Codex Deck is an independent project. It is distributed under the [MIT licence](https://github.com/Shudufhadzo/codex-deck/blob/main/LICENSE). Included dependencies retain their [own licences](https://github.com/Shudufhadzo/codex-deck/blob/main/THIRD-PARTY-NOTICES.md).
