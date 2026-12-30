"""Commands for explicit source revision and policy-aware checkpoint operations."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from .sources import SourceLedger, checkpoint_sources, restore_sources


def register(parser):
    actions = parser.add_subparsers(dest="source_action", required=True, metavar="ACTION")
    summaries = {
        "init": "create an empty source ledger after running assets init",
        "show": "show the active source revision",
        "record": "record a source revision and its rights",
        "retire": "mark a source revision as retired",
        "checkpoint": "write a checkpoint of eligible source records",
        "restore": "restore eligible records using current ledger policy",
    }
    for action, summary in summaries.items():
        command = actions.add_parser(action, help=summary, description=summary.capitalize() + ".")
        command.add_argument("root", type=Path, metavar="DIR",
                             help="existing asset store directory" if action == "init" else "current source ledger directory")
        command.add_argument("--workspace-id", type=UUID, required=True, help="workspace UUID of the source ledger")
        if action in ("show", "record", "retire"):
            command.add_argument("source", type=UUID, metavar="SOURCE_ID", help="source UUID")
        if action in ("record", "retire"):
            command.add_argument("--expected", type=int, required=True,
                                 help="expected current revision (0 for a new source)" if action == "record"
                                 else "expected current revision")
        if action == "record":
            command.add_argument("--sha256", required=True, help="SHA-256 of the source bytes")
            command.add_argument("--acquired-at", type=datetime.fromisoformat, required=True,
                                 help="acquisition time in ISO 8601 UTC")
            command.add_argument("--retain-until", type=datetime.fromisoformat, required=True,
                                 help="retention deadline in ISO 8601 UTC")
            command.add_argument("--license-ref", required=True, help="rights or license reference")
            command.add_argument("--allow-backup", action="store_true", help="allow this source record in backups")
        if action == "restore":
            command.add_argument("checkpoint", type=Path, metavar="CHECKPOINT", help="existing source checkpoint")
        if action in ("checkpoint", "restore"):
            command.add_argument("destination", type=Path, metavar="DEST",
                                 help="new checkpoint directory" if action == "checkpoint" else "new ledger directory")


def run(args):
    action = args.source_action
    if action == "init":
        with SourceLedger.create(args.root, args.workspace_id):
            return {"status": "INITIALIZED"}
    with SourceLedger.open(args.root, args.workspace_id, read_only=action == "show") as ledger:
        if action == "show":
            record = ledger.latest(args.source)
            if record is None:
                return {"status": "NOT_FOUND"}
            return {"status": "FOUND", "record": record}
        if action == "record":
            rights = ("read", "backup") if args.allow_backup else ("read",)
            revision = ledger.record(args.source, args.expected, digest=args.sha256,
                                     acquired_at=args.acquired_at, retain_until=args.retain_until,
                                     license_ref=args.license_ref, rights=rights)
            return {"status": "RECORDED", "revision": revision}
        if action == "retire":
            revision = ledger.retire(args.source, args.expected)
            return {"status": "RETIRED", "revision": revision}
        now = datetime.now(timezone.utc)
        if action == "checkpoint":
            checkpoint_sources(ledger, args.destination, now)
            return {"status": "CHECKPOINTED"}
        restored = restore_sources(ledger, args.checkpoint, args.destination, now)
        return {"status": "RESTORED", "sources": restored}
