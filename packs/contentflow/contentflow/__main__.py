"""Run ContentFlow's standalone offline commands."""
import argparse
import json
import sqlite3
import sys
from importlib import metadata
from pathlib import Path
from uuid import uuid4

from .brief import fixture_brief
from .domain import MAX_BYTES, decode, digest
from .workflow import plan


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="contentflow", description="Plan and review local content production.")
    try:
        version = metadata.version("contentflow")
    except metadata.PackageNotFoundError:
        version = "unknown"
    parser.add_argument("--version", action="version", version=f"%(prog)s {version}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    brief = commands.add_parser("brief", help="preview the bundled evidence brief")
    preview = brief.add_subparsers(required=True, metavar="ACTION").add_parser(
        "preview", help="calculate an unreviewed brief from the bundled sample")
    preview.add_argument("--json", action="store_true", help="print the full brief as JSON")
    from . import assets_cli, media, outbox_cli, sources_cli, tools_cli, workspace_cli
    assets_cli.register(commands.add_parser("assets", help="manage the local asset store and its checkpoints"))
    sources_cli.register(commands.add_parser("sources", help="record source rights, revisions and retention"))
    outbox_cli.register(commands.add_parser("outbox", help="checkpoint and review local delivery state"))
    workspace_cli.register(commands.add_parser("workspace", help="checkpoint or review combined workspace recovery"))
    media.register(commands.add_parser("media", help="run local OCR and speech tools"))
    tools_cli.register(commands.add_parser("tools", help="manage optional content tools"))

    workflow = commands.add_parser("workflow", help="validate a workflow and show its step order")
    workflow_plan = workflow.add_subparsers(required=True, metavar="ACTION").add_parser(
        "plan", help="show the ordered steps without executing the workflow",
        description="Validate workflow JSON and print its preview-only step order.")
    workflow_plan.add_argument("workflow", type=Path, metavar="FILE", help="local workflow JSON")
    workflow_plan.add_argument("--json", action="store_true", help="print the plan as JSON")
    run = commands.add_parser("run", help="compatibility form of workflow plan")
    run.add_argument("--workflow", type=Path, required=True, metavar="FILE", help="local workflow JSON")
    run.add_argument("--dry-run", action="store_true", required=True, help="confirm preview-only operation")
    run.add_argument("--json", action="store_true", help="print the plan as JSON")
    args = parser.parse_args(argv)
    if args.command == "tools":
        return tools_cli.run(args)
    envelope = {"request_id": str(uuid4()), "warnings": []}
    local_commands = {"assets": assets_cli.run, "sources": sources_cli.run,
                      "outbox": outbox_cli.run, "workspace": workspace_cli.run, "media": media.run}
    if args.command in local_commands:
        try:
            print(json.dumps(envelope | local_commands[args.command](args)))
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(json.dumps(envelope | {"status": "INVALID_INPUT", "reason": str(exc)}), file=sys.stderr)
            return 2
        return 0
    if args.command == "brief":
        result = envelope | fixture_brief()
        if args.json:
            print(json.dumps(result))
        else:
            print(result["disclosure"])
            print(f"Relative decrease: {result['relative_decrease_percent']}%")
        return 0
    try:
        with args.workflow.open("rb") as stream:
            workflow = decode(stream.read(MAX_BYTES + 1))
        steps = plan(workflow)
    except (OSError, ValueError) as exc:
        error = envelope | {"status": "INVALID_INPUT", "reason": str(exc)}
        print(json.dumps(error) if args.json else str(exc), file=sys.stderr)
        return 2
    result = envelope | {"status": "PLANNED", "workflow_id": workflow["workflow_id"],
                         "revision": workflow["revision"], "workflow_digest": digest(workflow),
                         "steps": steps, "test_only": True}
    print(json.dumps(result) if args.json else " -> ".join(steps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
