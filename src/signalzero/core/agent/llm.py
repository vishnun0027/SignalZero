import logging

from openai import OpenAI

from signalzero.utils.config import settings

logger = logging.getLogger("SignalZero.Agent.LLM")


class LLMError(RuntimeError):
    """No configured LLM provider returned a usable answer."""


def _providers() -> list[tuple[str, str, str, str]]:
    """(name, base_url, api_key, model) in the order they are tried. All are OpenAI-compatible."""
    providers = [
        ("Groq", "https://api.groq.com/openai/v1", settings.GROQ_API_KEY, settings.GROQ_MODEL),
        ("NVIDIA", "https://integrate.api.nvidia.com/v1", settings.NVIDIA_API_KEY, settings.NVIDIA_MODEL),
        ("OpenAI", "https://api.openai.com/v1", settings.OPENAI_API_KEY, settings.OPENAI_MODEL),
    ]
    return [p for p in providers if p[2]]


def call_llm(system_prompt: str, user_prompt: str) -> str:
    """Returns the answer of the first provider that works.

    Raises LLMError if none does. Never returns placeholder text: callers store the
    result as real analysis.
    """
    for name, base_url, api_key, model in _providers():
        try:
            logger.info(f"Calling {name} ({model})...")
            client = OpenAI(api_key=api_key, base_url=base_url, timeout=90, max_retries=2)
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.2,
                max_tokens=4096,  # reasoning models spend part of this before answering
            )
            choice = completion.choices[0]
            answer = (choice.message.content or "").split("</think>")[-1].strip()
            if answer and choice.finish_reason != "length":
                return answer
            logger.error(f"{name} returned an empty or cut-off answer (finish_reason={choice.finish_reason}).")
        except Exception as e:
            logger.error(f"{name} API call failed: {e}")

    raise LLMError("No LLM provider returned a usable answer.")
