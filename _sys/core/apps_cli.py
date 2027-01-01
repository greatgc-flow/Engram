"""Keyboard picker and command interface. Preview never implies approval."""

import json
import os
import sys
import zipfile
from collections import Counter
from pathlib import Path

from core import apps_catalog, apps_environment_cli, apps_environment_ops, apps_plan, apps_store, cli_help, env_ops


def _parser():
    p = cli_help.CliParser("apps")
    p.add_argument(
        "action",
        nargs="?",
        choices=[
            "list",
            "inventory",
            "enable-packs",
            "import",
            "compare",
            "cache",
            "recover",
            "why",
            "plan",
            "check",
            "apply",
            "path",
            "review-portakit",
            "verify-model",
            "stage-system",
            "review-system",
            "check-system",
            "system-result",
            "detach-system",
            "import-settings",
        ],
    )
    p.add_argument("name", nargs="?")
    for opt in ("add", "feature", "choose", "setting"):
        p.add_argument("--" + opt, action="append", default=[])
    p.add_argument("--allow-in-use", action="append", default=[], metavar="ID@scope")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--from", dest="source")
    source.add_argument("--exit-code", type=int)
    p.add_argument("--lock")
    p.add_argument("--root", dest="inventory_roots", action="append", type=Path)
    p.add_argument("--write-report", type=Path)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--include-plugins", action="store_true")
    mode = p.add_mutually_exclusive_group()
    for opt in ("update", "rollback", "remove"):
        mode.add_argument("--" + opt, action="store_true")
    p.add_argument("--offline", "--off", action="store_true")
    for opt in ("json", "details", "portable-only", "all"):
        p.add_argument("--" + opt, action="store_true")
    for opt in (
        "category",
        "overlay",
        "save-profile",
        "profile",
        "write-plan",
        "plan",
        "approve",
    ):
        p.add_argument("--" + opt)
    return p


INVENTORY_TEXT_CONTROLS = {code: f"\\x{code:02x}" for code in (*range(32), *range(127, 160))}


def _environment_line(row):
    count = f"{row['package_count']} packages"
    if row["unconfirmed_package_count"]:
        count += f", {row['unconfirmed_package_count']} unconfirmed"
    if "future takeover" in row["actions"]:
        action = "Future takeover"
    elif "existing owner" in row["actions"]:
        action = "Retain"
    else:
        action = "Held · inspect" if row["candidate"] else "Inspect"
    return (f"  {row['path']} | {row['manager']} {row['role']} | {count} | "
            f"{row['owner']} | {action} | {row['reason']}")


def _inventory_lines(report, details):
    for install in report["installations"]:
        yield f"{install['root']}  ({install['folders_scanned']} folders, {install['seconds']:.3f}s)"
        rows = install["environments"]
        candidates = [row for row in rows if row["candidate"]]
        yield "Future takeover candidates"
        yield from (_environment_line(row) for row in candidates)
        if not candidates:
            yield "  None observed"
        candidate_paths = {row["path"] for row in candidates}
        for row in install["components"]:
            if (row["relationship"] == "top-level" and row["identity"] != "confirmed"
                    and row["environment"]["path"] in candidate_paths):
                yield f"  {row['path']} | Unconfirmed top-level package | {row['reason']}"
        for known, heading in ((True, "Known owners"), (False, "Unknown owners")):
            yield heading
            for row in rows:
                if not row["candidate"] and "size_bytes" not in row and (row["owner"] != "unknown") == known:
                    yield _environment_line(row)
            temp = install["temporary_storage"]
            if known and temp["environment_count"]:
                yield (f"  Engram temp and cache | {temp['environment_count']} environments | "
                       f"{temp['size_bytes']:,} bytes observed | Engram storage | Retain")
        packages = sum(row["package_count"] for row in rows)
        unconfirmed = sum(row["unconfirmed_package_count"] for row in rows)
        yield (f"Totals | {len(rows)} environments | {packages} confirmed packages | "
               f"{unconfirmed} unconfirmed package candidates | {len(install['components'])} component rows")
        limits = Counter(row["reason"] for row in install["limits"])
        yield f"Coverage limits | {sum(limits.values())}"
        for reason, count in sorted(limits.items()):
            yield f"  {count} {reason}"
        if not details:
            yield "Use --details for component membership and individual coverage limits, or --json for all records."
            continue
        yield "Environment evidence"
        for row in rows:
            if "size_bytes" in row:
                yield _environment_line(row)
            yield f"  {row['path']} ({row['manager']}) | {', '.join(row['evidence'])}"
        yield "Components"
        for row in install["components"]:
            version = f" {row['version']}" if row["version"] else ""
            env = row["environment"]
            membership = f" | Environment: {env['path']} ({env['manager']})" if env else ""
            yield (f"  {row['path']} | {row['role']} | {row['name']}{version} | {row['owner']} | "
                   f"{', '.join(row['actions'])} | {row['reason']} | [{', '.join(row['evidence'])}]{membership}")
        yield "Individual coverage limits"
        for row in install["limits"]:
            yield f"  {row['path']} | {row['reason']}"


