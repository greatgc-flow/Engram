import os
from pathlib import Path

REGISTER_STATE_FILENAME = "register.state.json"

# Filenames that look like vendor credentials -- centralized shared constant
# used by _sys/checks/backup_personal_data.py (defensive check on allowlist)
CREDENTIAL_SHAPED_NAMES = frozenset({
    "auth.json", ".credentials.json", "credentials.json", "token.json",
    "hosts.yml",
})

def state_dir(sys_dir: Path) -> Path:
    return sys_dir / "data" / "state"


def package_recovery_markers(sys_dir: Path) -> tuple[Path, Path]:
    state = state_dir(sys_dir)
    return state / "package-registry.json", state / "fixture-packs"

def register_state(sys_dir: Path) -> Path:
    return state_dir(sys_dir) / REGISTER_STATE_FILENAME

def update_dir(sys_dir: Path) -> Path:
    return state_dir(sys_dir) / "update"

def discovery_cache(sys_dir: Path) -> Path:
    return update_dir(sys_dir) / "tool_discovery_cache.json"

def deferred_retries(sys_dir: Path) -> Path:
    return update_dir(sys_dir) / "tool_deferred_retries.json"

def proposals_dir(sys_dir: Path) -> Path:
    return update_dir(sys_dir) / "proposals"

def launcher_log_dir(sys_dir: Path) -> Path:
    return sys_dir / "data" / "logs" / "launcher"
