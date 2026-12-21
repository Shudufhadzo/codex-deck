# Using Codex Deck

[Installation](../QUICKSTART.md) · [Project overview](../README.md)

## Start Deck

    codex-deck
    codex-deck "C:\Projects\My app" --layout lead
    codex-deck --mode solo --commands full
    codex-deck --latest
    codex-deck --mode live
    codex-deck --chats
    codex-deck --check
    codex-deck --check-update
    codex-deck --models
    codex-deck --model gpt-6.3-astra --effort high

Version 2.0 installs Codex and the image decoders through npm. Deck reuses compatible Python or prepares a verified private copy. Choose **Open browser** on first launch and sign in with ChatGPT. Existing accounts keep their sign-in. Type `/login` to reopen the prompt or run `codex-deck login` outside Deck.

## Commands and tools

Press **Ctrl+K**, type part of an action or description and use the arrows and Enter. Esc cancels. The menu stays available on small terminals.

| Task | Shortcut or command |
| --- | --- |
| Questions, permissions and tool requests | **Ctrl+B** or `/inbox` |
| View and compare images | **Ctrl+G** or `/gallery` |
| Attach a local file or screenshot | **Ctrl+O** or `/attach PATH`, **Ctrl+Y** or `/paste-image` |
| Review or remove items from the next message | `/attachments` |
| Jump to an agent or review latest replies | `/agents`, `/brief` |
| Pin an agent near the front or pause scrolling | `/pin`, `/hold` |
| Search loaded transcripts | `/search` or `/search TEXT` |
| Review reported code changes and outputs | `/diff`, `/results` |
| Check account usage windows | `/usage` |
| Find skills or MCP tools | `/skills`, `/tools` |

Selecting a tool adds a request to the draft. Selecting a skill attaches its native skill reference. Account, runtime and integration permissions determine availability. Supported MCP forms appear in the inbox. A web sign-in opens only after you confirm the displayed origin. Unsupported forms or client tools can require the original app.

## Images and attachments

PNG and JPEG results show a colour thumbnail inside the relevant pane. Click it or press **Ctrl+G**. The gallery collects up to 160 pictures from loaded conversations and draft selections in the current window. Generated images, local screenshots, tool results and supported references can reappear when you reopen a chat. For private image identifiers, Deck requests the picture from its original Codex turn where supported. Use `/open` if the original is available only in the source app.

| Gallery control | Action |
| --- | --- |
| Arrows | Browse or pan while zoomed |
| **Space**, **C** | Mark pictures and compare side by side |
| **+**, **−**, **0** | Zoom in, zoom out, fit |
| **L** | Follow new pictures while agents work |
| **X** | Show a larger native Sixel image on a supported terminal |
| **A** | Attach marked pictures or the current image to the originating draft |
| **S**, **Y**, **O** | Save a new copy, copy a picture or open the original |
| **V** | Open selected pictures for full-resolution local review |
| **Esc** | Close the current view |

Standard previews use coloured terminal cells. For small text use **X** or **V**. Recent Windows Terminal versions support Sixel. If detection misses a supported terminal, set `CODEX_DECK_SIXEL=1`. Set it to `0` to disable native output.

**V** opens a private address on this computer in the default browser. Compare images, draw rectangles, add a note and export PNGs. Attach selected pictures back to the original pane to compose one instruction about several changes. The viewer serves only the selected images and closes with Deck or after 45 minutes. Keep the address private. Annotated copies leave originals unchanged. GIF and WebP files use the graphical viewer.

Attach up to eight items. Raster images have a 16 MiB and 20 megapixel limit per image. Audio paths support WAV, MP3, M4A, OGG and FLAC up to 16 MiB, subject to model support. Other files and directories are passed as local paths. Review the destination, add instructions and press Enter. A helper follow-up goes through the lead.

## Coordinate work