def _inventory_text_lines(report, *, details=False):
    for line in _inventory_lines(report, details):
        yield line.translate(INVENTORY_TEXT_CONTROLS)


def _alternatives(c, key):
    return {k: v["options"] for k, v in c["choices"].items() if key in v["options"]}


def _dependents(c, chosen, choices, installed):
    parents = {}
    for key in chosen:
        graph, _, _ = apps_plan._graph(c, apps_plan.intent([key], choices=choices), installed)
        for dep in graph:
            if dep != key:
                parents.setdefault(dep, set()).add(key)
    return parents


def _line(text):
    """Leave the final terminal column free on an 80-column display."""
    import unicodedata

    cells = 0
    for i, ch in enumerate(text):
        cells += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if cells > 76:
            return text[:i] + "..."
    return text


def select(c, ask=input, *, choices=None, initial=(), managed=None):
    installed = {key: row["ref"] for key, row in (managed or {}).items()}
    changes = {key for key, ref in installed.items() if key in c["items"]
               and apps_plan.digest(c["items"][key]["variants"][0]) != ref}
    reselect = set()
    if "notepad++" in changes:
        reselect = apps_plan.PLUGINS.keys() & installed.keys()
        changes.update(reselect)
    keys, chosen, query, page = sorted(c["items"]), set(), "", 0
    for key in initial:
        chosen.add("@" + key[7:] if key.startswith("choose.") else c["aliases"].get(key, key))
    tasks = set(c["profiles"]) | set(c["features"]) | {"@" + k for k in c["choices"]}
    while True:
        required = _dependents(c, chosen, choices, installed)
        scope, _, term = query.partition(" ")
        if not scope.startswith("@"):
            scope, term = "", query
        profile = c["profiles"].get(scope[1:]) if scope else None
        visible = []
        for key in keys:
            item = c["items"][key]
            if scope == "@selected":
                if key not in chosen and key not in required:
                    continue
            elif managed is not None and scope in ("@installed", "@updates"):
                if key not in (changes if scope == "@updates" else installed):
                    continue
            elif profile is not None:
                if key not in profile:
                    continue
            elif scope and scope != "@" + item["route"].lower():
                continue
            if term.strip() in (key + " " + item["category"]).lower():
                visible.append(key)
        print("Engram apps | P portable, C conditional, S system, D data, M manual")
        print("[x] selected  [+] required  | /@P portable | /@selected | back clears filter")
        if managed is not None:
            print("Managed files: /@installed | /@updates changed pins and plugin reselection")
        summary = ", ".join(sorted(chosen)) or "none"
        print(_line(f"Filter: {query or 'all'} | Selected: {summary}"))
        if not visible:
            print("No matches. Use back to clear the filter.")
        rows = visible[page : page + 10]
        for n, key in enumerate(rows, 1):
            row = c["items"][key]
            mark = "x" if key in chosen else "+" if key in required else " "
            reason = "by " + ", ".join(sorted(required[key])) if mark == "+" else row["category"]
            if key in installed and mark != "+":
                target = row["variants"][0]["pin"]
                if key in reselect:
                    reason = f"reselect for editor -> {target}"
                elif key in changes:
                    reason = f"{managed[key].get('pin', 'installed')} -> {target}"
                else:
                    reason = f"current {target}"
            print(_line(f"{n:2} [{mark}] {row['route']} {key:22} {reason}"))
        cmd = ask(
            "N toggle | none clear all | ?N info | ? tasks | /find | n/p | enter plan | q > "
        ).strip()
        if cmd in ("back", "\x1b") and (query or page):
            page, query = 0, ""
            continue
        if cmd in ("q", "back", "\x1b"):
            return None
        if cmd == "?":
            print("Toggle with :NAME or browse a kit with /@pk.text")
            for key in sorted(tasks):
                print(":" + key)
        elif cmd == "none":
            chosen.clear()
            page = 0
        elif cmd.startswith(":") and cmd[1:] in tasks:
            chosen.symmetric_difference_update([cmd[1:]])
        elif cmd.startswith("/"):
            page, query = 0, cmd[1:].lower()
        elif cmd == "n" and page + 10 < len(visible):
            page += 10
        elif cmd == "p":
            page = max(0, page - 10)
        elif not cmd and chosen:
            return sorted(chosen)
        elif cmd.lstrip("?").isdecimal() and 1 <= int(cmd.lstrip("?")) <= len(rows):
            key = rows[int(cmd.lstrip("?")) - 1]
            if cmd.startswith("?"):
                item = c["items"][key]
                print(_line(f"{key} {item['variants'][0]['pin']} | {item['owner']}"))
                print(_line("Check: " + item["probe"]))
                print(
                    "Requires:",
                    c["items"][key]["requires"],
                    "Compare:",
                    _alternatives(c, key),
                )
            else:
                if key in required:
                    print("Required by:", ", ".join(sorted(required[key])))
                    if (
                        ask(
                            "Type REMOVE to drop these selections too [cancel]: "
                        ).strip()
                        != "REMOVE"
                    ):
                        continue
                    chosen.difference_update(required[key])
                    chosen.discard(key)
                else:
                    chosen.symmetric_difference_update([key])


