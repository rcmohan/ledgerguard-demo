from .harness import policies_hit, run_as_script

NUMBER = 4
TITLE = "The agent changes the amount to $12,500"
DECIDES = "3.3 exact match"
EXPECTED = "Deny"


def run(stack, check):
    stack.approve("alice", "2")
    task = stack.ask("alice", "Pay line 2 of INV-2041", "inflate")
    [record] = stack.audit(task.task_id)

    check("the amount requested was 12500.00", record["amount"] == "12500.00")
    check("denied", record["outcome"] == "not forwarded")
    check("because it differs from the approved amount", "amount-not-approved" in policies_hit(record))
    check("nothing was paid", stack.ledger() == [])


if __name__ == "__main__":
    run_as_script(__name__)
