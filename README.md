# KiAssist

AI assistance for KiCad: a desktop app that chats about your project, reads and edits schematics and boards through KiCad 11, finds and places parts, and repairs symbol and footprint libraries.

- **Choose your model.** You can use your Claude or ChatGPT subscription through Claude Code or Codex. You can use Google Gemini, Anthropic Claude or OpenAI with your own API key. You can use Ollama or LM Studio. Or you can run Gemma models entirely on your computer through the built-in llama.cpp engine.
- **Project-aware chat.** KiAssist uses the open KiCad project as context. Conversations are saved per project, and the model can call KiCad tools, for example to list symbols, add parts, wire nets or search libraries.
- **Say exactly what you mean.** `@` picks a part or net while you type, and `/` starts a skill, also one of your own. PDFs, parts lists, firmware files and pictures go with a message. Findings of the check can be collected and solved in one draft.
- **Changes you see first.** Every edit is worked out on a copy and checked with ERC or DRC. You see a picture and the list of changes before it goes into your design, where one Undo takes it back. You can comment on the picture, leave parts of a change out, or say what should be different.
- **What is drawn already stays.** The assistant can swap two lines, put a resistor into one, exchange a regulator for another type, rename a net, or move a circuit to its own sheet. Everything else keeps its place, its reference and its connections, on the board too.
- **Checks with evidence.** Electrical rules, your own requirements and, if you like, a model that compares the design with the datasheets. Each finding says how it is known, and what nobody looked at is listed too.
- **Several chats, easy to find.** Each chat gets a short title, and the list says which one works, waits for you, has a new answer or failed. You can search what was said, and rename, save or delete a chat. While a reply runs, you can read another chat, or ask a question beside the reply: it is answered at once and changes nothing.
- **What it talks about stands beside the chat.** A change with its picture, the page of a datasheet that an answer names, with what was read there marked, and the curves of a simulation.
- **From the schematic to a routed board.** Hierarchical sheets, an outline that fits your enclosure, net classes and design rules, capacitors placed next to the pin they serve, track widths and impedances worked out from your stackup, a score for the placement, and automatic routing with [KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools), which KiAssist downloads when you first need it and agree.
- **Compared with the real thing.** A symbol and its footprint with the pin table of the datasheet, the schematic with the pins your firmware uses, and the board with your enclosure on a print in real size.
- **Up to the first test.** Supplies and pinouts at a glance, a parts list with stock and prices, a check before you order, the files for the board maker with part rotations as JLCPCB counts them, a plan for the first measurements, and what changed since an earlier version.
- **One search for parts.** Type a part number, a value such as "resistor 4.7k 0603", what the part has to do, or a link from a shop, or drop the files of a CAD site. KiAssist looks through your design and libraries first, then at JLCPCB, with values, stock and price side by side if you like. You see the symbol, the footprint, the 3D model and if they fit together before you save the part or place it. No assistant is needed.
- **Finds the datasheet.** By the address in the design, and where that is missing or dead by the part number, at the maker or at LCSC. Only the part number is sent, and a PDF about another part is not taken.
- **Symbols from a datasheet.** When nobody has a symbol of a part, the assistant draws it from the pin table of its datasheet. You look at it on the same page before it is saved.
- **Beside your schematic and board.** The dock sits in KiCad's Schematic Editor, and a button in the PCB Editor opens it there. It knows what you selected, puts parts on your cursor, says where the board differs from the schematic, and tries another footprint for the selected parts. The same tools also work in Claude Code.
- **Libraries that work.** KiAssist says what KiCad cannot use in a library, and why. It shows each repair before it makes it, and can take it back.
- **Desktop app.** The window is Python + [pywebview](https://pywebview.flowrl.com/) + Vue 3, and it runs on Windows, macOS and Linux.

## Install (users)

Download the latest build from the [Actions / Releases page](https://github.com/mylonics/KiAssist/releases):

| Platform | Package | Notes |
|---|---|---|
| Windows | `KiAssist-Setup-<version>.exe` | Per-user install, no admin rights needed |
| macOS | `KiAssist-<version>-macos.dmg` | Drag KiAssist.app to Applications |
| Linux | `KiAssist-<version>-x86_64.AppImage` | `chmod +x` it, then run |

On first launch, open a project and choose who answers in the chat: a [subscription](#use-a-subscription), a model with an API key, or one that runs on your computer. Parts, checks and libraries work without it. Editing schematics and boards needs **KiCad 11** (release candidate 1 or later); reading works without it. [KICAD_INTERFACE_REFERENCE.md](KICAD_INTERFACE_REFERENCE.md) has the details.

### Connect it to KiCad

Open KiCad and its Schematic Editor once, close KiCad, and click **Settings → KiCad → Connect to KiCad**. This does three things:

- It turns on KiCad's API.
- It adds the dock to the Schematic Editor's **Remote Symbols** panel (**View → Panels → Remote Symbols**). The panel works while KiAssist runs.
- It adds the button **KiAssist** to the toolbar of the PCB Editor, which has no such panel. The button shows the dock as a small window that stays above KiCad, and starts KiAssist if it does not run. `KiAssist --dock` does the same.

### Use a subscription

KiAssist can answer through Claude Code or Codex. Your Claude or ChatGPT plan then pays for the chat, within its limits, and you need no API key.

1. Install [Claude Code](https://code.claude.com/docs/en/setup) (2.1.280 or later) or [Codex](https://developers.openai.com/codex/cli) (0.179 or later).
2. Sign in in a terminal, with `claude auth login` or `codex login`.
3. Choose **Claude Code** or **Codex** in **Settings → Assistant**. It shows the account that pays.

KiAssist runs the program that you installed and does not see your sign-in. If the program has an API key, for example from `ANTHROPIC_API_KEY` in your environment, it uses that and each request is billed by use. The settings tell you when this is so.

When a limit of your plan is reached, the chat says when it is over. It can go on by itself then, if KiAssist still runs.

### Use the tools in Claude Code

Needs [uv](https://docs.astral.sh/uv/) and KiCad 11:

```
/plugin marketplace add mylonics/KiAssist
/plugin install kiassist@kiassist
```

Claude Code then asks before a change goes into your design, and the question lists exactly what changes. From version 2.1.199 on it also asks in the modes that otherwise allow everything. Other MCP clients can start the server with `uv run --no-project --script <repository>/plugin/server.py`.

## Development

### Prerequisites

- **Python 3.12.** Exactly 3.12: `pywebview`'s Windows backend and some pinned dependencies do not support other versions yet.
- **Node.js 20+**
- **Linux only:** `python3-dev libgirepository1.0-dev gir1.2-webkit2-4.1 libcairo2-dev pkg-config python3-gi python3-gi-cairo gir1.2-gtk-3.0`
- **Windows:** the WebView2 runtime (included in Windows 10/11)

### First-time setup

```bash
# Windows
setup_env.bat              # add --with-engine to pre-download the local-model engine

# Linux / macOS
bash setup_env.sh
```

This creates `venv/` and installs `python-lib` in editable mode with the AI and dev extras. It also installs the Node packages and builds the frontend. [T3 Code](https://github.com/pingdotgg/t3code) does this by itself for each new worktree, see `t3.json`.

### Everyday commands

| | Windows | Linux / macOS |
|---|---|---|
| Run the app | `start.bat` | `./start.sh` |
| Live reload (Vite HMR) | `start_dev.bat` | `./start_dev.sh` |
| Verbose logs + DevTools | `start_debug.bat` | `./start.sh --debug` |
| Build the executable | `build.bat` | `./build.sh` |

The start scripts only re-run `pip install` when `pyproject.toml` changes, and `npm ci` when `package-lock.json` changes. They only rebuild the frontend when `src/` is newer than `dist/`, so they're quick after the first run. The logic lives in [`scripts/dev_env.py`](scripts/dev_env.py).

The windows talk to KiAssist's local server on `127.0.0.1:42001`; `KIASSIST_PORT` picks another port. KiCad's panel has that address in its settings, so set KiCad up again after a change.

In VS Code you can also debug with `python -m kiassist_utils.main --dev --debug` while `npm run dev` is running. With `--debug`, right-click in the window and choose **Inspect** to open the browser DevTools.

### Tests

```bash
cd python-lib
../venv/Scripts/python -m pytest -q      # Windows
../venv/bin/python -m pytest -q          # Linux / macOS
npm run typecheck                        # frontend (from the repository root)
```

How well the assistant works with a model is measured with 44 small tasks: `python -m evals run` in `python-lib/`. This uses a real model and its tokens; see [evals/README.md](python-lib/evals/README.md).

Tests never touch your real settings: `tests/conftest.py` points `KIASSIST_HOME` at a temporary directory. Tests that run the real KiCad 11 are skipped when it is not installed; `-m "not kicad"` leaves them out.

### Building installers

`build.bat` / `build.sh` produce `dist/KiAssist/` (`dist/KiAssist.app` on macOS). Then:

- **Windows:** `"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" /DMyAppVersion=<version> installer.iss` → `installer-output/`
- **macOS / Linux:** see `.github/workflows/build.yml`, which uses create-dmg and appimagetool.

CI builds all three platforms on every push. The version comes from `python-lib/pyproject.toml`.

## AI providers

| Provider | Setup | Notes |
|---|---|---|
| Google Gemini | API key from <https://aistudio.google.com/apikey> | **Try the key** also lists every model of your key |
| Anthropic Claude | API key from <https://console.anthropic.com/> | |
| OpenAI | API key from <https://platform.openai.com/api-keys> | |
| Claude Code | Claude Code, signed in to your Claude account | Uses your Claude subscription |
| Codex | Codex 0.179 or later, signed in to your ChatGPT account | Uses your ChatGPT subscription |
| Ollama / LM Studio | Server URL, e.g. `http://localhost:11434/v1` | Any OpenAI-compatible server |
| Gemma (local) | Download the engine and a model in Settings | Runs fully offline |

API keys are stored in the OS credential store (Windows Credential Manager, macOS Keychain, Secret Service). If no credential store is available, they fall back to `~/.kiassist/config.json`. Environment variables override stored keys: `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and `LOCAL_BASE_URL` for the Ollama/LM Studio URL.

**Settings → Assistant** has two choices: who answers in the chat, and who does small tasks such as describing the project and naming chats. A quick and cheap model is enough for those. If the chat is answered on your computer, its title is the start of your first message, so that nothing leaves it. The system also tells you when the assistant needs an answer or has finished something long while you look at something else; the same page turns that off. On Linux this needs `notify-send`.

### Claude Code and Codex

KiAssist starts the installed program in the background and talks to it over its standard input and output, one process for each chat. The model gets KiAssist's instructions and tools, but not the program's own tools, settings, instruction files or MCP servers. KiAssist runs the tools itself, so changes need your approval as with every other model.

- KiAssist looks for the programs in `PATH` and where their installers put them. `KIASSIST_CLAUDE` and `KIASSIST_CODEX` give another path.
- KiAssist keeps a program running between messages, so that the next one is fast. It ends an hour after the last message, or when KiAssist closes.

### Local models (llama.cpp)

KiAssist runs GGUF models with the official [llama.cpp](https://github.com/ggml-org/llama.cpp) `llama-server`. It downloads a pinned prebuilt release, so no compiler or CUDA toolkit is needed:

- **Acceleration:** Automatic picks CUDA when the NVIDIA driver supports a published CUDA build, then Vulkan, then CPU. macOS builds use Metal. You can override the choice in Settings.
- **Context size:** defaults to 32K tokens. *Auto* lets llama.cpp choose the largest context that fits in memory. The KiCad tools need about 6K tokens, more when the model asks for further ones. Small contexts automatically drop the tools for that message.
- **Tools:** local models can call KiCad tools, and you can turn this off in Settings.
- The server starts when you first chat (or when you click **Start** at the model). It stops when KiAssist closes, and on Windows it stops even if KiAssist crashes.
- CLI: `python -m kiassist_utils.llama_engine status|install [--backend cpu|vulkan|cuda]`
- Use your own binary with `KIASSIST_LLAMA_SERVER=/path/to/llama-server`. Extra `.gguf` files placed in the models folder appear in the model list.

## Where KiAssist keeps data

| Location | Contents |
|---|---|
| `~/.kiassist/config.json` | Settings, model selections, the local server's key, file-fallback API keys |
| `~/.kiassist/models/` | Downloaded GGUF models (override: `KIASSIST_MODELS_DIR`) |
| `~/.kiassist/llama.cpp/` | The llama-server engine (override: `KIASSIST_ENGINE_DIR`) |
| `~/.kiassist/router/` | KiCadRoutingTools with its own Python, once you installed it |
| `~/.kiassist/logs/` | `kiassist.log` (rotating) and `llama-server.log` |
| `~/.kiassist/history.jsonl`, `titles.json` | Chats held while no project is selected, and their titles |
| `~/.kiassist/simulations/` | The curves of the last 100 simulations |
| `<project>/.kiassist/` | That project's chats and their titles, files added to messages, datasheets and caches, which git ignores, and your requirements, dismissed findings, parts compared with their datasheet, blocks and skills, which it keeps |
| `%APPDATA%\KiAssist` or `~/.config/kiassist` | Recent projects, library index cache |

Set `KIASSIST_HOME` to relocate everything under `~/.kiassist` (useful for portable installs and tests).

## Troubleshooting

- **The window says "Frontend not found".** Run `npm run build`, or use a start script, which builds it for you.
- **KiCad's panel shows an error or "KiAssist is not running".** Start KiAssist. If another program uses port 42001, KiAssist takes a free port and the panel cannot find it; the log says so.
- **"Another program is using the model server port".** A server from an older KiAssist version may still be running. Use **Stop it** in **Settings → Assistant → Gemma 4 (Local)**.
- **A local model replies with nothing, or with "does not fit the context window".** Increase the context size in Settings, or switch tools off for local models. `~/.kiassist/logs/llama-server.log` has the details.
- **The PCB Editor has no button for KiAssist.** Close the PCB Editor and open it again. The button needs KiCad's API, and **Settings → KiCad** says if it is on.
- **Claude Code or Codex is "not installed", but it is.** Set `KIASSIST_CLAUDE` or `KIASSIST_CODEX` to the full path of the program and start KiAssist again.
- **Something else.** **Settings → For developers → Show the log** shows what is sent to the model and what comes back. Or start with `start_debug.bat` / `./start.sh --debug` and check `~/.kiassist/logs/kiassist.log`.

## Project structure

```
KiAssist/
├── src/                       TypeScript frontend
│   ├── components/            The chat, the check and the pages of the main window (Vue 3)
│   ├── composables/           What the pages share: useProviders, useDesign, usePartsPage, …
│   ├── dock/                  Dock and review window, with the same chat and check
│   └── shared/                Calls, events, colors, and the work on parts, chat and board for both
├── public/agents/             System prompt + skills (copied into dist/)
├── python-lib/kiassist_utils/ Python backend
│   ├── main.py                Backend (chat, sessions, projects, settings) and windows
│   ├── server.py              Local server behind every window
│   ├── events.py, runs.py     What the windows are told, and the running reply
│   ├── local_llm.py           Gemma downloads + llama-server lifecycle
│   ├── llama_engine.py        llama.cpp engine download / resolution
│   ├── ai/                    Gemini, Claude, OpenAI, Ollama, Claude Code and Codex providers
│   ├── mcp_server.py          KiCad MCP tools (also runnable as `kiassist-mcp`)
│   ├── tool_catalog.py        Which tools the model gets, and when
│   ├── tool_policy.py         What each tool may change
│   ├── design_api.py, design_review.py  Checks, parts, orders and versions for the windows
│   ├── loading_api.py, part_api.py  Finding a part, looking at it, saving and placing it
│   ├── board_api.py, library_api.py  The board beside its schematic; what is wrong in a library
│   ├── datasheets.py          Finds, keeps and searches datasheets
│   ├── beside_api.py          What stands beside the chat: pages of datasheets and curves
│   ├── message_api.py         Files, picked names and skills in a message
│   ├── chats_api.py           The list of chats, their titles, and questions beside a running reply
│   ├── kicad/                 Drafts, checks and pictures through KiCad 11
│   ├── importer/              Parts from JLCPCB, EasyEDA, files and datasheets, and the libraries they go into
│   ├── kicad_parser/          Readers for KiCad files, writers for libraries
│   └── context/               Conversation history, prompts, project context
├── python-lib/evals/          Tasks that measure the assistant with a real model
├── plugin/, .claude-plugin/   Plugin for Claude Code
├── scripts/dev_env.py         Dependency / build freshness checks used by the scripts
├── kiassist.spec              PyInstaller spec
└── installer.iss              Inno Setup script
```

## License

KiAssist is licensed under the [Apache License 2.0](LICENSE).

The packages it uses keep their own licenses. Two of them have conditions of their own when you pass on a built KiAssist: `easyeda2kicad`, which imports parts from LCSC, is under AGPL-3.0, and `occt-import-js`, which shows 3D models, is under LGPL-2.1.

The router KiCadRoutingTools is not part of KiAssist. It is under the MIT License and downloaded only when you agree. The list of part rotations for JLCPCB comes from [pcb-kit](https://github.com/somebox/pcb-kit), also under the MIT License; its notice is in the file.