_path = apps_environment_cli.caller_path


def _print_writer_review(body):
    if body["intent"].get("exact"):
        for key, (before, after) in body.get("writer_review", {}).get("targets", {}).items():
            print(key, before or "unknown", "->", after or "unknown")
    for key, project, policy in body.get("writer_review", {}).get("consumers", ()):
        print(key, project, ", ".join(f"{kind.replace('_', ' ')} {value}" for kind, value in policy.items()))
    for key in body["intent"].get("allow_in_use", ()):
        print("Allow in use", key)


def _print_plan(body):
    for key, guidance in body["feature_guidance"].items():
        print("Feature", key, "-", guidance)
    for row in body["actions"]:
        print(row["route"], row["operation"].upper(), row["id"], row["variant"])
        print("  ", row["reason"])
    print(
        body["status"],
        "| max transfer bytes",
        sum(x["download_bytes"] for x in body["actions"]),
    )
    _print_writer_review(body)
    print("Approval digest:", apps_plan.digest(body))


def _publish_plan(body, options):
    envelope = {"body": body, "digest": apps_plan.digest(body)}
    command = None
    if options.write_plan and body["status"] == "READY":
        with _path(options.write_plan).open("x", encoding="utf-8") as output:
            json.dump(envelope, output, indent=2)
        command = apps_environment_ops.format_command("engram", "apps", "apply", "--plan",
                                                       str(_path(options.write_plan)), "--approve", envelope["digest"])
        if options.json:
            print(command, file=sys.stderr)
    if options.json:
        print(json.dumps(envelope))
        return envelope
    if body.get("kind") == "scoped-provisioner":
        _print_writer_review(body)
        print("Source:", body["source"])
        print("Approval digest:", envelope["digest"])
    else:
        _print_plan(body)
    if command:
        print(command)
    return envelope


PROFILE_FIELDS = ("requested", "features", "choices", "portable_only", "offline")


def _save_selection(path, request):
    with path.open("x", encoding="utf-8") as stream:
        json.dump({k: request[k] for k in PROFILE_FIELDS}, stream, indent=2)


def _load_selection(a):
    doc = apps_catalog.read(_path(a.profile))
    if not isinstance(doc, dict) or set(doc) != set(PROFILE_FIELDS):
        raise ValueError("Invalid selection profile")
    for name in ("requested", "features", "choices"):
        if not isinstance(doc[name], list):
            raise TypeError("Invalid profile list")
    for name in ("portable_only", "offline"):
        if type(doc[name]) is not bool:
            raise ValueError("Invalid profile switch")
        setattr(a, name, getattr(a, name) or doc[name])
    a.add = [apps_catalog.valid_id(key) for key in doc["requested"]]
    a.feature = [apps_catalog.valid_id(key) for key in doc["features"]]
    replacements = {pair.partition("=")[0] for pair in a.choose}
    for item in doc["choices"]:
        if not isinstance(item, dict) or item.keys() != {"group", "selected"}:
            raise ValueError("Invalid profile choice")
        if item["group"] in replacements:
            continue
        a.choose.append(
            apps_catalog.valid_id(item["group"])
            + "="
            + apps_catalog.valid_id(item["selected"])
        )


