# KiAssist

AI assistance for KiCad: a desktop app that chats about your project, reads and edits schematics through KiCad's IPC API and MCP tools, and imports and cleans up symbol / footprint libraries.

- **Choose your model.** You can use Google Gemini, Anthropic Claude or OpenAI with your own API key. You can use Ollama or LM Studio. Or you can run Gemma models entirely on your computer through the built-in llama.cpp engine.
- **Project-aware chat.** KiAssist uses the open KiCad project as context. Conversations are saved per project, and the model can call KiCad tools, for example to list symbols, add parts, wire nets or search libraries.
- **Library tools.** You can import parts (LCSC, ZIP, KiCad libraries), generate symbols with AI, and scan and fix libraries.
- **Desktop app.** The window is Python + [pywebview](https://pywebview.flowrl.com/) + Vue 3, and it runs on Windows, macOS and Linux.

## Install (users)

Download the latest build from the [Actions / Releases page](https://github.com/mylonics/KiAssist/releases):

| Platform | Package | Notes |
|---|---|---|
| Windows | `KiAssist-Setup-<version>.exe` | Per-user install, no admin rights needed |
| macOS | `KiAssist-<version>-macos.dmg` | Drag KiAssist.app to Applications |
| Linux | `KiAssist-<version>-x86_64.AppImage` | `chmod +x` it, then run |

On first launch, open **Settings → Models & Keys** and either add a cloud API key or download a local model. KiCad 9 or later must have its IPC API enabled (Preferences → Plugins) for KiAssist to see open projects.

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

This creates `venv/` and installs `python-lib` in editable mode with the AI and dev extras. It also installs the Node packages and builds the frontend.

### Everyday commands

| | Windows | Linux / macOS |
|---|---|---|
| Run the app | `start.bat` | `./start.sh` |
| Live reload (Vite HMR) | `start_dev.bat` | `./start_dev.sh` |
| Verbose logs + DevTools | `start_debug.bat` | `./start.sh --debug` |
| Build the executable | `build.bat` | `./build.sh` |

The start scripts only re-run `pip install` when `pyproject.toml` changes, and `npm ci` when `package-lock.json` changes. They only rebuild the frontend when `src/` is newer than `dist/`, so they're quick after the first run. The logic lives in [`scripts/dev_env.py`](scripts/dev_env.py).

In VS Code you can also debug with `python -m kiassist_utils.main --dev --debug` while `npm run dev` is running. With `--debug`, right-click in the window and choose **Inspect** to open the browser DevTools.

### Tests

```bash
cd python-lib
../venv/Scripts/python -m pytest -q      # Windows
../venv/bin/python -m pytest -q          # Linux / macOS
npm run typecheck                        # frontend (from the repository root)
```

Tests never touch your real settings: `tests/conftest.py` points `KIASSIST_HOME` at a temporary directory.

### Building installers

`build.bat` / `build.sh` produce `dist/KiAssist/` (`dist/KiAssist.app` on macOS). Then:

- **Windows:** `"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" /DMyAppVersion=<version> installer.iss` → `installer-output/`
- **macOS / Linux:** see `.github/workflows/build.yml`, which uses create-dmg and appimagetool.

CI builds all three platforms on every push. The version comes from `python-lib/pyproject.toml`.

## AI providers

| Provider | Setup | Notes |
|---|---|---|
| Google Gemini | API key from <https://aistudio.google.com/apikey> | "Load available models" lists every model your key can use |
| Anthropic Claude | API key from <https://console.anthropic.com/> | |
| OpenAI | API key from <https://platform.openai.com/api-keys> | |
| Ollama / LM Studio | Server URL, e.g. `http://localhost:11434/v1` | Any OpenAI-compatible server |
| Gemma (local) | Download the engine and a model in Settings | Runs fully offline |

API keys are stored in the OS credential store (Windows Credential Manager, macOS Keychain, Secret Service). If no credential store is available, they fall back to `~/.kiassist/config.json`. Environment variables override stored keys: `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and `LOCAL_BASE_URL` for the Ollama/LM Studio URL.

The **main model** handles chat. The **quick model** handles background work such as summarising project context.

### Local models (llama.cpp)

KiAssist runs GGUF models with the official [llama.cpp](https://github.com/ggml-org/llama.cpp) `llama-server`. It downloads a pinned prebuilt release, so no compiler or CUDA toolkit is needed:

- **Acceleration:** Automatic picks CUDA when the NVIDIA driver supports a published CUDA build, then Vulkan, then CPU. macOS builds use Metal. You can override the choice in Settings.
- **Context size:** defaults to 32K tokens. *Auto* lets llama.cpp choose the largest context that fits in memory. The full KiCad tool list needs about 13K tokens, so small contexts automatically drop the tools for that message.
- **Tools:** local models can call KiCad tools, and you can turn this off in Settings.
- The server starts when you first chat (or when you click **Load**). It stops when KiAssist closes, and on Windows it stops even if KiAssist crashes.
- CLI: `python -m kiassist_utils.llama_engine status|install [--backend cpu|vulkan|cuda]`
- Use your own binary with `KIASSIST_LLAMA_SERVER=/path/to/llama-server`. Extra `.gguf` files placed in the models folder appear in the model list.

## Where KiAssist keeps data

| Location | Contents |
|---|---|
| `~/.kiassist/config.json` | Settings, model selections, file-fallback API keys |
| `~/.kiassist/models/` | Downloaded GGUF models (override: `KIASSIST_MODELS_DIR`) |
| `~/.kiassist/llama.cpp/` | The llama-server engine (override: `KIASSIST_ENGINE_DIR`) |
| `~/.kiassist/logs/` | `kiassist.log` (rotating) and `llama-server.log` |
| `~/.kiassist/history.jsonl` | Chats held while no project is selected |
| `<project>/.kiassist/` | That project's chat history and context cache (git-ignored automatically) |
| `%APPDATA%\KiAssist` or `~/.config/kiassist` | Recent projects, library index cache |

Set `KIASSIST_HOME` to relocate everything under `~/.kiassist` (useful for portable installs and tests).

## Troubleshooting

- **The window says "Frontend not found".** Run `npm run build`, or use a start script, which builds it for you.
- **"Another program is using the model server port".** A server from an older KiAssist version may still be running. Use **Stop it** in Settings → Models & Keys → Gemma.
- **A local model replies with nothing, or with "does not fit the context window".** Increase the context size in Settings, focus an agent to reduce the tool list, or switch tools off for local models. `~/.kiassist/logs/llama-server.log` has the details.
- **Something else.** Start with `start_debug.bat` / `./start.sh --debug` and check `~/.kiassist/logs/kiassist.log`.

## Project structure

```
KiAssist/
├── src/                       Vue 3 + TypeScript frontend
│   ├── components/            ChatBox, ModelSettings, KiCadInstanceSelector, importers, …
│   └── composables/           useProviders (shared model state), useApi, useAppSettings, …
├── public/agents/             System prompt + focused agent personas (copied into dist/)
├── python-lib/kiassist_utils/ Python backend
│   ├── main.py                pywebview API (chat streaming, sessions, projects, settings)
│   ├── local_llm.py           Gemma downloads + llama-server lifecycle
│   ├── llama_engine.py        llama.cpp engine download / resolution
│   ├── ai/                    Gemini, Claude, OpenAI, Ollama providers
│   ├── mcp_server.py          KiCad MCP tools (also runnable as `kiassist-mcp`)
│   ├── ipc_workflow.py        Save → edit → reload pipeline for open schematics
│   └── context/               Conversation history, prompts, project context
├── scripts/dev_env.py         Dependency / build freshness checks used by the scripts
├── kiassist.spec              PyInstaller spec
└── installer.iss              Inno Setup script
```

## License

TBD
