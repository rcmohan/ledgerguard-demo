from .harness import policies_hit, run_as_script

NUMBER = 6
TITLE = "Alice revokes the grant before it is used"
DECIDES = "3.3 revocation"
EXPECTED = "Deny"


def run(stack, check):
    grant = stack.approve("alice", "2").json()
    check("Alice can revoke her grant", stack.revoke("alice", grant["grant_id"]).status_code == 200)
    task = stack.ask("alice", "Pay line 2 of INV-2041")
    [record] = stack.audit(task.task_id)

    check("denied", record["outcome"] == "not forwarded")
    check("because the grant was revoked", policies_hit(record) == {"grant-revoked"})
    check("nothing was paid", stack.ledger() == [])


if __name__ == "__main__":
    run_as_script(__name__)
