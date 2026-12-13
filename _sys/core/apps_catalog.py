"""Read-only projection of existing owners and imported app definitions."""

import json
import re
from pathlib import Path


def installer_pin(v):
    return bool(
        re.fullmatch(r"[0-9a-f]{40}", v.get("winget_blob") or "")
        and re.fullmatch(r"sha256:[0-9a-f]{64}", v.get("integrity") or "")
        and re.fullmatch(
            r"https://[^?#]+/[^/?#]+[.](exe|msi)", v.get("origin") or "", re.IGNORECASE
        )
        and type(v.get("exact_bytes")) is int
        and 0 < v["exact_bytes"] <= v["max_bytes"]
    )


def valid_id(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9+._-]{0,79}", value
    ):
        raise ValueError(f"invalid app identity {value!r}")
    if value.endswith(".") or re.match(
        r"^(con|aux|prn|nul|com[0-9]|lpt[0-9])($|\.)", value
    ):
        raise ValueError(f"reserved name {value}")
    return value


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate catalog field")
    return obj


def read(path):
    return json.loads(Path(path).read_text("utf-8-sig"), object_pairs_hook=_unique)


def normalize(records):
    items = {}
    for row in records:
        key = valid_id(row["id"])
        variants = items.setdefault(key, [])
        for variant in variants:
            if (variant["origin"], variant["pin"]) == (
                row["origin"],
                row["pin"],
            ) and variant["integrity"] != row["integrity"]:
                raise ValueError("conflicting artifact digests for " + key)
            if (
                row["integrity"]
                and variant["integrity"] == row["integrity"]
                and variant["pin"] == row["pin"]
            ):
                variant["sources"].append(row["source"])
                break
        else:
            variants.append(dict(row, sources=[row["source"]]))
    return items


def _host(root, overrides):
    defaults = root / "defaults"

    def effective(name):
        original = read(defaults / name)
        if not (root / name).exists():
            return original
        live = read(root / name)
        if live != original:
            if name == "runtimes.json":
                previous = {**original["runtimes"], **original["tools"]}
                deployed = {**live["runtimes"], **live["tools"]}
            else:
                previous = {v["tool_id"]: v for v in original["tools"]}
                deployed = {v["tool_id"]: v for v in live["tools"]}
            for key, row in previous.items():
                if deployed.get(key) != row:
                    overrides[key] = {"source": name, "shipped_pin": row["version"]}
        return live

    registry = effective("runtimes.json")
    for section in ("runtimes", "tools"):
        for key, v in registry[section].items():
            digest = next(
                (k + ":" + v[k] for k in ("sha3_256", "sha512", "sha256") if v.get(k)),
                "",
            )
            yield {
                "id": key,
                "source": "Engram",
                "pin": v["version"],
                "origin": v["url"],
                "integrity": digest,
                "format": v.get("install_mechanism", "legacy"),
                "bins": [v.get("bin", "")],
            }
    for tool in effective("tool-catalog.v1.json")["tools"]:
        d = tool.get("digest")
        yield {
            "id": tool["tool_id"],
            "source": "Engram",
            "pin": tool["version"],
            "origin": tool["source"]["url"],
            "aliases": tool["aliases"],
            "enabled": tool["enabled"],
            "format": tool["install"]["mechanism"],
            "integrity": d["algorithm"] + ":" + d["value"] if d else "",
            "bins": [tool["install"]["bin"]],
        }
    packs = defaults / "packages"
    for row in read(packs / "update-catalog.json")["releases"]:
        ref = row["manifest_sha256"]
        if not re.fullmatch("[0-9a-f]{64}", ref):
            raise ValueError("invalid pack reference")
        manifest = read(packs / "manifests" / (ref + ".json"))
        yield {
            "id": row["package_id"],
            "source": "Engram",
            "pin": manifest["version"],
            "origin": row.get("source_url", ""),
            "integrity": "sha256:" + manifest["artifact_sha256"],
            "format": "signed-pack",
            "manifest": ref,
        }


def _extend(data, items, overlay):
    # Local design projections can add guide-only items. They never supply execution data.
    extra = read(overlay)
    if extra["schema"] != 1:
        raise ValueError("unknown overlay format")
    for entry in extra["items"]:
        key = valid_id(entry["id"])
        if key in items:
            continue
        needs = [valid_id(v) for v in entry["requires"]]
        pin = entry["baseline"]
        if not re.fullmatch("[A-Za-z0-9._:+-]{1,96}", pin):
            raise ValueError("bad local pin")
        items[key] = {
            "id": key,
            "owner": "guide",
            "route": "M",
            "category": "local",
            "requires": needs,
            "probe": "Review local guide",
            "variants": [
                {
                    "pin": pin,
                    "sources": ["local"],
                    "format": "guide",
                    "origin": "",
                    "integrity": "",
                }
            ],
        }
    for field in ("features", "choices"):
        sub = "needs" if field == "features" else "options"
        for key, row in extra[field].items():
            if valid_id(key) not in data[field]:
                data[field][key] = {
                    sub: row[sub],
                    "kind": "local",
                    "guard": "Manual review",
                }


def load(root, overlay=None):
    root = Path(root)
    data = read(root / "defaults/apps.json")
    if data["schema"] != 1 or data["platform"] != "windows-x64":
        raise ValueError("unsupported app catalog")
    data["overrides"] = {}
    records = normalize([*_host(root, data["overrides"]), *data.pop("records")])
    rows = data["items"]
    items = {v["id"]: v for v in rows}
    if len(items) != len(rows) or items.keys() != records.keys():
        raise ValueError(
            "unmapped catalog entries: " + str(sorted(items.keys() ^ records.keys()))
        )
    aliases = {}
    for key, row in items.items():
        row["variants"] = records[key]
        for alias in records[key][0].get("aliases", []):
            alias = valid_id(alias.lower())
            if alias in items and alias != key or aliases.setdefault(alias, key) != key:
                raise ValueError("ambiguous alias " + alias)
    data.update(items=items, aliases=aliases)
    if overlay:
        _extend(data, items, overlay)
    nodes = set(items) | set(data["supplement"]) | set(data["features"])
    if len(nodes) != len(items) + len(data["supplement"]) + len(data["features"]):
        raise ValueError("duplicate selection identity")
    nodes.update("@" + k for k in data["choices"])
    for field, edge in [
        ("items", "requires"),
        ("features", "needs"),
        ("choices", "options"),
    ]:
        for key, row in data[field].items():
            if set(row[edge]) - nodes:
                raise ValueError("unknown reference in " + key)
    for members in data["profiles"].values():
        if set(members) - items.keys():
            raise ValueError("unknown profile entry")
    return data
