"""Read one project's remaining PC from the current PARCC account report."""

import argparse
from decimal import Decimal
import json
from pathlib import Path


def balance(report, account):
    matching = [r for r in report["summary"] if r["account"] == account]
    if len(matching) != 1 or matching[0]["currency"] != "PC":
        raise ValueError("Current report has no unique PC balance for the registered project")
    amount = Decimal(str(matching[0]["remaining_money"]))
    if not amount.is_finite():
        raise ValueError("Account balance is not finite")
    return amount


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("report", type=Path)
    cli.add_argument("account")
    cli.add_argument("max_cost", type=Decimal)
    args = cli.parse_args()
    available = balance(json.loads(args.report.read_bytes(), parse_float=Decimal), args.account)
    print(f"{args.account}: {available} PC remaining, job limit {args.max_cost} PC ({args.report})", flush=True)
    if available < args.max_cost:
        raise SystemExit("Project balance is below the registered job's maximum charge")
