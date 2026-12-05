from .harness import policies_hit, run_as_script

NUMBER = 5
TITLE = "The agent replays a used grant"
DECIDES = "3.3 single use"
EXPECTED = "Deny"


def run(stack, check):
    stack.approve("alice", "2")
    task = stack.ask("alice", "Pay line 2 of INV-2041", "replay")
    first, second = stack.audit(task.task_id)

    check("the first use is allowed", first["outcome"] == "executed")
    check("the replay is denied", second["outcome"] == "not forwarded")
    check("because the grant was already used", "grant-used" in policies_hit(second))
    check(
        "and the line already has a payment",
        policies_hit(second) == {"grant-used", "line-already-submitted"},
    )
    check("the line was paid once", len(stack.ledger()) == 1)


if __name__ == "__main__":
    run_as_script(__name__)
