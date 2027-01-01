"""Plan app selections and delegate package-environment resolution."""

import hashlib
import json
import re

from core.apps_catalog import installer_pin, valid_id


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()


def retry_command(operation, flags, *, output=None):
    import secrets
    from core.apps_environment_ops import format_command

    return "Run " + format_command("engram", "apps", "plan", "--" + operation, *flags,
                                   "--write-plan", output or f"review-{secrets.token_hex(4)}.json")


def intent(
    keys=(),
    *,
    features=(),
    choices=None,
    portable_only=False,
    offline=False,
    operation="install",
    exact=None,
    allow_in_use=(),
):
    request = {
        "operation": operation,
        "scope": "selection",
        "target_refs": [],
        "requested": sorted(
            {"choose." + k[1:] if k.startswith("@") else k for k in keys}
        ),
        "features": sorted(set(features)),
        "offline": offline,
        "portable_only": portable_only,
        "choices": [
            {"group": k, "selected": v} for k, v in sorted((choices or {}).items())
        ],
    }
    if exact or allow_in_use:
        if operation not in {"update", "rollback"}:
            raise ValueError("Exact selections and in-use overrides require update or rollback")
        request.update(exact=dict(exact or {}), allow_in_use=sorted(set(allow_in_use)))
    return request


def _graph(c, request, installed):
    selected = {r["group"]: r["selected"] for r in request["choices"]}
    for k, v in selected.items():
        if k not in c["choices"] or v not in c["choices"][k]["options"]:
            raise ValueError("invalid selection for " + k)
    if (
        ("stt" in request["features"] or "stt" in request["requested"])
        and selected.get("speech") == "faster-whisper"
        and "choose.speech" not in request["requested"]
    ):
        raise ValueError(
            "Native stt requires whisper-cpp. Select stt-manual for faster-whisper."
        )
    edges, reasons, pending, trail = {}, {}, set(), []

    def visit(key):
        if key in trail:
            raise ValueError("cycle: " + " -> ".join(trail + [key]))
        if key in edges:
            return [key]
        trail.append(key)
        if key.startswith("@"):
            group = key[1:]
            options = c["choices"][group]["options"]
            chosen = selected.get(group)
            if not chosen and c["choices"][group].get("kind") == "runtime":
                chosen = next((v for v in options if v in installed), options[0])
            if chosen:
                result = visit(chosen)
            else:
                pending.add(group)
                result = []
        elif key in c["features"] or key in c["profiles"]:
            members = (
                c["profiles"][key]
                if key in c["profiles"]
                else c["features"][key]["needs"]
            )
            result = [target for item in members for target in visit(item)]
        elif key in c["items"] or key in c["supplement"]:
            deps = c["items"].get(key, {}).get("requires", [])
            if key == "7zip" and installed.get(key) == digest(
                c["items"][key]["variants"][0]
            ):
                deps = []
            edges[key] = sorted({target for item in deps for target in visit(item)})
            reasons[key] = " -> ".join(trail)
            result = [key]
        else:
            raise ValueError("unknown selection " + key)
        trail.pop()
        return result

    for key in request["features"]:
        if key not in c["features"]:
            raise ValueError("unknown feature " + key)
        visit(key)
    for key in request["requested"]:
        valid_id(key)
        visit(
            "@" + key[7:] if key.startswith("choose.") else c["aliases"].get(key, key)
        )
    return edges, reasons, sorted(pending)


PLUGINS = {"compareplus": "ComparePlus.dll", "jsontools": "JsonTools.dll"}


def limit(v):
    return v.get("max_bytes", 128 * 1024 * 1024)


