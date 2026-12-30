"""Commands for coordinated workspace checkpoint and review."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from .outbox import FixtureOutbox
from .sources import SourceLedger
from .workspace_recovery import checkpoint_workspace, inspect_workspace, restore_workspace


def register(parser):
    actions = parser.add_subparsers(dest="workspace_action", required=True, metavar="ACTION")
    summaries = {
        "checkpoint": "write a combined source and delivery checkpoint",
        "restore-review": "restore a checkpoint into a new review directory",
    }
    for action, summary in summaries.items():
        command = actions.add_parser(action, help=summary, description=summary.capitalize() + ".")
        command.add_argument("live_sources", type=Path, metavar="SOURCES", help="current source ledger directory")
        command.add_argument("live_outbox", type=Path, metavar="OUTBOX_DB", help="current outbox SQLite file")
        command.add_argument("checkpoint", type=Path, metavar="CHECKPOINT",
                             help="new checkpoint directory" if action == "checkpoint" else "existing workspace checkpoint")
        if action == "restore-review":
            command.add_argument("destination", type=Path, metavar="DEST", help="new workspace review directory")
        command.add_argument("--workspace-id", type=UUID, required=True, help="shared workspace UUID")
    inspect = actions.add_parser("inspect", help="verify a workspace checkpoint or review bundle")
    inspect.add_argument("bundle", type=Path, metavar="DIR", help="existing workspace checkpoint or review directory")


def run(args):
    if args.workspace_action == "inspect":
        return {"status": "INSPECTED"} | inspect_workspace(args.bundle)
    with (SourceLedger.open(args.live_sources, args.workspace_id) as sources,
          FixtureOutbox.open(args.live_outbox, args.workspace_id) as outbox):
        now = datetime.now(timezone.utc)
        if args.workspace_action == "checkpoint":
            checkpoint_workspace(sources, outbox, args.checkpoint, now)
            return {"status": "CHECKPOINTED"}
        restore_workspace(sources, outbox, args.checkpoint, args.destination, now)
        return {"status": "RESTORED_FOR_REVIEW"}
