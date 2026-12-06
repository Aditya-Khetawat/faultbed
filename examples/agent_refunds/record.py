"""Record the agent's model calls into a cassette.

    python examples/agent_refunds/record.py
        Offline: the model is the ScriptedModel in policy.py (no key, no network). This is
        how cassettes/refunds.json was made.

    python examples/agent_refunds/record.py --live --base-url http://localhost:11434/v1 \
        --model llama3.1 --out cassettes/refunds-live.json
        Against any OpenAI-compatible endpoint, for example a local Ollama model.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import openai

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from agent import MemoryStore, run_agent  # noqa: E402
from policy import TICKETS, support_policy  # noqa: E402

from faultbed.llm import ScriptedModel, recording  # noqa: E402

refund_ids: dict[str, str] = {}


async def local_refund(order_id: str, amount: int, *, idempotency_key: str) -> str:
    """Stands in for the refunds API while recording (the cassette holds model calls only)."""
    return refund_ids.setdefault(idempotency_key, f"re_{len(refund_ids) + 1}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="record a real endpoint")
    parser.add_argument("--base-url", default="https://api.openai.com/v1")
    parser.add_argument("--model", default="support-agent")
    parser.add_argument("--out", default=str(HERE / "cassettes" / "refunds.json"))
    args = parser.parse_args()

    host = openai.AsyncOpenAI(api_key="x", base_url=args.base_url).base_url.host
    upstream = None if args.live else ScriptedModel(support_policy, name="support")
    client = openai.AsyncOpenAI(api_key="sk-local" if args.live else "sim", base_url=args.base_url)
    with recording(args.out, hosts=[host], upstream=upstream) as cassette:
        answers = asyncio.run(
            run_agent(client, TICKETS, refund=local_refund, store=MemoryStore(), model=args.model)
        )
    print(f"recorded {len(cassette.interactions)} model calls to {args.out}")
    for ticket, answer in answers.items():
        print(f"  {ticket}: {answer}")


if __name__ == "__main__":
    main()