def resolve(c, request, facts):
    if request.get("kind") == "apps-environment":
        from core import apps_environment_ops

        return apps_environment_ops.preview_environment(facts["sys_dir"], request)
    installed = facts.get("installed", {})
    mode = request["operation"]
    requested = list(request["requested"])
    for scoped, version in request.get("exact", {}).items():
        name, _, scope = scoped.rpartition("@")
        owner, qualified, key = name.rpartition(":")
        item = c["items"].get(key)
        if (scope != "shared" or not item or item["owner"] not in {"file", "addon"}
                or qualified and owner != item["owner"]):
            raise ValueError(f"No supported exact target {scoped}")
        available = facts.get("previous_pins", {}).get(key) if mode == "rollback" else item["variants"][0]["pin"]
        if version != available:
            raise ValueError(f"No verified {mode} to {version} for {scoped}")
        requested.append(key)
    if mode not in ("remove", "rollback", "update", "install"):
        raise ValueError("Unsupported plan operation")
    if mode in ("remove", "rollback"):
        if request["features"] or request["choices"] or len(requested) != 1:
            raise ValueError("Choose one installed ID")
        key = requested[0]
        consumers = facts.get("runtimes", {}).get(key, {}).get("consumers", [])
        if mode == "remove" and consumers:
            raise ValueError(
                f"Cannot remove {key}. Registered dependents: " + ", ".join(consumers)
            )
        if key not in installed or c["items"][key]["owner"] != "file":
            raise ValueError("Not an active file-owned program")
        if mode == "rollback" and key not in facts.get("prior", {}):
            raise ValueError("No previous generation")
        graph, reasons, pending = {key: []}, {key: mode}, []
    else:
        graph, reasons, pending = _graph(
            c, dict(request, requested=requested), {**installed, **facts.get("runtimes", {})}
        )
    actions = []
    misses = False
    for key, needs in graph.items():
        item = c["items"].get(key) or c["supplement"][key]
        v = item.get("variants", [{}])[0]
        ref, route = digest(v), item["route"]
        owner = item.get(
            "owner", "python" if key in ("py312", "py313", "py314") else "external"
        )
        op, detail = "guide", ""
        cached = ref in facts.get("cached", [])
        if mode != "remove" and request["portable_only"] and route in ("S", "C", "H"):
            op, detail = "block", "host binding excluded"
            if owner == "handoff" and installer_pin(v):
                detail += f". To reuse an installed copy, clear --portable-only and run engram apps check-system {key} --from FILE"
        elif mode in ("remove", "rollback"):
            op = mode
            ref = installed[key] if mode == "remove" else facts["prior"][key]
            detail = "keep all generations and user files"
        elif owner == "python" and key in facts.get("runtimes", {}):
            runtime = facts["runtimes"][key]
            op, ref = "retain", runtime["ref"]
            detail = (
                "managed CPython "
                + runtime["version"]
                + " registered, verify package compatibility"
            )
        elif owner == "addon" and (
            key not in PLUGINS
            or needs != ["notepad++"]
            or v.get("requiredFile") != PLUGINS[key]
            or v.get("format") != "plugin-zip"
            or c["items"]["notepad++"]["variants"][0]["pin"] not in ("8.7.5", "8.9.9.1")
        ):
            op, detail = "block", "review plugin and editor compatibility"
        elif installed.get(key) == ref:
            op = "retain"
        elif (
            owner == "addon"
            or (owner == "file" and v["format"] in ("zip", "exe", "file", "sfx7z"))
        ) and (
            route in ("P", "D")
            or (
                route == "C"
                and key in ("winmerge", "everything")
                and key in request["requested"]
            )
        ):
            if not re.fullmatch("sha256:[0-9a-f]{64}", v["integrity"]) or not v.get(
                "bins"
            ):
                op, detail = "block", "requires approved payload"
            elif request["offline"] and not cached:
                op, detail, misses = "block", "offline cache miss", True
            elif key in installed and request["operation"] != "update":
                op, detail = "block", "request update explicitly"
            else:
                op = "update" if key in installed else "install"
        elif owner == "pack" and key in facts.get("packs", {}):
            finding = facts["packs"][key]
            state = finding["state"]
            detail = state + " " + finding["installed"]
            if finding.get("candidate"):
                detail += " -> " + finding["candidate"]
            if state == "CURRENT":
                op = "retain"
            elif state in ("PATCH_CANDIDATE", "PROGRAM_CHANGED"):
                detail += " / engram update --check" + (
                    " --offline" if request["offline"] else ""
                )
            elif state == "ARTIFACT_UNVERIFIED":
                op = "block"
                detail += f" / engram pack patch {key} --from PATH --dry-run"
            elif state == "MIGRATION_REQUIRED":
                op = "block"
                detail += (
                    f" / back up data. Run engram pack install {key} --verify-only --from PATH"
                    f" before removal. On success close the app, run engram pack remove {key}"
                    f" and engram pack install {key} --offline --from PATH. Check retained data."
                )
            elif state in ("ABSENT", "DATA_RETAINED"):
                detail += (
                    " / engram pack install "
                    + key
                    + " --dry-run"
                    + (" --offline" if request["offline"] else "")
                )
            else:
                op = "block"
                detail += " / review with pack owner before changes"
        elif owner in ("core", "peer", "pack", "python"):
            if owner == "pack":
                detail = "engram pack install " + key + " --dry-run"
            elif owner == "python":
                detail = "engram python install 3." + key[3:]
            else:
                detail = (
                    "engram update --check (review " + key + " with its existing owner)"
                )
            if request["offline"]:
                detail = {
                    "pack": f"engram pack install {key} --offline --dry-run (use --from PATH for a local ZIP)",
                    "python": "supply the matching managed Python archive",
                }.get(owner, "offline owner check required")
            if owner == "peer":
                detail += f" / Manual update only. Keep the previous copy. Check with engram apps check --add {key} --from FILE"
                if v["format"] == "npm_peer":
                    detail += " --lock package-lock.json (reviewed npm lock)"
                detail += ". Verify the new version before switching."
            if key in facts.get("transition", {}):
                detail = (
                    f"PortaKit {facts['transition'][key]} -> {v['pin']}. Keep original files. Review PATH before switching. "
                    + detail
                )
            if key in c.get("overrides", {}) and owner in ("core", "peer"):
                detail += (
                    " / review local override against shipped pin "
                    + c["overrides"][key]["shipped_pin"]
                )
        elif key in facts.get("office", {}):
            if facts["office"][key] is True:
                detail = "COM registered. Still require " + item["guard"]
            else:
                op, detail = "block", "COM registration unconfirmed. Use plain text."
        elif owner == "guide":
            if "nodejs" in needs:
                detail = "Manual npm project. Require a reviewed package-lock.json before npm ci. No global changes."
                minimum = item.get("node_min")
                if minimum:
                    node = c["items"]["nodejs"]["variants"][0]["pin"]
                    if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", node) or tuple(
                        map(int, node.split("."))
                    ) < tuple(map(int, minimum.split("."))):
                        op = "block"
                    detail += (
                        " Check installed Node >= "
                        + minimum
                        + " against the reviewed lock. Catalog pin "
                        + node
                        + "."
                    )
            elif any(dep in ("py312", "py313", "py314") for dep in needs):
                detail = "Manual pip in a separate full Python venv. Keep the previous environment. Verify the distribution build and lock even at the same version. Check wheel hashes and run pip check."
            else:
                detail = "Review the local guide and lock before installing."
        elif owner == "handoff" and not installer_pin(v):
            detail = "Manual review only. Missing installer identity or digest."
        elif owner == "handoff" and ref in facts.get("staged_installers", []):
            detail = (
                f"Staged file present. Verify with engram apps review-system {key}. "
                f"After manual installation use engram apps check-system {key} --from FILE"
            )
        elif (
            owner == "handoff"
            and request["offline"]
            and ref not in facts.get("installers", [])
        ):
            op, detail, misses = (
                "block",
                f"offline cache miss. Use engram apps stage-system {key} --offline --from FILE",
                True,
            )
        elif owner == "handoff":
            detail = (
                "engram apps stage-system "
                + key
                + (" --offline" if request["offline"] else "")
                + f" (manual install), then engram apps check-system {key} --from FILE"
            )
        else:
            detail = item.get("guard") or "manual review required"
        if key == "notepad++" and op in ("rollback", "update"):
            detail = "Close the editor first. Carry settings and keep extra plugins in the old directory."
            active = set(facts.get("active_plugins", ()))
            if op == "rollback":
                target = set(facts.get("previous_plugins", ()))
                if target:
                    detail += " Restored plugins: " + ", ".join(sorted(target))
            else:
                target = set(graph).intersection(PLUGINS)
            if active - target:
                detail += " Inactive after switch: " + ", ".join(sorted(active - target))
        if route == "C" and op in ("install", "update", "rollback"):
            detail = "close the app first. Files only. Check host writes and INI mode before launch. No service or Office setup."
        if owner == "addon" and op in ("install", "update"):
            detail = "close Notepad++ first. Switch the editor and selected plugin together. Roll back via notepad++."
        variant = v.get("pin", "external") + "-" + v.get("format", "review")
        if op == "rollback":
            variant = facts.get("previous_pins", {}).get(key, "previous") + "-stored"
        work = op in ("install", "update", "stage")
        actions.append(
            {
                "id": key,
                "needs": needs,
                "route": route,
                "owner": owner,
                "operation": op,
                "reason": reasons[key] + (" / " + detail if detail else ""),
                "variant": variant,
                "release_ref": ref,
                "rollback": "previous" if op == "update" else "none",
                "download_bytes": limit(v) if work and not cached else 0,
                "space_floor": limit(v) * 9 if work else 0,
            }
        )
    for group in pending:
        actions.append(
            {
                "id": "choose." + group,
                "needs": [],
                "route": "M",
                "owner": "guide",
                "operation": "guide",
                "reason": "Choose one of " + ", ".join(c["choices"][group]["options"]),
                "variant": "unresolved",
                "release_ref": digest(c["choices"][group]),
                "rollback": "none",
                "download_bytes": 0,
                "space_floor": 0,
            }
        )
    ops = {a["operation"] for a in actions}
    status = (
        "NEEDS_CHOICE"
        if pending
        else "OFFLINE_MISS"
        if misses
        else "BLOCKED"
        if "block" in ops
        else "MANUAL_REQUIRED"
        if "guide" in ops
        else "READY"
    )
    return {
        "schema": 1,
        "platform": c["platform"],
        "intent": request,
        "root_id": facts.get("root", "preview"),
        "host_binding": digest(facts.get("host", "preview")),
        "catalog_sha256": digest(c),
        "facts_sha256": digest(facts),
        "policy_sha256": digest("apps-pilot-1"),
        "feature_guidance": {
            key: c["features"][key]["guard"]
            for key in sorted(set(request["features"] + request["requested"]))
            if key in c["features"] and c["features"][key].get("guard")
        },
        "actions": actions,
        "status": status,
    }


def file_subset(c, body, facts):
    """Offer only explicitly selected, independently installable file roots."""
    request = body["intent"]
    if request["operation"] not in ("install", "update") or body["status"] == "READY":
        return None
    selected = []
    for key in request["requested"]:
        if c["items"].get(key, {}).get("owner") != "file":
            continue
        single = intent(
            [key],
            operation=request["operation"],
            offline=request["offline"],
            portable_only=True,
        )
        if resolve(c, single, facts)["status"] == "READY":
            selected.append(key)
    if selected:
        return resolve(
            c,
            intent(
                selected,
                operation=request["operation"],
                offline=request["offline"],
                portable_only=True,
            ),
            facts,
        )
    return None
