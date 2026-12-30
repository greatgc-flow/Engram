"""Standalone commands over the local asset index and its checkpoints."""
from pathlib import Path

from .assets import AssetStore, MAX_ASSET
from .checkpoint import checkpoint, restore, verify


def register(parser):
    actions = parser.add_subparsers(dest="asset_action", required=True, metavar="ACTION")
    summaries = {
        "init": "create an empty asset store",
        "add": "copy a verified file into the asset store",
        "checkpoint": "write a verified asset checkpoint",
        "verify": "verify a checkpoint index and its asset bytes",
        "restore": "restore a checkpoint into a new asset store",
    }
    for action, summary in summaries.items():
        command = actions.add_parser(action, help=summary, description=summary.capitalize() + ".")
        root_help = {
            "init": "new asset store directory",
            "verify": "existing checkpoint directory",
            "restore": "existing checkpoint directory",
        }
        command.add_argument("root", type=Path, metavar="DIR",
                             help=root_help.get(action, "existing asset store directory"))
        if action in ("checkpoint", "restore"):
            command.add_argument("destination", type=Path, metavar="DEST",
                                 help="new checkpoint directory" if action == "checkpoint" else "new asset store directory")
        if action == "add":
            command.add_argument("source", type=Path, metavar="FILE", help="local file to copy")
            command.add_argument("--sha256", required=True, help="expected SHA-256 of the source file")


def run(args):
    action = args.asset_action
    if action == "verify":
        return {"status": "VERIFIED", "assets": verify(args.root)}
    if action == "restore":
        restore(args.root, args.destination)
        return {"status": "RESTORED"}
    if action == "init":
        with AssetStore.create(args.root):
            return {"status": "INITIALIZED"}
    with AssetStore.open(args.root) as store:
        if action == "checkpoint":
            checkpoint(store, args.destination)
            return {"status": "CHECKPOINTED"}
        if not args.source.is_file():
            raise ValueError("expected a regular source file")
        with args.source.open("rb") as stream:
            digest = store.put(stream.read(MAX_ASSET + 1), args.sha256)
        return {"status": "INDEXED", "sha256": digest}
