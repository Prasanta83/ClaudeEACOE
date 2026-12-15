"""Shared LLM gateway client. Every part of the project calls the LLM through here.

Reads GEP_BASE_URL, GEP_API_KEY and GEP_MODEL from the environment (a local .env is
loaded via python-dotenv) and talks to the org-mandated gateway with the OpenAI SDK.

The one public call is chat_json(): it asks for JSON matching a Pydantic model, with the
JSON Schema written directly into the prompt (we do NOT use OpenAI's Structured Outputs /
response_format, which isn't confirmed to work on the gateway), validates the reply, and
on failure retries, feeding the validation error back to the model.

Usage:
    from agent.llm_client import chat_json
    result = chat_json([{"role": "user", "content": "..."}], MyModel)   # -> MyModel
"""
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import TypeVar

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, ValidationError

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

T = TypeVar("T", bound=BaseModel)

MAX_RETRIES = 3  # retries AFTER the first attempt, so at most 4 calls per request
_ERROR_FEEDBACK_CHARS = 1500


class LLMConfigError(RuntimeError):
    """A required GEP_* environment variable is missing."""


class LLMValidationError(RuntimeError):
    """The model never produced JSON matching the schema, even after retries."""

    def __init__(self, message: str, last_response: str):
        super().__init__(message)
        self.last_response = last_response


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise LLMConfigError(f"{name} is not set. Add it to your .env file (see .env.example).")
    return value


@lru_cache(maxsize=1)
def get_client() -> OpenAI:
    """The single gateway client for the whole process."""
    return OpenAI(base_url=_require("GEP_BASE_URL"), api_key=_require("GEP_API_KEY"))


def get_model() -> str:
    return _require("GEP_MODEL")


def _schema_instruction(response_model: type[BaseModel]) -> str:
    schema = json.dumps(response_model.model_json_schema(), indent=2)
    return (
        "Respond with ONLY a single JSON object that conforms to this JSON Schema. "
        "No markdown, no code fences, no commentary before or after, no extra fields.\n\n"
        f"JSON Schema:\n{schema}"
    )


def _extract_json(text: str) -> str:
    """Tolerate code fences or stray prose around the JSON object."""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start:end + 1]
    return text


def chat_json(
    messages: list[dict],
    response_model: type[T],
    *,
    max_retries: int = MAX_RETRIES,
    temperature: float | None = None,
) -> T:
    """Ask the LLM for JSON matching `response_model`; validate; retry with error feedback.

    `messages` is a normal chat message list; it is not modified. The schema instruction
    is appended to the system message (or added as one). `temperature` is only sent if
    given, since some gateway models reject the parameter.
    Raises LLMValidationError if all 1 + max_retries attempts fail validation.
    API/network errors are not retried here and propagate unchanged.
    """
    convo = [dict(m) for m in messages]
    instruction = _schema_instruction(response_model)
    if convo and convo[0]["role"] == "system":
        convo[0]["content"] = f"{convo[0]['content']}\n\n{instruction}"
    else:
        convo.insert(0, {"role": "system", "content": instruction})

    client, model = get_client(), get_model()
    kwargs = {} if temperature is None else {"temperature": temperature}
    raw, last_error = "", None

    for attempt in range(max_retries + 1):
        response = client.chat.completions.create(model=model, messages=convo, **kwargs)
        raw = response.choices[0].message.content or ""
        try:
            return response_model.model_validate_json(_extract_json(raw))
        except ValidationError as exc:
            last_error = str(exc)[:_ERROR_FEEDBACK_CHARS]
            if attempt == max_retries:
                break
            convo.append({"role": "assistant", "content": raw})
            convo.append({"role": "user", "content": (
                "Your previous reply did not validate against the schema:\n"
                f"{last_error}\n\n"
                "Reply again with ONLY the corrected JSON object.")})

    raise LLMValidationError(
        f"No valid {response_model.__name__} after {max_retries + 1} attempts. "
        f"Last error: {last_error}", raw)
