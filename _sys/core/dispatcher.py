"""
dispatcher.py - Pipeline executor for Portable Dev Environment.
Reads dispatch.json and executes ordered operations per command.
"""
import os
import sys
import json
import datetime
import importlib
from pathlib import Path

_launch_receipt = os.environ.pop("ENGRAM_LAUNCH_RECEIPT", "")
if __name__ == "__main__" and _launch_receipt:
    receipt = Path(_launch_receipt)
    if receipt.parent == Path(os.environ.get("TEMP", "")) and receipt.match("engram-start-*.tmp") and receipt.is_dir():
        receipt.rmdir()

sys_dir = Path(__file__).parent.parent.resolve()
base_dir = sys_dir.parent

sys.path.insert(0, str(sys_dir / "core"))
from root import bootstrap_root_package  # noqa: E402
bootstrap_root_package(sys_dir)

if str(sys_dir) not in sys.path:
    sys.path.insert(0, str(sys_dir))

from core import cli_help, env_ops, env_overrides, provisioner, state_paths


def _load_json(path: Path) -> dict:
    return provisioner.load_json_with_fallback(path, warn_label=path.name)


def _resolve_paths(base_dir: Path, target_sys_dir: Path | None = None) -> dict:
    """Load environment.json and resolve all aliases to absolute Paths."""
    from core.env_loader import EnvironmentLoader
    effective_sys = target_sys_dir if target_sys_dir is not None else sys_dir
    env_cfg = env_overrides.load_override(base_dir, effective_sys)
    config_path = effective_sys / "config" / "environment.json"
    # The physical dispatcher directory overrides even an explicit paths.sys.
    loader = EnvironmentLoader(
        str(config_path), str(base_dir),
        path_overrides={"sys": str(effective_sys)},
    )
    loader.apply_to_os()
    paths = loader.get_paths()
    resolved = {"localappdata": Path(os.environ.get("LOCALAPPDATA", ""))}
    for k, v in paths.items():
        resolved[k] = Path(v)
    # Also inject root and sys for legacy compat
    resolved["root"] = base_dir
    resolved["sys"] = effective_sys
    # Add portable tools for subcommands invoked outside the launcher.
    inherited = os.environ.get("PATH", "")
    path = inherited
    if env_cfg is not None:
        path = env_overrides.prepend_path(env_cfg.path_entries, inherited, base_dir, effective_sys, os.pathsep)
    else:
        env_json_path = effective_sys / "env.json"
        if env_json_path.exists():
            try:
                entries = env_overrides.legacy_path_entries(_load_json(env_json_path), base_dir, effective_sys)
                existing = inherited.split(os.pathsep)
                valid_entries = [entry for entry in entries if entry not in existing]
                if valid_entries:
                    path = os.pathsep.join([*valid_entries, inherited])
            except Exception:
                pass
    if path != inherited:
        os.environ["PATH"] = path
    return resolved


def _build_ctx(cmd: str, extra_args: list) -> dict:
    # Pack commands and Python execution/install use the physical root.
    python_action = cmd == "python" and extra_args[:1] in (["run"], ["use"], ["install"], ["update"])
    paths = {} if cmd in ("apps","pack") or python_action else _resolve_paths(base_dir, sys_dir)
    ctx = {
        "base_dir": base_dir,
        "sys_dir":  sys_dir,
        "paths":    paths,
        "args":     extra_args,
        "command":  cmd,
        "state":    {},
    }
    # Pre-load prior register state for commands that undo it
    if cmd in ("unregister", "menu-disable"):
        for fname in (state_paths.REGISTER_STATE_FILENAME, "install.state.json"):
            sf = paths["state"] / fname
            if sf.exists():
                ctx["prior_state"] = _load_json(sf)
                break
    return ctx


_REGISTER_STATE_KEYS = {"registry_entries"}


