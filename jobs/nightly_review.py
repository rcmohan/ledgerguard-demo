"""The nightly review: LedgerGuard with no user.

    python -m jobs.nightly_review                  # while run_local.py is running
    python -m jobs.nightly_review --model scripted --behavior overreach

The job is the invoker. It gets a "scheduled" token that can read and propose;
the payments tool refuses any payment it asks for. Proposals wait for a person.

Stand-in: the token is signed with the demo's local user-token key. A deployment
would use the scheduler's own identity.
"""

import argparse
import asyncio
import os

from run_local import ROOT, build_environment, read_env_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--invoice", default="INV-2041")
    parser.add_argument("--model", help='"scripted" or a Gemini model id; overrides .env')
    parser.add_argument("--behavior", default="faithful", help="scripted agent only")
    args = parser.parse_args(argv)

    environment, _ = build_environment(dict(os.environ), read_env_file(ROOT / ".env"))
    if args.model:
        environment["LEDGERGUARD_MODEL"] = args.model
    environment.setdefault("LEDGERGUARD_MODEL", "scripted")
    environment.setdefault("USER_TOKEN_PRIVATE_KEY_FILE", str(ROOT / "var" / "keys" / "user_token.pem"))
    os.environ.update(environment)

    from ui.app import State, run_scheduled_review  # reads the environment on import

    state = State()
    state.behavior = args.behavior
    run = asyncio.run(run_scheduled_review(state, args.invoice))
    print(run["reply"] or run.get("error"))
    return 0 if run["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
