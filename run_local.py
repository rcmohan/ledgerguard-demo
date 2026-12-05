"""Start the demo on this machine.

    python run_local.py                      # offline, simulated agent
    python run_local.py --model gemini-3.5-flash
    python run_local.py --reset              # erase ledger, approvals and logs first
    python run_local.py --enforcement off    # start with the task check off

Each process gets only the keys and tokens it needs: the approval service holds
the grant signing key, the UI holds the user-token signing key, and the services
that verify hold public keys. Development keys are created in var/keys.

With LEDGERGUARD_AGENT_RESOURCE set, only the UI starts: point the *_URL
variables at the deployed services (see README).
"""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UI = "ui.app:app"
SERVICES = {
    "services.invoice_tool.app:app": 8001,
    "services.payments_tool.app:app": 8002,
    "services.payment_system.app:app": 8003,
    "services.approval_service.app:app": 8004,
}
DATABASES = ("payments.db", "ui_activity.db", "approvals.db", "audit.db")
SECRETS = (
    "USER_TOKEN_PRIVATE_KEY_FILE", "GRANT_PRIVATE_KEY_FILE", "REGISTRY_TOKEN",
    "DEMO_ADMIN_TOKEN", "LEDGERGUARD_ALLOW_ENFORCEMENT_SWITCH",
    "GEMINI_API_KEY", "GOOGLE_API_KEY",
)


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines. Comments and empty values are skipped."""
    if not path.exists():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.strip().partition("=")
        if not separator or name.startswith("#"):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            values[name.strip()] = value
    return values


def build_environment(
    inherited: dict[str, str], from_file: dict[str, str]
) -> tuple[dict[str, str], list[str]]:
    """The demo's .env wins over inherited variables.

    Editors can load other .env files into their terminals (VS Code's
    python.terminal.useEnvFile does), so an inherited value may be a stale key
    from elsewhere. Also returns the names whose inherited value was replaced.
    """
    environment = {**inherited, **from_file}
    replaced = [n for n, v in from_file.items() if n in inherited and inherited[n] != v]
    # google-genai prefers GOOGLE_API_KEY, which would silently beat the file's key.
    if "GEMINI_API_KEY" in from_file and "GOOGLE_API_KEY" not in from_file:
        if environment.pop("GOOGLE_API_KEY", None) is not None:
            replaced.append("GOOGLE_API_KEY")
    return environment, replaced


def process_environments(
    base: dict[str, str], targets: list[str], key_dir: Path
) -> dict[str, dict[str, str]]:
    """The environment of each process, with secrets only where they are used."""
    from services.shared.tokens import ensure_keypair

    grant_private, grant_public = ensure_keypair(key_dir, "grant_signing")
    user_private, user_public = ensure_keypair(key_dir, "user_token")
    registry, admin = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    extra = {
        "services.approval_service.app:app": {
            "GRANT_PRIVATE_KEY_FILE": str(grant_private),
            "USER_TOKEN_PUBLIC_KEY_FILE": str(user_public),
            "REGISTRY_TOKEN": registry,
            "DEMO_ADMIN_TOKEN": admin,
        },
        "services.payments_tool.app:app": {
            "GRANT_PUBLIC_KEY_FILE": str(grant_public),
            "USER_TOKEN_PUBLIC_KEY_FILE": str(user_public),
            "REGISTRY_TOKEN": registry,
            "DEMO_ADMIN_TOKEN": admin,
            "LEDGERGUARD_ALLOW_ENFORCEMENT_SWITCH": "true",
        },
        UI: {
            "USER_TOKEN_PRIVATE_KEY_FILE": str(user_private),
            "DEMO_ADMIN_TOKEN": admin,
            # The local agent runs inside the UI process.
            **{k: base[k] for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY") if k in base},
        },
    }
    common = {k: v for k, v in base.items() if k not in SECRETS}
    return {target: common | extra.get(target, {}) for target in targets}


def port_in_use(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def wait_for(url: str, process: subprocess.Popen, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SystemExit(f"{url} exited with code {process.returncode}")
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return
        except OSError:
            time.sleep(0.3)
    raise SystemExit(f"{url} did not start within {timeout:.0f}s")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", help='"scripted" (default) or a Gemini model id')
    parser.add_argument("--port", type=int, default=8000, help="UI port")
    parser.add_argument("--reset", action="store_true", help="erase local ledger, approvals and logs")
    parser.add_argument("--enforcement", choices=["enforce", "off"], help="initial mode (default: enforce)")
    args = parser.parse_args()

    environment, replaced = build_environment(dict(os.environ), read_env_file(ROOT / ".env"))
    if replaced:
        print(f"Using .env instead of the terminal's value for: {', '.join(replaced)}")
    if args.model:
        environment["LEDGERGUARD_MODEL"] = args.model
    if args.enforcement:
        environment["ENFORCEMENT"] = args.enforcement
    environment.setdefault("LEDGERGUARD_MODEL", "scripted")
    remote = bool(environment.get("LEDGERGUARD_AGENT_RESOURCE"))

    if args.reset:
        for name in DATABASES:
            (ROOT / "var" / name).unlink(missing_ok=True)

    targets = {} if remote else dict(SERVICES)
    targets[UI] = args.port
    busy = [str(port) for port in targets.values() if port_in_use(port)]
    if busy:
        raise SystemExit(f"Port(s) already in use: {', '.join(busy)}")

    environments = process_environments(environment, list(targets), ROOT / "var" / "keys")
    if remote:
        # The deployed services have their own secrets; demo administration is off.
        environments[UI].pop("DEMO_ADMIN_TOKEN")

    processes: list[subprocess.Popen] = []
    try:
        for target, port in targets.items():
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", target, "--host", "127.0.0.1",
                 "--port", str(port), "--log-level", "warning"],
                cwd=ROOT,
                env=environments[target],
            )
            processes.append(process)
            health = "/" if target == UI else "/healthz"
            wait_for(f"http://127.0.0.1:{port}{health}", process)

        mode = "deployed agent" if remote else environment["LEDGERGUARD_MODEL"]
        print(f"\nLedgerGuard is running ({mode}). Open http://127.0.0.1:{args.port}/")
        print("Press Ctrl+C to stop.\n", flush=True)
        while all(process.poll() is None for process in processes):
            time.sleep(1)
        raise SystemExit("A service stopped unexpectedly.")
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    main()