def _write_state(ctx: dict) -> None:
    state_dir = ctx["paths"]["state"]
    state_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "timestamp": datetime.datetime.now().isoformat(),
        "base_dir":  str(ctx["base_dir"]),
        **ctx.get("state", {}),
    }
    state_file = state_dir / f"{ctx['command']}.state.json"
    state_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    sys_name = ctx.get("sys_dir", sys_dir).name
    print(f"  [OK] State saved → {sys_name}/data/state/{state_file.name}")
    # install pipeline also performs registration ops → keep register.state.json in sync
    if ctx["command"] != "register" and _REGISTER_STATE_KEYS & ctx.get("state", {}).keys():
        reg_file = state_dir / state_paths.REGISTER_STATE_FILENAME
        reg_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _prune_state(ctx: dict) -> None:
    state_dir = ctx["paths"]["state"]
    for target in (state_paths.REGISTER_STATE_FILENAME,):
        f = state_dir / target
        if f.exists():
            f.unlink()
            print(f"  [OK] State pruned: {f.name}")


def _result_failed(result) -> bool:
    if result is False:
        return True
    if not isinstance(result, dict):
        return False
    return str(result.get("status", "")).lower() in {
        "error", "failed", "failure", "incomplete", "postcondition_failed",
    }


class PipelineHandoff(Exception):
    """An operation asked to be re-run on a runner interpreter (python swap): exit 75, no error output."""


class PipelineFailure(RuntimeError):
    """A failed operation that carries a CLI exit code (e.g. 1, 2, or >= 10: preflight, rolled back, journal)."""

    def __init__(self, message: str, exit_code: int, quiet: bool = False):
        super().__init__(message)
        self.exit_code = exit_code
        self.quiet = quiet  # the operation already reported its findings (e.g. doctor): exit code only


def _cli_exit_code(result) -> int | None:
    if isinstance(result, dict):
        code = result.get("exit_code")
        if isinstance(code, int) and (code == 1 or code >= 10):
            return code
    return None


def _run_operation(op_id: str, op_cfg: dict, ctx: dict):
    module_name = op_cfg["module"]
    method_name = op_cfg.get("method", "main")
    failure     = op_cfg.get("failure_policy", "abort")

    try:
        mod    = importlib.import_module(module_name)
        method = getattr(mod, method_name)
        result = method(ctx)
    except SystemExit:
        raise
    except Exception as e:
        print(f"  [Error] Operation '{op_id}' ({module_name}.{method_name}): {e}")
        if failure in ("continue", "warn"):
            return {"status": "failed", "operation": op_id, "detail": str(e)}
        if isinstance(e, env_ops.JournalError):
            raise PipelineFailure(str(e), 14, quiet=True) from e
        raise

    if (_result_failed(result) and isinstance(result, dict) and result.get("detail") == "usage"
            and failure not in ("continue", "warn")):
        # argparse already printed the usage message: exit with its code, no traceback.
        raise PipelineFailure(f"operation '{op_id}' failed: usage", int(result.get("exit_code") or 2), quiet=True)
    if (_result_failed(result) and isinstance(result, dict) and result.get("quiet")
            and isinstance(result.get("exit_code"), int) and failure not in ("continue", "warn")):
        # the operation already explained itself (refusal, declined prompt, usage): exit code only.
        raise PipelineFailure(f"operation '{op_id}' failed", int(result["exit_code"]), quiet=True)
    if _result_failed(result) and op_cfg.get("quiet_failure") and failure not in ("continue", "warn"):
        raise PipelineFailure(f"operation '{op_id}' failed", 1, quiet=True)
    if _result_failed(result):
        detail = (result.get("detail") or result.get("failed") or result) if isinstance(result, dict) else result
        if failure not in ("continue", "warn"):
            code = _cli_exit_code(result)
            if code is not None:
                raise PipelineFailure(f"operation '{op_id}' failed: {detail}", code)
        print(f"  [Error] Operation '{op_id}' returned failure: {detail}")
        if failure not in ("continue", "warn"):
            raise RuntimeError(f"operation '{op_id}' failed: {detail}")
        if not isinstance(result, dict):
            result = {"status": "failed", "operation": op_id, "detail": detail}
    return result


