"""Run an AsyncAgent under bounded admission and graceful shutdown.

Install from the repository root:
    pip install -e ".[async-openai]"

Configure DASHSCOPE_API_KEY and DASHSCOPE_MODEL (and optionally
DASHSCOPE_BASE_URL) in the repository-root .env file, then run. The default
provider uses Chat Completions; set ASYNC_LLM_API=responses to select the
Responses API adapter:
    python examples/async_runtime_end_to_end.py
"""

from __future__ import annotations

import asyncio
import logging
import os

from dotenv import load_dotenv

import agent_engineering as ae

logger = logging.getLogger("async_runtime_demo")


async def multiply(left: int, right: int) -> int:
    """Multiply two integers asynchronously."""
    await asyncio.sleep(0)
    return left * right


def build_tools() -> ae.AsyncToolRegistry:
    registry = ae.AsyncToolRegistry()
    registry.register(
        ae.AsyncFunctionTool(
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
    return registry


async def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )

    admission = ae.AsyncAdmissionController(max_concurrent=4, max_waiters=8)
    lifecycle = ae.AsyncRuntimeLifecycle(admission)
    run_started = asyncio.Event()

    def on_agent_event(event: ae.AgentEvent) -> None:
        logger.info(
            "agent_event run_id=%s event=%s turn=%s tool=%s error_type=%s",
            event.run_id,
            event.event_type.value,
            event.turn,
            event.tool_name,
            event.error_type,
        )
        if event.event_type is ae.AgentEventType.RUN_STARTED:
            run_started.set()

    api_style = os.getenv("ASYNC_LLM_API", "chat_completions").strip().lower()
    if api_style == "responses":
        provider_client = ae.AsyncOpenAIResponsesClient()
    elif api_style == "chat_completions":
        provider_client = ae.AsyncOpenAICompatibleChatClient()
    else:
        raise ValueError("ASYNC_LLM_API must be 'chat_completions' or 'responses'")

    async with provider_client as provider:
        agent = ae.AsyncAgent(
            provider=provider,
            tools=build_tools(),
            system_prompt=(
                "You are a concise math assistant. Use the multiply tool for "
                "multiplication rather than calculating the product yourself."
            ),
            admission_controller=admission,
            event_handler=on_agent_event,
        )

        run_task = asyncio.create_task(
            agent.run("What is 23 multiplied by 19? Explain briefly.")
        )
        await run_started.wait()
        logger.info(
            "shutdown requested active=%d waiting=%d",
            admission.active,
            admission.waiting,
        )

        try:
            await lifecycle.shutdown(timeout=55.0)
        except ae.RuntimeDrainTimeout:
            logger.warning(
                "grace period expired; lifecycle remains DRAINING active=%d",
                lifecycle.active,
            )
            # The drain task and active Agent run continue. Do not close the
            # provider while its request is still in flight.
            await lifecycle.wait_closed()

        try:
            answer = await run_task
        except ae.AdmissionClosed:
            logger.info("run was rejected because shutdown closed admission")
            raise

        logger.info("runtime stopped state=%s active=%d", lifecycle.state, admission.active)
        print("Final answer:", answer)


if __name__ == "__main__":
    asyncio.run(main())
