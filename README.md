# Kodra

Kodra is a multi-provider AI coding agent built around **LLM plans; Python executes**. The model proposes a structured plan. The Python engine validates it, shows proposed file diffs, asks for approval, applies approved operations, runs available verification, and can request bounded, approval-gated repairs.

## Windows per-user installation

From a fresh PowerShell opened in the downloaded or cloned repository, run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

The installer creates a dedicated environment in `%LOCALAPPDATA%\Programs\Kodra`, installs the Python package and `kodra.exe`, adds its Scripts directory to the current user's PATH, and installs a Kodra-owned `.cmd` shim in the existing per-user WindowsApps PATH directory. The shim avoids PowerShell script execution-policy issues. It does not require administrator access, activation, a machine-wide execution-policy change, or a persistent `PYTHONPATH`. Open a new terminal after installation.

```powershell
kodra --version
kodra --help
kodra --list-providers
kodra
```

The current directory becomes the default workspace. Choose another explicitly with `kodra --workspace "C:\Projects\MyApp"`. A reinstall from a newer checkout updates the existing per-user installation. To remove Kodra, run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1`; this removes the Kodra application directory and its user PATH entry, and keeps projects and Windows Credential Manager entries.

The Python package lives in `agent/`; its `pyproject.toml` registers the `kodra` console command. For development without installing globally:

```powershell
agent\.venv\Scripts\python.exe agent\cli_main.py --help
```

## CLI

```powershell
kodra
kodra --provider ollama --model qwen3.5:4b
kodra --provider gemini --workspace "C:\Projects\MyApp"
kodra --task "Add a settings screen and run the existing tests"
kodra --list-providers
```

Interactive commands: `/help`, `/status`, `/providers`, `/models`, `/history`, `/provider NAME [MODEL]`, `/key set PROVIDER`, `/key remove PROVIDER`, and `/quit`. Kodra does not silently fall back to another provider. `--yes` approves only low-risk directory and new-file creation; modifications and commands still require approval.

## Providers and credentials

Adapters are registered for Gemini, OpenAI, Anthropic, OpenRouter, OpenCode Zen, Groq, and Ollama. Hosted model names are configurable with `--model` or `KODRA_MODEL`. Ollama defaults to `qwen3.5:4b`; configure its server with `OLLAMA_HOST`, its context window with `KODRA_CONTEXT_WINDOW` (default 8192), and its generation read timeout with `KODRA_OLLAMA_TIMEOUT_SEC` (default 300 seconds). Ollama's model list and connectivity are checked locally. `/models` queries the selected provider when credentials and connectivity permit.

Hosted credentials can be set for the current process with `GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`, `OPENCODE_API_KEY`, and `GROQ_API_KEY`. Environment variables take precedence over stored values. On Windows, `/key set PROVIDER` stores a key in Windows Credential Manager for the current user, and `/key remove PROVIDER` removes the stored entry. The desktop settings use the same protected store. API keys are never returned by the settings API. Non-Windows CLI sessions can use environment variables; persistent credential editing is Windows-only.

Free model availability changes by provider and over time. OpenRouter supports current `:free` IDs and the `openrouter/free` router subject to account and model limits. Do not assume OpenCode Zen or hosted Groq/Gemini models are free; check the provider's current plan and model catalog. Ollama runs locally, but its compute and memory use depend on the selected model and machine.

## Coding engine and safety

The project inspector discovers common Python, JavaScript/TypeScript, Flutter/Dart, and Go manifests, entry points, tests, and task-relevant source files. It bounds excerpts, estimates context size for Ollama, and redacts common secrets. `.git`, virtual environments, dependency directories, `.env` files, private keys, `.aws`, and `.ssh` are excluded or protected. Repository text is treated as untrusted prompt content.

Plans use structured operations. File creation refuses to overwrite an existing file; modifications and exact replacements show diffs. File operations are confined to the workspace and approval gated. Commands require explicit approval and pass through the existing command policy. Verification only uses installed tools and already-resolved dependencies; Kodra does not install project dependencies. Repair plans are bounded, validated and require fresh approval. A task is not reported complete when verification or saved-content checks fail.

Available verification depends on the selected project and installed tooling. Flutter checks require Flutter and resolved `.dart_tool/package_config.json`; Node checks use existing npm scripts and installed dependencies; Python uses existing tests/compiler; Go checks are only offered when Go is installed.

## Desktop and API

The React/TypeScript desktop source is in `desktop/`. It uses the same FastAPI backend and Python execution engine as the CLI; it does not implement a separate agent. From the repository root, use one terminal for the backend and another for the frontend:

```powershell
agent\.venv\Scripts\python.exe -m uvicorn kodra.server.app:app --host 127.0.0.1 --port 8000
npm.cmd run dev --prefix desktop
```

The current desktop provides workspace selection, project file browsing and editing, planning, approval selection, execution results, repair-plan requests, task history, provider settings, and chat. It is an early desktop-style web interface; it is not yet packaged as a native Windows desktop executable. The backend exposes workspace, file, config, plan, validation, execution, repair, chat, and history endpoints on localhost.

## Development and verification

Backend dependencies and console entry point are declared in `agent/pyproject.toml`. Run backend tests from the repository root using the development venv:

```powershell
$pytestTemp = Join-Path $env:TEMP ("kodra-pytest-" + [guid]::NewGuid().ToString("N"))
agent\.venv\Scripts\python.exe -m pytest agent\tests --basetemp $pytestTemp -q
```

Build and lint the frontend with:

```powershell
npm.cmd run build --prefix desktop
npm.cmd run lint --prefix desktop
```

## Troubleshooting

- If `kodra` is not found, open a new terminal and check that `%LOCALAPPDATA%\Programs\Kodra\venv\Scripts` is in your user PATH. Re-run `install.ps1` to repair/update it.
- If PowerShell blocks the installer script, the command above bypasses policy only for that PowerShell process; it does not change the machine or user execution-policy setting. Organizational policy may still prevent script execution.
- If a provider key is missing, use `/key set PROVIDER`, the desktop settings, or the provider-specific environment variable. `/providers` reports configuration status without revealing keys.
- If Ollama is unavailable, start its local service, check `OLLAMA_HOST`, and confirm the chosen model appears in `ollama list`. For context overflow, lower task context or increase `KODRA_CONTEXT_WINDOW` only if the machine can support it.
- If Gemini or a hosted provider returns an error, check the provider's current model ID, account access, quota, and key. Transient network, 429, and 5xx responses receive bounded retries; authentication and invalid-model errors are returned directly.
- The desktop requires the backend to be running at `127.0.0.1:8000`.

## Current verification status

Automated backend tests and the frontend production build are run during development. Live hosted-provider checks require user credentials. Local model checks require a running Ollama service and installed model. Do not infer that a provider has been live-tested from adapter unit tests or a configured key alone.