- During an active local turn, type `/queue Review the changes when the tests pass`. Use `/queue` to edit or cancel. A follow-up runs only after the expected turn succeeds. Interrupted work, changed media or recipients, and uncertain delivery require review. Queues are in memory and end when Deck closes.
- Use `/assign` or `/broadcast` with an instruction to choose recipients and confirm. They share text only. Several helpers with one lead share one routing request.
- Use `/workspace save mobile` and `/workspace load mobile` to remember paths, chat identifiers, names, models, pins, layout and selection. Workspaces exclude messages, drafts, queued instructions and permission overrides. Finish active work before restoring. Loading reads saved history without starting a new turn.
- `/workflow` offers review, mobile debugging, release readiness and morning briefing prompts. `/role` adds specialist instructions. Both prepare editable text. Use `/workflow save NAME` and **Ctrl+S** to save a reusable prompt. Use `/workflow edit NAME` or `/workflow delete NAME` to manage it.
- `/goal` reads the current Codex goal on supported runtimes. On an idle local conversation, `/goal set --budget 50000 Review the checkout` requests a paused goal after review. `/goal resume` and `/goal pause` change status with confirmation.
- Choose a result or diff to inspect, copy or attach its displayed excerpt to your selected draft. Check excerpts before sharing between projects. Keep the original log or file for complete output.

## Update notifications

Deck checks the public npm registry for the `latest` version of `codex-deck-cli` at startup and every six hours. The request carries no project paths, chat content or Codex credentials. Offline checks fail quietly. Set `CODEX_DECK_NO_UPDATE_CHECK=1` to disable background checks. Use **/update** or `codex-deck --check-update` for a manual check.

When a newer stable version is published, **Update on exit** shows the exact npm command. Confirm to install that version when you quit with **Ctrl+Q**. **Cancel update** removes the pending installation. **Later** hides this version for the rest of the session. The updater verifies the global installation before replacing it and checks the version afterward. If it cannot identify a matching global installation, **How to update** displays the manual command. A GitHub push alone will never trigger an update.

## Choose a project for a new chat

Press **Ctrl+N** to start another chat or **F3** in a fresh pane. You can also click the project label above an empty editor. If you type your message first, Deck opens the picker before sending it. Search by name or path and select the correct folder. **Enter** confirms the highlighted choice. **Esc** leaves your current conversation and unsent message in place.

Deck requests the saved projects from the local Codex app server each time. A matching current project appears first. A project with several folders has an entry for each one. The first message starts a thread with the saved project ID and selected working folder. Each pane has its own choice. An empty pane with a chosen project is reserved for you. Use **Ctrl+N → Clear pane** to free it. Changing the project of a resumed thread is intentionally unavailable.

**Use folder only** starts in the current folder without requesting project membership. **Other folder** or **/cd** with a path works even when the runtime has no saved project catalog. Use **/project** to reopen the picker.

**ChatGPT links** open web-only projects in ChatGPT, where their files and instructions are available. No message is sent and the Deck draft stays in place. To save or refresh a shortcut, enable the optional browser reader below and click its toolbar button on the ChatGPT project home page. The F3 badge confirms the shortcut. Deck stores only the project title and path under `web-projects` in its local data directory. These shortcuts remain on this computer across sign-ins. Remove the matching shortcut file to forget it.

## Model availability

On Windows and macOS, Deck compares the included Codex executable, an existing standalone CLI and the desktop runtime, and uses the newest available app server. Existing installations take precedence on ties. Use `codex-deck --codex-version` to check the included CLI. No global model or CLI configuration changes are needed.

