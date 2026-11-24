"""Run a minimal tool-calling Agent against an OpenAI-style Chat Completions API.

Configure OPENAI_BASE_URL, OPENAI_MODEL, and OPENAI_API_KEY in the repository-root .env file.
LLM_* variables take priority when both are set.
"""

import logging

from dotenv import load_dotenv

from agent_engineering.agent import Agent
from agent_engineering.provider import OpenAICompatibleChatClient
from agent_engineering.tools import FunctionTool, ToolRegistry


def multiply(left: int, right: int) -> int:
    """Multiply two integers."""
    return left * right


def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="multiply",
            description="Multiply two integers and return the product.",
            parameters={
                "type": "object",
                "properties": {
                    "left": {"type": "integer", "description": "First integer"},
                    "right": {"type": "integer", "description": "Second integer"},
                },
                "required": ["left", "right"],
                "additionalProperties": False,
            },
            handler=multiply,
        )
    )

    agent = Agent(
        provider=OpenAICompatibleChatClient(),
        tools=registry,
        system_prompt=(
            "You are a concise math assistant. Use the multiply tool for multiplication "
            "instead of calculating the product yourself."
        ),
    )
    print("Final answer:", agent.run("What is 23 multiplied by 19? Show the calculation briefly."))


if __name__ == "__main__":
    main()
