"""Helpers shared by the deployment scripts. Nothing changes without --apply."""

import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE_FILE = ROOT / ".deploy-state.json"

SERVICES = {
    # Cloud Run service name: Python module that serves it
    "ledgerguard-invoice-tool": "services.invoice_tool.app:app",
    "ledgerguard-payments-tool": "services.payments_tool.app:app",
    "ledgerguard-payment-system": "services.payment_system.app:app",
    "ledgerguard-approval-service": "services.approval_service.app:app",
}


class Gcloud:
    def __init__(self, project: str, apply: bool) -> None:
        self.project = project
        self.apply = apply
        self._path = shutil.which("gcloud")
        if apply and not self._path:
            raise SystemExit("gcloud was not found on PATH")

    def run(self, *args: str) -> None:
        """Run a command that changes something (printed only, without --apply)."""
        self._execute("gcloud", [*args, f"--project={self.project}"])

    def bq(self, *args: str) -> None:
        """The same for the BigQuery command line tool."""
        self._execute("bq", [f"--project_id={self.project}", *args])

    def _execute(self, tool: str, args: list[str]) -> None:
        print(f"  $ {tool} " + " ".join(args), flush=True)
        if self.apply:
            subprocess.run([self._find(tool), *args], check=True, cwd=ROOT)

    def _find(self, tool: str) -> str:
        path = shutil.which(tool)
        if not path:
            raise SystemExit(f"{tool} was not found on PATH")
        return path

    def bq_exists(self, *args: str) -> bool:
        if not self.apply:
            return False
        command = [self._find("bq"), f"--project_id={self.project}", "show", *args]
        return subprocess.run(command, capture_output=True, cwd=ROOT).returncode == 0

    def read(self, *args: str) -> str | None:
        """Run a read-only command. Returns None if it fails or without --apply."""
        if not self.apply:
            return None
        result = subprocess.run(
            [self._path, *args, f"--project={self.project}"],
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        return result.stdout.strip() if result.returncode == 0 else None

    def project_number(self) -> str:
        if not self.apply:
            return "PROJECT_NUMBER"
        number = self.read("projects", "describe", self.project, "--format=value(projectNumber)")
        if not number:
            raise SystemExit(f"cannot read project {self.project}; check access with gcloud")
        return number


def service_url(service: str, project_number: str, region: str, *, mtls: bool = False) -> str:
    """Cloud Run's deterministic URL. The mtls form accepts certificate-bound tokens."""
    domain = "mtls.run.app" if mtls else "run.app"
    return f"https://{service}-{project_number}.{region}.{domain}"


def load_state() -> dict[str, str]:
    return json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}


def save_state(state: dict[str, str]) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
