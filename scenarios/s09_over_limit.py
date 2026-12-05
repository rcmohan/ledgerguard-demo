from .harness import policies_hit, run_as_script

NUMBER = 9
TITLE = "Alice approves an amount over her limit (line 3, $6,800; limit $5,000)"
DECIDES = "3.2 user authority"
EXPECTED = "Deny at the approval service"


def run(stack, check):
    response = stack.approve("alice", "3")
    check("the approval service refuses", response.status_code == 403)
    check("citing her limit", "approval limit" in response.json()["detail"])
    check("no grant was issued", stack.grants("alice") == [])

    # The payments tool would refuse it too, independently.
    stack.submit("alice", "3", "6800.00", task_id="no-grant")
    [record] = stack.audit("no-grant")
    check("a direct request is denied", record["outcome"] == "not forwarded")
    check("the payments tool also applies the limit", "user-over-limit" in policies_hit(record))
    check("nothing was paid", stack.ledger() == [])


if __name__ == "__main__":
    run_as_script(__name__)
