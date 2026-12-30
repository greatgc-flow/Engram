"""Operator commands for synthetic outbox checkpoints and recovery review."""
from pathlib import Path
from uuid import UUID

from .outbox import FixtureOutbox
from .outbox_recovery import checkpoint, read_review, restore_review


def register(parser):
    parser.description = "Checkpoint a fixture outbox and review its recovery state locally."
    actions = parser.add_subparsers(dest="outbox_action", required=True, metavar="ACTION")
    summaries = {
        "checkpoint": "write a fixture outbox checkpoint",
        "restore-review": "restore a fixture outbox checkpoint for local review",
        "inspect-review": "read delivery states and reservations from a fixture outbox review",
    }
    for action, summary in summaries.items():
        command = actions.add_parser(action, help=summary, description=summary.capitalize() + ".")
        if action == "inspect-review":
            command.add_argument("review", type=Path, metavar="REVIEW",
                                 help="existing fixture outbox review JSON file")
        else:
            command.add_argument("live", type=Path, metavar="OUTBOX_DB",
                                 help="existing fixture outbox SQLite database")
            command.add_argument("snapshot", type=Path, metavar="CHECKPOINT",
                                 help="new checkpoint JSON file" if action == "checkpoint"
                                 else "existing fixture outbox checkpoint JSON file")
            command.add_argument("--workspace-id", type=UUID, required=True, help="workspace UUID of the outbox")
        if action == "restore-review":
            command.add_argument("review", type=Path, metavar="DEST", help="new outbox review JSON file")


def run(args):
    if args.outbox_action == "inspect-review":
        return {"status": "REVIEW"} | read_review(args.review)
    with FixtureOutbox.open(args.live, args.workspace_id) as live:
        if args.outbox_action == "checkpoint":
            checkpoint(live, args.snapshot)
            return {"status": "CHECKPOINTED"}
        restore_review(live, args.snapshot, args.review)
        return {"status": "RESTORED_FOR_REVIEW"}