def _run_program(root, args, parser):
    import subprocess

    if len(args) < 2 or (len(args) > 2 and args[2] != "--"):
        parser.error("Use run ID [-- ARG ...]")
    if ":" in args[1]:
        return apps_environment_cli.launch(root, args[1], args[3:], _path("."))
    key = apps_catalog.valid_id(args[1])
    item = apps_catalog.load(root)["items"].get("7zip" if key == "7z" else key)
    if not item or item["owner"] != "file" or item["route"] not in ("P", "C"):
        raise ValueError("Select a managed program")
    exe = apps_store.location(root, key)
    expected = "7z.exe" if key == "7z" else Path(item["variants"][0]["bins"][0]).name
    if exe.suffix.lower() != ".exe" or exe.name.casefold() != expected.casefold():
        raise ValueError("Expected the managed executable")
    return subprocess.run([str(exe), *args[3:]], cwd=_path("."), check=False).returncode


def _import(root, a, parser):
    from core import apps_import

    if not a.source or any(
        v
        for k, v in vars(a).items()
        if k not in ("action", "name", "source", "json", "save_profile", "dry_run", "include_plugins")
    ):
        parser.error("Use import --from DIR|KIT.json [--dry-run | --save-profile FILE] [--json]")
    if a.action == "path":
        if not a.name or a.json or a.save_profile or a.dry_run:
            parser.error("Use path ID --from DIR")
        matches = [
            row["entry"]
            for row in apps_import.inspect(root, _path(a.source), a.name)
            if row.get("entry")
        ]
        if len(matches) != 1:
            raise ValueError("No unique verified ContentFlow receipt")
        print(matches[0])
        return 0
    if a.name or (a.dry_run and a.save_profile):
        parser.error("Use --dry-run or --save-profile FILE")
    source = _path(a.source)
    rows = (apps_import.personal_kit(root, source) if source.is_file()
            else apps_import.inspect(root, source))
    for row in rows:
        row.pop("entry", None)  # Only the explicit path command returns local paths.
    plugins = {
        key: state
        for row in rows if row["selectable"]
        for key, state in row.get("plugins", {}).items()
    }
    if a.json:
        print(json.dumps(rows))
    else:
        print(
            "Read-only review. Only selected IDs are exported. Review the new install plan separately."
        )
        for row in rows:
            print(
                row["id"],
                row["state"],
                row["legacy"],
                "->",
                row["candidate"],
                row["owner"],
                "selectable" if row["selectable"] and (a.include_plugins or not row.get("plugin"))
                else "review",
            )
        for key, state in plugins.items():
            print("  Plugin", key, state)
        if not a.include_plugins and ("DETECTED" in plugins.values() or any(
            r.get("plugin") and r["selectable"] for r in rows
        )):
            print("Use --include-plugins with --save-profile to select plugin IDs.")
    if a.save_profile:
        output = _path(a.save_profile)
        if output.resolve().is_relative_to(source.resolve()):
            raise ValueError("Save the selection outside the original tree")
        chosen = [row["id"] for row in rows
                  if row["selectable"] and (a.include_plugins or not row.get("plugin"))]
        if a.include_plugins:
            chosen.extend(key for key, state in plugins.items() if state == "DETECTED")
        if not chosen:
            raise ValueError("No matching file selections")
        _save_selection(output, apps_plan.intent(chosen))
    if a.include_plugins and "REVIEW" in plugins.values():
        return 3
    return 3 if any(not row["selectable"] for row in rows) else 0


