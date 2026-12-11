"""Small command line for the demo.

  python -m act.cli new-account "Priya" streamly    # member + account (alias, password, card in vault)
  python -m act.cli add-account 1 tunebox           # same member, another provider
  python -m act.cli activate 1                      # create (or find) the activation job for account 1
  python -m act.cli cancel 1 --policy accept_offer  # cancel; policy for the retention offer
  python -m act.cli cancel 1 --fresh-session        # don't use the saved login (for the before/after demo)
  python -m act.cli approve <job_id>                # let a job that an AI client asked for run
  python -m act.cli jobs                            # list jobs
  python -m act.cli steps <job_id>                  # the step-by-step trace of one job
"""
import argparse
import getpass

from act import accounts, db, jobs


def main() -> None:
    parser = argparse.ArgumentParser(prog="act.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("new-account"); p.add_argument("name"); p.add_argument("provider")
    p = sub.add_parser("add-account"); p.add_argument("member_id", type=int); p.add_argument("provider")
    p = sub.add_parser("activate"); p.add_argument("account_id", type=int); p.add_argument("--request-id", default="1")
    p = sub.add_parser("cancel"); p.add_argument("account_id", type=int); p.add_argument("--request-id", default="1")
    p.add_argument("--policy", choices=["cancel", "accept_offer"], default="cancel")
    p.add_argument("--fresh-session", action="store_true")
    p = sub.add_parser("approve"); p.add_argument("job_id")
    sub.add_parser("jobs")
    p = sub.add_parser("steps"); p.add_argument("job_id")
    args = parser.parse_args()
    db.init()

    with db.open_db() as conn:
        if args.cmd == "new-account":
            member_id = accounts.create_member(conn, args.name)
            account_id = accounts.create_provider_account(conn, member_id, args.provider)
            row = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (account_id,)).fetchone()
            # Print the vault NAMES, never the values.
            print(f"member {member_id}, account {account_id}, alias {row['email_alias']}, "
                  f"secrets {row['password_secret']} {row['card_secret']}")
        elif args.cmd == "add-account":
            account_id = accounts.create_provider_account(conn, args.member_id, args.provider)
            row = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (account_id,)).fetchone()
            print(f"member {args.member_id}, account {account_id}, alias {row['email_alias']}")
        elif args.cmd == "activate":
            job, created = jobs.create_job(conn, args.account_id, "activate", args.request_id)
            print(f"{'created' if created else 'ALREADY EXISTS, not created again'}: job {job['id']} "
                  f"status={job['status']} key={job['idempotency_key']}")
        elif args.cmd == "cancel":
            options = {"retention": args.policy, "fresh_session": args.fresh_session}
            job, created = jobs.create_job(conn, args.account_id, "cancel", args.request_id, options)
            print(f"{'created' if created else 'ALREADY EXISTS, not created again'}: job {job['id']} "
                  f"status={job['status']} key={job['idempotency_key']} options={job['options']}")
        elif args.cmd == "approve":
            try:
                jobs.approve(conn, args.job_id, getpass.getuser())
            except ValueError as exc:
                raise SystemExit(f"not approved: {exc}")  # message on stderr, exit code 1
            print(f"approved: job {args.job_id} is queued, the runner will pick it up")
        elif args.cmd == "jobs":
            for j in conn.execute("SELECT * FROM jobs ORDER BY created_at"):
                print(f"{j['id']}  acct={j['account_id']} {j['action']:8} {j['status']:16} "
                      f"attempts={j['attempts']}/{j['max_attempts']} result={j['result']} err={j['last_error']}")
        elif args.cmd == "steps":
            for s in conn.execute("SELECT * FROM job_steps WHERE job_id = ? ORDER BY id", (args.job_id,)):
                print(f"{s['started_at']}  {s['step']:15} {s['status']:13} {s['detail'] or ''}  {s['screenshot'] or ''}")


if __name__ == "__main__":
    main()
