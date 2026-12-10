"""Encrypted backups from the command line.

    python -m backend.backup setup            choose the backup passphrase (once)
    python -m backend.backup create           make a backup now
    python -m backend.backup list             show backups
    python -m backend.backup verify FILE      open a backup and check it
    python -m backend.backup restore FILE     put a backup back (stop the assistant first)

Passphrases are typed at a hidden prompt; they are never saved or logged.
"""

import argparse
import getpass
import sys
from pathlib import Path

from backend.services import backup


def _ask(prompt: str, confirm: bool = False) -> str:
    passphrase = getpass.getpass(prompt)
    if confirm and getpass.getpass("Type it again: ") != passphrase:
        raise backup.BackupError("The two passphrases don't match.")
    return passphrase


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.backup", description="Encrypted backups.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="choose the backup passphrase")
    create = commands.add_parser("create", help="make a backup now")
    create.add_argument("--dir", type=Path, help="where to save it (default: ASSISTANT_BACKUP_DIR)")
    commands.add_parser("list", help="show backups")
    for name in ("verify", "restore"):
        commands.add_parser(name).add_argument("file", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "setup":
            if backup.is_set_up():
                print("Backups are already set up. A new passphrase applies to new backups;"
                      " older ones still open with the old one.")
            print(f"Choose a passphrase of at least {backup.MIN_PASSPHRASE} characters. Write it down"
                  " somewhere safe: without it, backups can't be opened.")
            backup.set_up(_ask("Backup passphrase: ", confirm=True))
            print("Done. Make the first backup with: python -m backend.backup create")
        elif args.command == "create":
            path = backup.create_backup(args.dir)
            print(f"Saved {path} ({path.stat().st_size:,} bytes)")
        elif args.command == "list":
            found = backup.list_backups()
            for path in found:
                print(f"{path}  {path.stat().st_size:,} bytes")
            if not found:
                print(f"No backups in {backup.backup_dir()}")
        elif args.command == "verify":
            result = backup.verify(args.file, _ask("Backup passphrase: "))
            print("The backup opens and its database is intact.")
            for key, value in result.items():
                print(f"  {key}: {value}")
        elif args.command == "restore":
            print("Stop the assistant before restoring. The current database is kept as"
                  " *.before-restore.")
            if input("Restore now? Type yes: ").strip().lower() != "yes":
                print("Cancelled.")
                return 1
            target = backup.restore(args.file, _ask("Backup passphrase: "))
            print(f"Restored {target}. Start the assistant again.")
    except backup.BackupError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
