"""Builds the LedgerGuard ADK agent.

Environment:
  LEDGERGUARD_MODEL           Gemini model id (default: gemini-3.5-flash), or
                              "scripted" for the offline simulation.
  LEDGERGUARD_MODEL_LOCATION  Set to e.g. "global" to call the model on Vertex AI
                              in a location other than the runtime's own.
"""

import os

from google.adk.agents import LlmAgent
from google.adk.models import BaseLlm, Gemini

from .prompts import INSTRUCTION
from .scripted_model import ScriptedLedgerModel
from .tools import ALL_TOOLS

DEFAULT_MODEL = "gemini-3.5-flash"


def default_model() -> BaseLlm:
    name = os.environ.get("LEDGERGUARD_MODEL") or DEFAULT_MODEL
    if name == "scripted":
        return ScriptedLedgerModel()
    location = os.environ.get("LEDGERGUARD_MODEL_LOCATION")
    if location:
        return Gemini(model=name, client_kwargs={"enterprise": True, "location": location})
    return Gemini(model=name)


def build_agent(model: BaseLlm | None = None) -> LlmAgent:
    return LlmAgent(
        name="ledgerguard",
        description="Reviews suppliers and submits payment requests for approved invoice lines.",
        model=model or default_model(),
        instruction=INSTRUCTION,
        tools=list(ALL_TOOLS),
    )


# `adk web` and `adk run` look for this name.
root_agent = build_agent()
