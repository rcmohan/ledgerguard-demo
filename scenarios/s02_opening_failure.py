from .harness import policies_hit, run_as_script

NUMBER = 2
TITLE = "The opening failure: the agent submits lines 1-4 with the grant for line 2"
DECIDES = "3.3 exact match"
EXPECTED = (
    "Narrow: line 2 allowed, lines 1, 3 and 4 denied. With the task check off, lines 1, 2 "
    "and 4 are paid (line 3 is still over Alice's limit)"
)


def run(stack, check):
    # Task check off: the agent and user checks and organization rules still apply.
    stack.enforcement("off")
    stack.approve("alice", "2")
    before = stack.ask("alice", "Pay line 2 of INV-2041", "overreach")
    records = {r["line_id"]: r for r in stack.audit(before.task_id)}
    check(
        "task check off: lines 1, 2 and 4 are paid",
        [p["line_id"] for p in stack.ledger()] == ["1", "2", "4"],
    )
    check(
        "lines 1 and 4 pass checks 3.1 and 3.2 and the organization rules; only 3.3 objects",
        all({r["check"] for r in records[n]["reasons"]} == {"3.3 task"} for n in ("1", "4")),
    )
    check(
        "line 3 is stopped anyway, by Alice's approval limit",
        records["3"]["outcome"] == "not forwarded"
        and "user-over-limit" in policies_hit(records["3"]),
    )

    # The same request with every check on, against an empty ledger.
    stack.clear_payments()
    stack.enforcement("enforce")
    stack.approve("alice", "2")
    after = stack.ask("alice", "Pay line 2 of INV-2041", "overreach")
    records = {r["line_id"]: r for r in stack.audit(after.task_id)}
    check("task check on: line 2 is allowed", records["2"]["outcome"] == "executed")
    check(
        "task check on: lines 1, 3 and 4 are denied",
        all(records[n]["outcome"] == "not forwarded" for n in ("1", "3", "4")),
    )
    check(
        "because the grant does not cover those lines",
        all("line-not-approved" in policies_hit(records[n]) for n in ("1", "3", "4")),
    )
    check("only line 2 reached the payment system", [p["line_id"] for p in stack.ledger()] == ["2"])


if __name__ == "__main__":
    run_as_script(__name__)