Run **codex-deck --models** to see the chosen executable, version, and signed-in models with their supported reasoning levels. Deck calls model/list on that server and follows every page of picker-visible models. A catalog entry can still be unavailable for a particular turn because of account, workspace, or service restrictions. The [Codex app server guide](https://developers.openai.com/codex/app-server/) describes the model picker.

**New panes prefer GPT-6.3 Astra with High reasoning when available.** Use **F7** or **/model** to choose both settings together. Select a model on the left and its reasoning level on the right. Click **Apply** or press **Enter** to use the pair for the next turn in that pane. **Esc** cancels both changes. With the keyboard, use the left and right arrows to switch columns and the up and down arrows to choose an option.

You can also type **/model gpt-6.3-astra high** or use **/effort** to focus the reasoning options. The **--model** and **--effort** launch options override startup settings. If Astra is unavailable, Deck uses the signed-in catalog default. When a model does not offer the preferred reasoning level, Deck selects that model's default level. Restart Deck or use F9 while idle to refresh after an update.
## Grid and Details

The default grid keeps four panes beside a vertical **Details** column. It grows as Codex creates or restores helpers. Counts include the lead and any independent chats. **Codex 1 stays pinned.** Working and following agents come next, followed by completed agents in order of most recent finish. Free slots sit at the end. Numbers refer to the current positions in the grid and Details. When an agent moves, its colour, transcript, focus, unsent draft and token counts move with it.

| Panes needed | Columns × rows |
| --- | --- |
| 1–4 | 2×2 |
| 5–6 | 3×2 |
| 7–9 | 3×3 |
| 10–12 | 4×3 |
| 13–16 | 4×4 |

Larger teams follow the same pattern. Extra slots are ready to use. Clear unneeded sessions with **Ctrl+N → Clear pane** to collapse empty trailing rows or columns. Columns switches to a grid above four panes.

Click **Codex 1** or **Expand** in any header to enlarge that chat on the left. Other agents stay interactive in a scrollable stack on the right. Drag the bright right edge of the large pane to resize the split. Deck remembers the width. Click another title to switch, or click **Restore** to return to the grid. **Ctrl+E** and **/expand** toggle the selected pane. Choose **F4 → Lead** to start with the lead expanded.

Use **F10** to hide all other chats temporarily. Press **F10** again to return. In very small terminals, Deck temporarily hides Details or shows one editor so you can still type.

The right column lists each pane and its **cumulative token count**. Click a row to focus that editor. Below the list, Deck shows the selected conversation’s status, model, reasoning level, input, cached input, output, reasoning tokens, last call and context limit. Cached input is part of input. Reasoning tokens are part of output. The context limit is the model’s capacity for one request.

**Reported total** adds the available conversation totals across the current grid. It includes earlier turns in reopened chats. Usage updates come from the [Codex app server](https://developers.openai.com/codex/app-server/). For existing chats, Deck also checks the last 2 MiB of the matching local session for a saved count. A dash means no figure was reported. ChatGPT and cloud previews can lack these figures. Use your account settings to check remaining allowance or cost. Press **F12** or type **/details** to hide or restore the column.

## Following a turn

The neon green outline marks your selected editor. Animated status indicators show activity in each pane. Thinking, typing, running commands, planning, searching and editing each have a separate label. Every pane follows its newest text, including panes without focus. Use **Page Up**, **Page Down** or the mouse wheel to review earlier messages. New output in that pane returns it to the latest line. Other panes continue to follow their own streams.

Deck asks the [Codex app server](https://developers.openai.com/codex/app-server/) for automatic reasoning summaries. Public summaries appear as violet **Summary** entries in the transcript when the model supplies them. A turn may show only the activity indicator until the first response arrives. Deck ignores raw reasoning events and keeps private reasoning content out of transcript history.

## Work with a team

In Auto mode, type a task in **Codex 1**. Codex decides whether to delegate. Use **/team** for three helpers, or give a number for a larger or smaller team.

    /team Review this project for correctness, performance, and missing tests. Give me one prioritized report.

    /team 5 Review this project across correctness, performance, reliability, accessibility and tests.

The second example requests five helpers alongside the lead, filling a 3×2 grid. The command accepts 1–16 helpers. The grid can display larger saved teams. Codex controls which helpers actually start, subject to permissions and service limits. Each appears in a free pane as it starts. The lead receives the replies. Each helper uses your account’s capacity. A follow-up typed in a helper pane goes to the lead for routing. Finished helpers can be replaced by the next assignment. Drafts and independent chats stay attached to their original conversations.

Use Solo for independent jobs. Each has its own composer, conversation, model and project folder. For simultaneous edits, assign separate files or choose different existing folders with F3. Sessions in the same folder can change the same files. No copies of a repository are created automatically.

## Controls

| Key | Action |
| --- | --- |
| Click a pane or a Details row | Select any pane |
| Alt+1 through Alt+9 | Select one of the first nine panes |
| Tab or Shift+Tab | Move in the visible grid order |
| Page Up or Page Down | Scroll the current transcript |
| Enter | Send a message, or steer an active turn |
| Alt+Enter | Add a line in terminals that support it |
| F1 | Open help |
| F2 | Search Desktop and CLI sessions, ChatGPT copies or Codex Cloud |
| F3 | Choose a saved project or another folder for a new chat |
| F4 | Grid, wide lead, four columns or single pane |
| F5 | Compact commands, full command details and output, or quiet messages |
| F6 | Auto, Solo or Live |
| F7 | Choose a model and reasoning level together |
| F8 | Interrupt a local turn |
| F9 | Reconnect when idle |
| Ctrl+E | Expand or restore the selected conversation |
| Ctrl+R | Review pending questions in the selected conversation |
| F10 | Zoom the selected pane |
| F11 | Choose access for the selected project folder |
| F12 | Hide or show Details |
| Ctrl+N | Start fresh in a pane. Saved history stays available |
| Ctrl+Q | Exit. Running work and unsent drafts prompt for confirmation |

Use /effort medium or /effort high to set reasoning effort, /name to label a pane, and /more to load older turns. The viewport keeps a bounded amount of history and output for performance. Use the original Codex conversation for long logs and rich attachments. F4, F5 and F12 choices persist locally.

## Follow-up questions

A structured question shows **Needs input** and an amber bar above the editor. Click the bar, press **Ctrl+R** or type **/answer**. If several questions are open, select one. Choose an option or write a custom reply. Press **Esc** to leave it pending. Your normal draft stays in place. Follow-up questions and answers appear in the transcript even in Quiet mode.

Deck checks followed Codex sessions for changes approximately every three seconds. Questions appear when the other client saves them. Matching replies clear the bar. Deck can answer requests it owns. For another client's active session it checks the question again and targets only the original turn. If delivery is unconfirmed, you can copy your answer and open the original conversation. Check there before pasting. The Codex desktop app must be installed for local thread links.

Browser copies and helper previews offer **Open original**. Their replies must be submitted in the source chat. A ChatGPT export is a static snapshot and cannot report new questions.

## Pick up existing sessions

* **F2 → Local Codex** opens a saved conversation for viewing. If you select a lead in pane 1, available helpers can appear beside it. Send a follow-up to resume an idle conversation. /fork followed by a request creates a separate chat.
* **/latest** fills unused slots with recent independent conversations. To choose a specific combination at startup, repeat the --session option with a local Codex thread ID for each pane. Deck expands to fit them. Use --mode solo for independent sessions.
* **Live** periodically checks the signed-in local Codex history for new activity. Another client can report a running Desktop turn as interrupted. Recently updated unfinished turns are treated as potentially active for three minutes. Updates depend on what that client saves to disk. Finish work in the original window before resuming it here. Live can miss a short turn or show a recently interrupted one. It cannot control a separate running client.
* **F2 → Codex Cloud** lists recent tasks and refreshes task status and summaries. Use /open for the original task.
* **F2 → ChatGPT** shows available local copies. /chats fills empty panes with the most recent copies. /open opens the original conversation. /fork followed by a request starts a new Codex chat with an excerpt as untrusted reference material. This sends the excerpt to Codex only when requested. Replies stay in the new Codex chat.
* **/import** accepts a ChatGPT data export ZIP or a conversations JSON file. From PowerShell, run codex-deck --import-chatgpt "C:\path\to\export.zip". Large exports can be imported as individual JSON files. Local history is separate from WSL and other accounts.

## Follow a ChatGPT browser conversation

The optional extension makes a local copy of the text currently displayed in a selected chatgpt.com conversation. It works independently of the Codex CLI session list.

1. Run **codex-deck --connect-browser** once to register the browser helper for this user on Windows or macOS. The command prints the extension folder. Use a stable installation for this feature.
2. In Brave, open **brave://extensions**, enable Developer mode, choose **Load unpacked**, and select the folder printed by the command. In Chrome use **chrome://extensions**. Keep the folder where it is.
3. Open a saved conversation on chatgpt.com, click **Follow in Codex Deck** in the extensions menu, then open Deck. Look for the ON badge. Repeat for up to four conversations. When Deck is already open, changes appear in free panes. Use /chats or F2 to retrieve previous copies.
4. Click the extension again to stop following a tab. Reloading the page or leaving the conversation also stops it. A browser can slow updates on background tabs. A question mark means the tab does not look like a saved chat. An exclamation mark indicates a connection error.

Before moving or removing an installation, run **codex-deck --disconnect-browser** and remove the unpacked extension. Reconnect after moving the package.

The extension requests temporary access to the selected tab, permission to read the displayed messages and question cards and permission to talk to the local helper. It reads up to 12 rendered user and assistant messages, capped at 10,000 characters each. It also reads up to eight visible question cards with up to twelve choices each. It skips form values. If you already installed the unpacked reader, reload it on the extensions page, refresh your chat and enable following again. It can read the selected page after you click the toolbar button. It does not request cookie access. New browser layouts or browser policies may affect compatibility. The extension never posts messages to ChatGPT. Removing the extension stops future browser access.

The regular button follows text only. For visible assistant pictures, right-click the extension icon and choose **Follow with image previews in Codex Deck**. The IMG badge indicates image mode. The reader can include up to four thumbnails with a maximum dimension of 512 pixels. Some content cannot be read under browser security rules. Use `/open` for originals. Click the button again to stop.

## Data and permissions

The local data folder also contains workspace metadata in `workspaces.json`, saved templates in `workflows.json` and cached previews, pasted images and annotated copies in `media`. Treat these as private files. Close Deck before removing caches. Removing media can make some previews unavailable. Use **Save** for pictures you want to keep independently.

**Inherit from Codex** is the default. Deck lets the [local Codex app server](https://developers.openai.com/codex/app-server/) resolve permissions and approvals for new, resumed and forked chats. The bottom bar previews the selected folder's configuration and shows the returned profile when the chat opens. Settings available only inside another client or on the ChatGPT website cannot be imported. Use **F9** while idle to reconnect after changing Codex settings.

Choose the project with **F3**, then press **F11** or type **/access**. A manual choice applies from the next turn to local chats in that exact folder until you close Deck or change it again. Other folders keep their own settings. Finish running turns in the folder first.

| Mode | What it does |
| --- | --- |
| Inherit from Codex | Restore the profile and approval rules supplied by Codex. These may already allow Full Access. |
| Workspace | Allow workspace edits and ask when a command needs more access. |
| Read only | Request a read-only sandbox without escalation. Launching with `--read-only` locks this mode. |
| Full Access | Confirm once to allow commands without routine approvals, network access and file changes outside the project. Use only in trusted folders. |

You can also use **/access inherit**, **/access workspace**, **/access read-only** or **/access full**. Managed policies still apply. Deck sends the choice to Codex and leaves any remaining approval requests and follow-up questions for you to answer. Deck does not edit global Codex settings or copy credentials.

Your user data lives under **%LOCALAPPDATA%\CodexDeck\data** on Windows or **~/Library/Application Support/CodexDeck/data** on macOS. Settings are in prefs.json. Short previews, imported exports and selected browser copies are local plain text under previews.json, chats.json and follow respectively. Close Deck and remove the corresponding copies if you no longer want them on disk. They are excluded from the distribution. Actual Codex messages and model traffic use your existing Codex account.
