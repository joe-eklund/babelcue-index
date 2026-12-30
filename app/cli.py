"""Commands to run on the server: python -m app.cli --help"""

import argparse
from pathlib import Path

from app import auth, db, numbers, sheet, store
from app.config import get_settings


def setup_link(_args) -> None:
    with db.session() as s:
        token = auth.make_setup_token(s)
        store.log(s, "Made a link on the server for adding a passkey")
        s.commit()
    print(f"Open this within {auth.SETUP_MINUTES} minutes to add a passkey. It works once.\n")
    # After the #, so the link never reaches a log.
    print(f"  {get_settings().origin}/admin/setup#{token}")


def import_sheet(args) -> None:
    with db.session() as s:
        try:
            result = sheet.fetch(s, args.file.read_bytes() if args.file else None)
        except sheet.Trouble as trouble:
            raise SystemExit(f"{trouble} Nothing was changed.") from trouble
    for row, why in result.skipped if args.show_skipped else []:
        print(f"Left out: {row} ({why})")
    with db.session() as s:
        if not args.file:
            sheet.works(s)
        if not sheet.is_first(s):
            count = sheet.check(s, result)
            s.commit()
            if not count:
                print("Nothing has changed in the sheet.")
                return
            print(f"{count} titles differ. Nothing was changed. Please decide about them here:")
            print(f"  {get_settings().origin}/admin/sheet")
            return
        counts = sheet.save(s, result)
        s.commit()
    print(f"Imported {counts.total()} reports: {counts['needed']} needed, "
          f"{counts['not_needed']} not needed. Left out {len(result.skipped)} rows.")


def find_numbers(_args) -> None:
    print(f"Looked up {numbers.run_once()} titles. The admin page lists those that are not clear.")


def backup_done(_args) -> None:
    with db.session() as s:
        store.log(s, store.BACKUP)
        s.commit()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("setup-link", help="make a link for adding a passkey")
    command.set_defaults(run=setup_link)
    command = commands.add_parser("import-sheet",
                                  help="import the community sheet, or look for changes in it")
    command.add_argument("--file", type=Path, help="an .xlsx file instead of a download")
    command.add_argument("--show-skipped", action="store_true", help="list the rows left out")
    command.set_defaults(run=import_sheet)
    command = commands.add_parser("find-numbers", help="look up IMDb and TMDB numbers now")
    command.set_defaults(run=find_numbers)
    command = commands.add_parser("backup-done", help="note that a backup was saved (used by backup.sh)")
    command.set_defaults(run=backup_done)
    args = parser.parse_args()
    db.wait_for_db()
    db.migrate()
    args.run(args)


if __name__ == "__main__":
    main()
