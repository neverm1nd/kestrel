"""Import Zerodha contract notes into the whole-account P&L ledger.

PDFs dropped in data/contract_notes/inbox/ are filed as data/contract_notes/<date>_<fo|mcx>_<account>.pdf,
then every filed note is parsed and each day's realised P&L after charges is stored (source contract_note).
  import_contract_notes.py [--account CLIENT_ID] [--dry-run]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import contract_notes as cn  # noqa: E402


def file_inbox(account: str | None) -> list[str]:
    pw = cn.pan()
    msgs = []
    for f in sorted((cn.NOTES / "inbox").glob("*.pdf")):
        n = cn.parse(cn.note_text(f, pw))
        if account and n.account != account:
            msgs.append(f"skipped {f.name}: account {n.account}, not {account}")
            continue
        dest = cn.NOTES / f"{n.day.isoformat()}_{n.segment}_{n.account}.pdf"
        f.replace(dest)
    return msgs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--account")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    for m in file_inbox(a.account):
        print(m)
    notes = cn.load_all(account=a.account)
    days, _, warn = cn.realise(notes)
    obl = {}
    for n in notes:
        obl[n.day] = obl.get(n.day, 0.0) + n.obligation
    print(f"{len(notes)} notes, {len(days)} trading days")
    print(f"{'day':<11}{'F&O':>11}{'MCX':>11}{'charges':>10}{'net':>12}   cash obligation")
    for d, v in sorted(days.items()):
        ch = v["charges_fo"] + v["charges_mcx"]
        net = v["fo"] + v["mcx"] - ch
        flag = "" if abs(obl[d] - (v["fo"] + v["mcx"])) < 1 else f"  (differs: positions carried)"
        print(f"{d}  {v['fo']:>+10,.0f} {v['mcx']:>+10,.0f} {ch:>9,.0f} {net:>+11,.0f}   {obl[d]:>+11,.0f}{flag}")
    for w in warn:
        print("note:", w)
    if not a.dry_run:
        print("stored days:", cn.to_ledger(days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
