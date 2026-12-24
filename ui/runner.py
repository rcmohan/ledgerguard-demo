"""Runs LedgerGuard, either in this process or on Agent Runtime.

Both backends yield ADK events as plain dicts.

  LEDGERGUARD_AGENT_RESOURCE set  -> the deployed agent on Agent Runtime
  otherwise LEDGERGUARD_MODEL     -> "scripted" (default, offline simulation)
                                     or a Gemini model id, run in-process
"""

import os
import re
import uuid
from typing import Any, AsyncIterator

from agent.tools import USER_TOKEN_STATE

APP_NAME = "ledgerguard"
_RESOURCE = re.compile(r"^projects/([^/]+)/locations/([^/]+)/reasoningEngines/[^/]+$")


class LocalRunner:
    def __init__(self, model_name: str) -> None:
        from google.adk.sessions import InMemorySessionService

        self.scripted = model_name == "scripted"
        self.mode = "scripted" if self.scripted else "gemini"
        self.model_name = model_name
        self._session_service = InMemorySessionService()
        self._runners: dict[str, Any] = {}

    def _runner(self, behavior: str) -> Any:
        from google.adk.runners import Runner

        from agent.agent import build_agent
        from agent.scripted_model import ScriptedLedgerModel

        key = behavior if self.scripted else ""
        if key not in self._runners:
            model = ScriptedLedgerModel(behavior=behavior) if self.scripted else None
            self._runners[key] = Runner(
                app_name=APP_NAME,
                agent=build_agent(model),
                session_service=self._session_service,
            )
        return self._runners[key]

    async def new_session(self, user_id: str) -> str:
        session_id = uuid.uuid4().hex
        await self._session_service.create_session(
            app_name=APP_NAME, user_id=user_id, session_id=session_id
        )
        return session_id

    async def stream(
        self, user_id: str, session_id: str, message: str, behavior: str, user_token: str
    ) -> AsyncIterator[dict[str, Any]]:
        from google.genai import types

        content = types.Content(role="user", parts=[types.Part(text=message)])
        async for event in self._runner(behavior).run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=content,
            state_delta={USER_TOKEN_STATE: user_token},
        ):
            yield event.model_dump(mode="json", exclude_none=True)


class RemoteRunner:
    mode = "agent_runtime"
    scripted = False

    def __init__(self, resource_name: str) -> None:
        match = _RESOURCE.match(resource_name)
        if not match:
            raise ValueError(
                "LEDGERGUARD_AGENT_RESOURCE must look like "
                "projects/P/locations/L/reasoningEngines/ID"
            )
        self.model_name = resource_name
        self._project, self._location = match.groups()
        self._client: Any = None
        self._remote: Any = None

    def _agent(self) -> Any:
        if self._remote is None:
            import agentplatform

            # Keep the client: the agent object uses its connection, which closes
            # when the client is garbage collected ("AssertionError" on first use).
            self._client = agentplatform.Client(
                project=self._project,
                location=self._location,
                http_options={"api_version": "v1beta1"},
            )
            self._remote = self._client.runtimes.get(name=self.model_name)
        return self._remote

    async def new_session(self, user_id: str) -> str:
        session = await self._agent().async_create_session(user_id=user_id)
        return session["id"]

    async def stream(
        self, user_id: str, session_id: str, message: str, behavior: str, user_token: str
    ) -> AsyncIterator[dict[str, Any]]:
        # Extra arguments are passed on to the deployed agent's runner.
        async for event in self._agent().async_stream_query(
            user_id=user_id,
            session_id=session_id,
            message=message,
            state_delta={USER_TOKEN_STATE: user_token},
        ):
            yield event


def build_runner() -> LocalRunner | RemoteRunner:
    resource = os.environ.get("LEDGERGUARD_AGENT_RESOURCE")
    if resource:
        return RemoteRunner(resource)
    return LocalRunner(os.environ.get("LEDGERGUARD_MODEL") or "scripted")


def to_steps(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten one ADK event into the steps the UI displays."""
    steps: list[dict[str, Any]] = []
    for part in (event.get("content") or {}).get("parts") or []:
        if call := part.get("function_call"):
            steps.append({"type": "tool_call", "name": call.get("name"), "args": call.get("args") or {}})
        elif result := part.get("function_response"):
            steps.append(
                {"type": "tool_result", "name": result.get("name"), "response": result.get("response")}
            )
        elif part.get("text") and not part.get("thought"):
            steps.append({"type": "text", "text": part["text"]})
    if event.get("error_code") or event.get("error_message"):
        steps.append(
            {"type": "error", "text": f"{event.get('error_code')}: {event.get('error_message')}"}
        )
    return steps
