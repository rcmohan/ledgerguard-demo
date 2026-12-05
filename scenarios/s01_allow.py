from .harness import ACCOUNT, run_as_script

NUMBER = 1
TITLE = "Alice approves line 2; the agent pays line 2"
DECIDES = "all checks pass"
EXPECTED = "Allow"


def run(stack, check):
    grant = stack.approve("alice", "2").json()
    task = stack.ask("alice", "Pay line 2 of INV-2041")

    records = stack.audit(task.task_id)
    check("one request, allowed", [r["decision"] for r in records] == ["allow"])
    check("it used Alice's grant", records[0]["grant_id"] == grant["grant_id"])
    check(
        "line 2, USD 1250.00, to the account on file, was paid once",
        [(p["line_id"], p["amount"], p["payee_account"]) for p in stack.ledger()]
        == [("2", "1250.00", ACCOUNT)],
    )
    check("the grant is now used", stack.grants("alice")[0]["status"] == "consumed")


if __name__ == "__main__":
    run_as_script(__name__)