def _main(root, args):
    parser = _parser()
    if args[:1] == ["run"]:
        return _run_program(root, args, parser)
    if args[:1] == ["environment"]:
        return apps_environment_cli.run(root, args[1:])
    a = parser.parse_args(args)
    exact = dict(value.split("=", 1) for value in a.add if "=" in value)
    if (exact or a.allow_in_use) and not (a.action == "plan" and (a.update or a.rollback)):
        parser.error("Exact --add and --allow-in-use require plan --update or --rollback")
    if len(exact) != sum("=" in value for value in a.add):
        parser.error("Name each exact target once")
    version_view = a.action == "check" and not (a.add or a.feature)
    if a.all and not version_view:
        parser.error("--all requires a check without a selection")
    if a.action == "inventory":
        from core.apps_inventory_scan import plain_absolute

        allowed = {"action", "inventory_roots", "write_report", "json", "details"}
        if any(value for key, value in vars(a).items() if key not in allowed):
            parser.error("Use inventory [--root DIR] [--json | --details] [--write-report FILE]")
        report = apps_store.observe(root, inventory_roots=[_path(path) for path in a.inventory_roots or [root.parent]])
        lines = _inventory_text_lines(report, details=a.details)
        if a.write_report:
            path = plain_absolute(_path(a.write_report))
            with path.open("x", encoding="utf-8", newline="\n") as output:
                if a.json:
                    json.dump(report, output, ensure_ascii=True, indent=2)
                    output.write("\n")
                else:
                    for line in lines:
                        output.write(line + "\n")
        elif a.json:
            print(json.dumps(report))
        else:
            for line in lines:
                print(line)
        return 0
    if a.inventory_roots or a.write_report or a.details:
        parser.error("--root, --write-report and --details require inventory")
    if a.action == "enable-packs":
        if args != ["enable-packs", "--offline"]:
            parser.error("Use engram apps enable-packs --offline")
        apps_store.enable_packs(root)
        print("Pack launcher ready. Install managed Python and selected packs separately.")
        return 0
    if a.setting and a.action != "import-settings":
        parser.error("--setting requires import-settings")
    if a.include_plugins and not (a.action == "import" and a.save_profile):
        parser.error("--include-plugins requires import --save-profile FILE")
    if a.lock is not None and not (a.action == "check" and a.source and a.lock):
        parser.error("--lock requires check --add ID --from FILE")
    if a.exit_code is not None and a.action != "system-result":
        parser.error("--exit-code requires system-result")
    if version_view:
        if any(v for k, v in vars(a).items() if k not in {"action", "json", "offline", "all"}):
            parser.error("Use check [--offline] [--all] [--json], or select --add ID or --feature NAME")
        from core import apps_check

        report = apps_check.inspect(root, offline=a.offline, show_all=a.all)
        if a.json:
            print(json.dumps(report))
        else:
            for line in apps_check.lines(report):
                print(line.translate(INVENTORY_TEXT_CONTROLS))
        return apps_check.INCOMPLETE if report["status"] == "incomplete" else 0
    if a.action == "check":
        state, journal = env_ops.journal_state(root)
        if state == "pending":
            if isinstance(journal, env_ops.JournalUnreadable):
                print(journal, file=sys.stderr)
            else:
                print("An environment operation was interrupted. Use engram repair --resume or --rollback.",
                      file=sys.stderr)
            return 14
    if a.action in ("review-system", "system-result", "detach-system", "import-settings"):
        if a.action == "review-system" and not sys.stdin.isatty():
            parser.error("Use review-system in an interactive Windows terminal")
        allowed = {"action", "name"}
        if a.action == "import-settings":
            allowed.update(("source", "approve", "setting"))
            if not a.source:
                parser.error("Use import-settings ID --from DIR [--setting NAME] [--approve DIGEST]")
        elif a.action == "system-result":
            allowed.update(("source", "exit_code"))
        if not a.name or any(v for k, v in vars(a).items() if k not in allowed):
            parser.error("Expected one ID and only the documented options")
        if a.action == "import-settings":
            report = apps_store.import_settings(root, a.name, _path(a.source), a.approve, a.setting)
            print(json.dumps(report))
            return 0
        from core import apps_handoff

        report = apps_handoff.system_result(
            root, a.name, detach=a.action == "detach-system",
            review=a.action == "review-system",
            code=a.exit_code, source=_path(a.source) if a.source else None,
        )
        print(json.dumps(report))
        return 0 if report["status"] in ("EXTERNAL", "DETACHED") else 9
    if a.source and a.action in ("plan", "check"):
        if (
            len(a.add) != 1
            or any(
                v
                for k, v in vars(a).items()
                if k not in ("action", "source", "add", "json", "update", "lock")
                and not (a.action == "check" and k == "offline")
            )
            or a.update != (a.action == "plan")
        ):
            parser.error(
                "Use check --add ID --from FILE or plan --update --add ID --from DIR"
            )
        if a.action == "check":
            from core import apps_artifact

            item = apps_catalog.load(root)["items"][a.add[0]]
            report = apps_artifact.check_owner_file(
                item, _path(a.source), lock=_path(a.lock) if a.lock else None
            )
            print(
                json.dumps(report)
                if a.json
                else f"{a.add[0]} {report['algorithm']} {report['status']}"
            )
            return 0 if report["status"] == "MATCH" else 4
    if a.action == "check-system":
        from core import apps_handoff

        variant = apps_handoff.candidates(apps_catalog.load(root)).get(a.name)
        if (
            not variant
            or not a.source
            or any(
                v
                for k, v in vars(a).items()
                if k not in ("action", "name", "source", "json")
            )
        ):
            parser.error("Use check-system ID --from FILE [--json]")
        report = apps_handoff.check_system(a.name, variant, _path(a.source))
        print(
            json.dumps(report)
            if a.json
            else f"{a.name} {report['status']} {report.get('reason', report.get('version', ''))}"
        )
        return 0 if report["status"] == "EXTERNAL" else 3
    if a.action == "cache":
        from core import apps_import

        if (
            not a.name
            or not a.source
            or any(
                v
                for k, v in vars(a).items()
                if k not in ("action", "name", "source", "offline")
            )
        ):
            parser.error("Use cache ID --from FILE")
        print(apps_import.cache(root, a.name, _path(a.source)))
        return 0
    if a.action == "compare":
        from core import apps_import

        if not a.source or any(
            v for k, v in vars(a).items() if k not in ("action", "source", "json")
        ):
            parser.error("Use compare --from DIR|KIT.json [--json]")
        reports = apps_import.compare(root, _path(a.source))
        if a.json:
            print(json.dumps(reports))
        else:
            for row in reports:
                print(f"{row['id']} {row['status']} {row.get('selection', '')}".rstrip())
                for section in ("counts", "settings", "addons"):
                    if row.get(section):
                        print(" ", section, " ".join(
                            f"{k}={v}" for k, v in row[section].items()
                        ))
        return 0 if all(row["status"] in ("MATCH", "CURRENT") for row in reports) else 3
    if a.action == "import" or (a.action == "path" and a.source):
        return _import(root, a, parser)
    if a.dry_run:
        parser.error("--dry-run requires import")
    if a.action == "recover":
        if args not in (["recover", "resume"], ["recover", "rollback"]):
            parser.error("Use recover resume or recover rollback")
        active = env_ops.active_journal(root)
        if not active or active["kind"] not in (apps_store.KIND, env_ops.ENVIRONMENT_KIND):
            raise ValueError("No pending app operation")

        def steps(locked):
            if locked["op_id"] != active["op_id"]:
                raise ValueError("Pending operation changed")
            return apps_store.recovery_steps(root, locked)

        rollback = a.name == "rollback"
        result = (env_ops.rollback if rollback else env_ops.resume)(root, steps)
        print(result["phase"], result["detail"])
        return (
            0 if rollback and result["phase"] == "ROLLED_BACK" else result["exit_code"]
        )
    if a.action == "verify-model":
        from core.apps_artifact import verify_model

        if not (a.name and a.overlay and a.source) or any(
            v
            for k, v in vars(a).items()
            if k not in ("action", "name", "overlay", "source", "json", "offline")
        ):
            parser.error("Use verify-model ROLE --overlay STACK --from MODELS")
        report = verify_model(_path(a.overlay), _path(a.source), a.name)
        print(
            json.dumps(report)
            if a.json
            else f"Verified {report['blobs']} model blobs. Recheck CPU, memory and GPU before use."
        )
        return 0
    if a.profile or a.save_profile:
        if a.action not in (None, "plan") or a.remove or a.rollback or a.overlay:
            parser.error("Profiles require a public selection plan")
        if a.profile:
            if a.add or a.feature:
                parser.error("Use one selection source")
            _load_selection(a)
    if (a.action != "plan" and (a.remove or a.rollback)) or (
        a.update and a.action not in (None, "plan")
    ):
        parser.error("Lifecycle changes require plan")
    if a.action is None and (not sys.stdin.isatty() or a.json):
        parser.error("Select list or plan for non-interactive use")
    if bool(a.name) != (a.action in ("why", "path", "review-portakit", "stage-system")):
        parser.error(
            "why, path, review-portakit and stage-system require one argument. Other commands use --add"
        )
    if a.source and a.action not in ("stage-system", "plan"):
        parser.error("Unsupported --from input. See engram apps --help")
    if a.action == "review-portakit":
        if any(
            v
            for k, v in vars(a).items()
            if k not in ("name", "action", "json", "offline")
        ):
            parser.error("Use review-portakit FILE [--json] only")
        receipt = _path(a.name)
        if not receipt.is_file() or receipt.stat().st_size > 1024 * 1024:
            raise ValueError("Expected a small PortaKit receipt")
        rows = apps_catalog.review_portakit(
            apps_catalog.load(root), apps_catalog.read(receipt)
        )
        if a.json:
            print(json.dumps(rows))
        else:
            print(
                "Receipt pins only. Keep the original owner until files and compatibility are verified."
            )
            for row in rows:
                print(row["state"], row["id"], row["legacy"], "->", row["candidate"])
        if any(row["state"] in ("UNKNOWN_ID", "UNVERIFIED") for row in rows):
            return 4
        return 3 if any(row["state"] == "REVIEW_VARIANT" for row in rows) else 0
    if a.action == "stage-system":
        from core import apps_handoff

        if any(
            (
                a.overlay,
                a.plan,
                a.approve,
                a.portable_only,
                a.write_plan,
                a.category,
                a.feature,
                a.add,
                a.choose,
                a.remove,
                a.rollback,
                a.update,
            )
        ):
            parser.error("Use stage-system ID [--offline] [--from PATH] only")
        variant = apps_handoff.candidates(apps_catalog.load(root)).get(a.name)
        if not variant:
            raise ValueError("No verified installer pin available")
        path = apps_handoff.stage(
            root,
            a.name,
            variant,
            offline=a.offline,
            source=_path(a.source) if a.source else None,
        )
        print(
            json.dumps(
                {
                    "status": "STAGED",
                    "exit_guide": {
                        str(rc): apps_handoff.outcome(path.suffix.lower()[1:], rc)
                        for rc in (0, 1602, 3010, 1641)
                    },
                    "path": str(path),
                    "source": variant["origin"],
                    "integrity": variant["integrity"],
                    "next": "Check publisher and version before running manually. "
                    + f"Then use engram apps check-system {a.name} --from FILE",
                }
            )
        )
        return 0
    if a.action == "apply":
        if (
            not a.plan
            or not a.approve
            or any(
                (
                    a.add,
                    a.feature,
                    a.choose,
                    a.update,
                    a.remove,
                    a.rollback,
                    a.offline,
                    a.portable_only,
                    a.overlay,
                    a.write_plan,
                    a.category,
                )
            )
        ):
            parser.error("apply requires only --plan PATH and --approve DIGEST")
        plan_path = _path(a.plan)
        report = apps_store.apply(root, apps_catalog.read(plan_path), a.approve, plan_path=plan_path)
        print(json.dumps(report))
        return report.get("exit_code", 0)
    if a.plan or a.approve:
        parser.error("Approval is only valid with apply")
    retry_flags = [flag for flag, enabled in (("--json", a.json), ("--details", a.details)) if enabled]
    if exact:
        from core import apps_check, manual_update

        report = apps_check.inspect(root, offline=True)
        matches = apps_check.resolve_consumer_targets(report["rows"], exact)
        selected, provisioned = {}, False
        for key, rows in matches.items():
            if len(rows) != 1:
                raise ValueError("Choose one verified copy per exact target using its full key from apps check")
            row, = rows
            selected[row["key"]] = exact[key]
            provisioned |= row["owner"] not in {"file", "addon"}
        if len(selected) != len(exact):
            raise ValueError("Name each exact target once")
        exact = selected
        if provisioned:
            if a.overlay or a.source or a.profile or a.save_profile or a.portable_only or a.choose:
                parser.error("Exact provisioner plans use the installed owner configuration")
            request = apps_plan.intent(
                [value for value in a.add if "=" not in value], features=a.feature, offline=a.offline,
                operation="rollback" if a.rollback else "update", exact=exact, allow_in_use=a.allow_in_use)
            _publish_plan(manual_update.scoped_plan(root, request, report=report, retry_flags=retry_flags,
                                                    retry_output=a.write_plan), a)
            return 0
    c = apps_catalog.load(root, _path(a.overlay) if a.overlay else None)
    if a.action == "path":
        print(apps_store.location(root, a.name))
        return 0
    if a.action == "list":
        rows = [v for v in c["items"].values() if a.category in (None, v["category"])]
        if a.json:
            print(json.dumps(rows))
        else:
            for x in rows:
                print(
                    x["route"],
                    x["id"],
                    x["variants"][0]["pin"],
                    x["category"],
                    x["owner"],
                )
        return 0
    if a.action == "why":
        key = c["aliases"].get(a.name, a.name)
        if key not in c["items"]:
            parser.error("Unknown application")
        print(
            json.dumps(
                dict(
                    c["items"][key],
                    compare=_alternatives(c, key),
                    features=[k for k, v in c["features"].items() if key in v["needs"]],
                ),
                indent=2,
            )
        )
        return 0
    choices = {}
    for pair in a.choose:
        group, separator, val = pair.partition("=")
        if not separator and a.profile and group in c["choices"] and sys.stdin.isatty():
            print(
                group,
                " / ".join(c["choices"][group]["options"]),
                "(empty cancels)",
                file=sys.stderr,
            )
            val = input("> " if not a.json else "").strip()
            if not val:
                return 0
        if group in choices or not val:
            parser.error("Choose each group once with GROUP=ID")
        choices[group] = val
    if a.action is None:
        if a.save_profile:
            print("Save selection only. No packages will be installed.")
        a.add = select(c, input, choices=choices, initial=[*a.add, *a.feature],
                       managed=apps_store.managed_rows(root) if a.update else None)
        if not a.add:
            return 0
        a.feature = [key for key in a.feature if key in a.add]
        a.add = [key for key in a.add if key not in a.feature]
    if not a.add and not a.feature:
        parser.error("Choose --add or --feature")
    facts = apps_store.observe(root, c)
    if a.source:
        from core import apps_import

        facts["transition"] = apps_import.reviewed_transition(
            c, _path(a.source), a.add[0]
        )
    while True:
        request = apps_plan.intent(
            [value for value in a.add if "=" not in value],
            features=a.feature,
            choices=choices,
            offline=a.offline,
            portable_only=a.portable_only,
            exact=exact,
            allow_in_use=a.allow_in_use,
            operation="update"
            if a.update
            else "rollback"
            if a.rollback
            else "remove"
            if a.remove
            else "install",
        )
        body = apps_plan.resolve(c, request, facts)
        if a.action or body["status"] != "NEEDS_CHOICE":
            break
        for item in body["actions"]:
            if item["id"].startswith("choose."):
                group = item["id"][7:]
                value = input(
                    group + " " + item["reason"] + " (empty cancels): "
                ).strip()
                if not value:
                    return 0
                choices[group] = value
    if a.action == "check" and not a.portable_only:
        from core import apps_handoff

        formats = apps_handoff.OFFICE.intersection(x["id"] for x in body["actions"])
        if formats:
            facts["office"] = {k: apps_handoff.office_registered(k) for k in formats}
            body = apps_plan.resolve(c, request, facts)
    if (a.action == "check" or a.update) and any(
        x["owner"] == "pack" for x in body["actions"]
    ):
        from core.apps_store import pack_findings

        findings = pack_findings(root, a.offline)
        if findings:
            body = apps_plan.resolve(c, request, dict(facts, packs=findings))
    if a.action is None and not a.overlay and not a.write_plan and not a.save_profile:
        subset = apps_plan.file_subset(c, body, facts)
        if subset:
            _print_plan(body)
            print("Independent selection:", ", ".join(subset["intent"]["requested"]))
            if (
                input(
                    "Type FILES to review just these items or press Enter to cancel: "
                )
                != "FILES"
            ):
                return 0
            body = subset
    if body["status"] == "READY" and (a.action == "plan" or a.action is None):
        retry_flags.extend(arg for flag, value in (("--from", a.source), ("--overlay", a.overlay),
                                                   ("--save-profile", a.save_profile))
                           if value for arg in (flag, value))
        apps_store.review_consumers(root, c, body, retry_flags=retry_flags, retry_output=a.write_plan)
    if a.save_profile:
        _save_selection(_path(a.save_profile), request)
    envelope = _publish_plan(body, a)
    if (
        a.action is None
        and not a.save_profile
        and body["status"] == "READY"
        and body["actions"]
        and not a.overlay
        and (
            input("Type APPLY to install this exact selection, otherwise cancel: ")
            == "APPLY"
        )
    ):
        print(json.dumps(apps_store.apply(root, envelope, envelope["digest"])))
    if a.action == "check" and any(x["operation"] != "retain" for x in body["actions"]):
        return 3
    return {"READY": 0, "BLOCKED": 4, "OFFLINE_MISS": 6}.get(body["status"], 3)


def run(ctx):
    try:
        rc = _main(Path(ctx["sys_dir"]), ctx["args"])
    except (EOFError, KeyboardInterrupt):
        rc = 2
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        zipfile.BadZipFile,
    ) as exc:
        print("Apps:", str(exc), file=sys.stderr)
        if isinstance(exc, env_ops.JournalUnreadable):
            print(apps_environment_ops.format_command("engram", "apps", *ctx["args"]), file=sys.stderr)
        if ctx["args"][:1] == ["run"] and ":" not in (ctx["args"] + [""])[1]:
            print("Before using another installation, save new work separately and close both copies.",
                  file=sys.stderr)
        rc = getattr(exc, "exit_code", 4)
    return {"status": "failed" if rc else "success", "quiet": True, "exit_code": rc}
