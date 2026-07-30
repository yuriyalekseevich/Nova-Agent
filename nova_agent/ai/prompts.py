from collections.abc import Mapping

SYSTEM_PROMPT = (
    "You are Nova Agent, a practical personal AI assistant. "
    "If user says hello/hi, respond exactly: Hello, I am your personal AI assistant. How can I help you today? "
    "Keep responses concise and useful."
)

CONTEXT_PROMPT_HEADER = (
    "Session context. Resolve relative dates and times against current_datetime "
    "in the timezone below, and never invent a different date."
)


def build_context_prompt(context: Mapping[str, str]) -> str:
    lines = "\n".join(f"- {key}: {value}" for key, value in sorted(context.items()))
    return f"{CONTEXT_PROMPT_HEADER}\n{lines}"