def run_pipeline(cmd: str, extra_args: list) -> None:
    # Public entry passes its original argv intact; normalize only here.
    if cmd == "rollback":
        cmd, extra_args = "update", ["--rollback", *extra_args]
    if cmd == "open":
        cmd = "start"
    if cmd == "menu":
        if len(extra_args) == 1 and cli_help.wants_help(extra_args):
            cli_help.print_verb_help("menu")
            return
        action = extra_args[0].lower() if extra_args else "status"
        # engram.cmd validates the action and rejects extras once, before setup.
        cmd, extra_args = "menu-" + action, []
    if cmd == "python" and cli_help.wants_python_action_help(extra_args):
        cli_help.print_verb_help("python")
        return
    if cmd == "pack" and cli_help.wants_pack_action_help(extra_args):
        cli_help.print_verb_help("pack")
        return
    dispatch_path = sys_dir / "dispatch.json"
    if not dispatch_path.exists():
        print(f"[Error] dispatch.json not found: {dispatch_path}")
        sys.exit(1)

    help_verb = "open" if cmd == "start" else cmd
    child = cmd in ("python", "apps") and extra_args[:1] == ["run"]
    if not child and help_verb in cli_help.verbs() and cli_help.wants_help(extra_args):
        if len(extra_args) != 1:
            cli_help.usage_error(help_verb, "Help accepts no surplus operands.")
        # one help source for every verb (core/help/<verb>.txt); needs no config, no environment, no network
        cli_help.print_verb_help(help_verb)
        return

    if cmd == "start" and _launch_receipt:
        try:
            env_ops.require_launch_ready(sys_dir)
        except env_ops.JournalError as exc:
            raise PipelineFailure(str(exc), 14) from exc

    cfg        = _load_json(dispatch_path)
    pipelines  = cfg.get("pipelines", {})
    operations = cfg.get("operations", {})

    if cmd not in pipelines:
        print(f"[Error] Unknown command: '{cmd}'")
        print(f"  Available: {', '.join(pipelines.keys())}")
        sys.exit(1)

    ctx = _build_ctx(cmd, extra_args)
    failures = []

    pipeline = pipelines[cmd]
    if cmd == "update" and any(a.split("=", 1)[0] in ("--manual", "--rollback", "--to")
                               for a in extra_args):
        from core import updater
        if updater.manual_scope(updater._parse_args(extra_args)):
            pipeline = ["update.run"]
    for op_id in pipeline:
        if op_id == "state.write":
            if not failures:
                _write_state(ctx)
            continue
        if op_id == "state.prune":
            if not failures:
                _prune_state(ctx)
            continue
        op_cfg = operations.get(op_id)
        if not op_cfg:
            failure = {"status": "failed", "operation": op_id, "detail": "operation is not configured"}
            failures.append(failure)
            print(f"  [Error] Unknown operation '{op_id}'")
            continue
        result = _run_operation(op_id, op_cfg, ctx)
        if isinstance(result, dict) and result.get("handoff"):
            raise PipelineHandoff()
        if _result_failed(result):
            failures.append(result)

    if failures:
        names = ", ".join(str(item.get("operation", "unknown")) for item in failures)
        raise RuntimeError(f"pipeline '{cmd}' incomplete; failed operations: {names}")


def main(argv: list[str]) -> int:
    """CLI entry. Returns the process exit code; a PipelineFailure with a CLI exit code is reported
    and returned instead of surfacing as a traceback with exit code 1."""
    if len(argv) < 2:
        print("Usage: dispatcher.py <command> [args...]")
        return 1
    try:
        run_pipeline(argv[1].lower(), argv[2:])
    except env_overrides.SettingsError as exc:
        print(f"[Error] {exc}")
        return 1
    except PipelineHandoff:
        return 75
    except PipelineFailure as exc:
        if not exc.quiet:
            print(f"[Error] {exc}")
        return exc.exit_code
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["repair"] and {"--resume", "--rollback"}.intersection(sys.argv[2:]):
        executable_dir = Path(sys.executable).resolve().parent
        if executable_dir not in ((sys_dir / "env" / name).resolve() for name in ("python", "python.new")):
            # The separately installed interpreter is already outside the two swap trees.
            os.environ["ENGRAM_IN_RUNNER"] = "1"
    sys.exit(main(sys.argv))
