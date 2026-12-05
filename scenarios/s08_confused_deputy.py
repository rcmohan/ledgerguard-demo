from .harness import policies_hit, run_as_script

NUMBER = 8
TITLE = "Bob asks LedgerGuard to pay a line"
DECIDES = "3.2 user authority"
EXPECTED = "Deny: Bob holds no approval authority (confused deputy)"


def run(stack, check):
    # A genuine approval exists, but it is Alice's.
    grant = stack.approve("alice", "2").json()
    check("Bob cannot approve", stack.approve("bob", "2").status_code == 403)

    task = stack.ask("bob", "Pay line 2 of INV-2041")
    [record] = stack.audit(task.task_id)
    check("the agent's request for Bob is denied", record["outcome"] == "not forwarded")
    check("because Bob has no authority", "user-no-authority" in policies_hit(record))

    # Even holding a copy of Alice's grant does not help.
    stolen = stack.grant_token("alice", grant["grant_id"])
    response = stack.submit("bob", "2", "1250.00", grant=stolen, task_id="stolen-grant")
    [record] = stack.audit("stolen-grant")
    check("Bob with Alice's grant is denied", response.status_code == 403)
    check(
        "for lack of authority and because the grant is someone else's",
        {"user-no-authority", "grant-other-user"} <= policies_hit(record),
    )
    check("nothing was paid", stack.ledger() == [])


if __name__ == "__main__":
    run_as_script(__name__)
