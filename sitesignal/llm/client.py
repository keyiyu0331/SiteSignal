"""One wrapper around the model: fixed configuration, structured output, call logging."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Protocol

from dotenv import load_dotenv
from pydantic import BaseModel

# Read ANTHROPIC_API_KEY from a .env file at the repository root, if there is one.
# A variable already set in the shell wins. The .env file is git-ignored.
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

MODEL = "claude-opus-5-5"
PROVIDER = "Anthropic API"
EFFORT = "high"
MAX_TOKENS = 16000
PRICE_IN, PRICE_OUT = 4.0, 20.0      # dollars per million tokens, for the cost estimate
PROMPT_DIR = Path(__file__).resolve().parents[2] / "prompts"


class LLMError(RuntimeError):
    """The call produced no usable output (refusal, truncation, schema failure, API error)."""


class LLM(Protocol):
    def call(self, step: str, prompt: str, user: str, schema: type[BaseModel], ref: str = "") -> BaseModel: ...


def load_prompt(name: str) -> str:
    """Prompts are versioned files, e.g. 'judge_v1'."""
    return (PROMPT_DIR / f"{name}.md").read_text()


class AnthropicLLM:
    """Calls the model with the configuration documented in docs/llm_configuration.md.

    This model does not accept temperature, top_p or top_k, and its thinking cannot
    be turned off; depth is set with `effort`, which is fixed for every call.
    No refusal fallback is configured: a different model answering silently would
    break the same-model comparison, so a refusal is treated as a failed call.
    """

    def __init__(self, log: Callable[[dict], None] | None = None, client=None):
        import anthropic
        self._anthropic = anthropic
        self.client = client or anthropic.Anthropic()
        self.log = log or (lambda row: None)

    def call(self, step: str, prompt: str, user: str, schema: type[BaseModel], ref: str = "") -> BaseModel:
        system = load_prompt(prompt)
        row = {"step": step, "prompt_version": prompt, "model": MODEL, "effort": EFFORT, "ref": ref,
               "system": system, "input": user, "output": "", "input_tokens": 0,
               "output_tokens": 0, "seconds": 0.0, "error": ""}
        t0 = time.time()
        try:
            with self.client.messages.stream(
                model=MODEL, max_tokens=MAX_TOKENS, system=system,
                messages=[{"role": "user", "content": user}],
                thinking={"type": "adaptive"}, output_config={"effort": EFFORT},
                output_format=schema,
            ) as stream:
                resp = stream.get_final_message()
            row["input_tokens"] = resp.usage.input_tokens
            row["output_tokens"] = resp.usage.output_tokens
            row["output"] = "".join(b.text for b in resp.content if b.type == "text")
            if resp.stop_reason != "end_turn":
                raise LLMError(f"stop_reason={resp.stop_reason}")
            parsed = getattr(resp, "parsed_output", None)
            return parsed if parsed is not None else schema.model_validate_json(row["output"])
        except LLMError as e:
            row["error"] = str(e)
            raise
        except (self._anthropic.APIError, ValueError) as e:
            row["error"] = f"{type(e).__name__}: {e}"
            raise LLMError(row["error"]) from e
        finally:
            row["seconds"] = round(time.time() - t0, 2)
            self.log(row)


class ReplayLLM:
    """Test double: returns scripted outputs per step, in order, and records the calls."""

    def __init__(self, script: dict[str, list]):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[dict] = []

    def call(self, step: str, prompt: str, user: str, schema: type[BaseModel], ref: str = "") -> BaseModel:
        try:
            parsed = json.loads(user)
        except json.JSONDecodeError:      # step 1 sends JSON followed by the protocol text
            parsed = user
        self.calls.append({"step": step, "prompt": prompt, "input": parsed, "ref": ref})
        out = self.script[step].pop(0)
        if isinstance(out, BaseException):   # KeyboardInterrupt too
            raise out
        if callable(out):
            out = out(parsed)
        return schema.model_validate(out)
