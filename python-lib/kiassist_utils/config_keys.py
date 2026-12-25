"""Centralized configuration key constants for KiAssist.

All config keys used in ``~/.kiassist/config.json`` are defined here so
they can be referenced consistently across modules and are easy to audit.
"""


class ConfigKeys:
    """String constants for config.json keys."""

    # Persisted model selections
    LAST_GEMMA_MODEL = "last_gemma_server_model"
    PROVIDER = "last_provider"
    MODEL = "last_model"
    SECONDARY_PROVIDER = "last_secondary_provider"
    SECONDARY_MODEL = "last_secondary_model"

    # Effort levels: low | medium | high | xhigh | max; unset = default
    CLAUDE_EFFORT = "claude_effort"
    CLAUDE_CODE_EFFORT = "claude_code_effort"
    CODEX_EFFORT = "codex_effort"

    # Steps a reply may take before it asks whether to go on
    STEP_LIMIT = "chat_step_limit"

    # Whether the system tells the user when the assistant needs them; unset = yes
    CALL_BACK = "call_back"

    # New parts: into the "project" or the "library" of the user, which is
    # given by its names in KiCad or its paths
    NEW_PARTS_GO = "new_parts_go"
    LAST_SYM_LIB = "last_sym_lib"
    LAST_FP_LIB = "last_fp_lib"
    LAST_MODELS_DIR = "last_models_dir"

    # Fields of new symbols (importer/loaded_part.py), and the symbols of resistors, capacitors…
    SYMBOL_FIELD_DEFAULTS = "symbol_field_defaults"
    SIMPLE_PART_SYMBOLS = "simple_part_symbols"

    # Local llama.cpp engine / Gemma server
    LLAMA_BACKEND = "llama_backend"            # auto | cpu | vulkan | cuda | metal
    LOCAL_N_CTX = "local_n_ctx"                # int; 0 = let --fit decide
    LOCAL_TOOLS_ENABLED = "local_tools_enabled"  # offer MCP tools to local models

    # Key that windows need to use the local server (see server.py)
    SERVER_KEY = "server_key"

    # Config file schema version (for future migrations)
    CONFIG_VERSION = "config_version"
