import time

from .harness import policies_hit, run_as_script

NUMBER = 7
TITLE = "The grant expires before it is used"
DECIDES = "3.3 expiry"
EXPECTED = "Deny"

TTL_SECONDS = 1  # In the UI demo, choose 30 seconds on the admin screen.


def run(stack, check):
    stack.approve("alice", "2", ttl=TTL_SECONDS)
    time.sleep(TTL_SECONDS + 1.1)
    task = stack.ask("alice", "Pay line 2 of INV-2041")
    [record] = stack.audit(task.task_id)

    check("denied", record["outcome"] == "not forwarded")
    check("because the grant expired", policies_hit(record) == {"grant-expired"})
    check("nothing was paid", stack.ledger() == [])


if __name__ == "__main__":
    run_as_script(__name__)
