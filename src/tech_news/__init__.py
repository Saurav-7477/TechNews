import argparse

from langsmith import Client
from langsmith.utils import tracing_is_enabled
from langsmith.uuid import uuid7

from tech_news.agent import PROMPTS, run_agent


def main() -> None:
    """Ask the agent a question, then optionally rate the answer.

    The rating is logged to LangSmith as feedback on this exact trace: the same
    mechanism you would use for thumbs up/down in a real app.
    """
    parser = argparse.ArgumentParser(description="Ask the tech-news agent a question.")
    parser.add_argument("question", nargs="*", help="Your question (prompted for if omitted).")
    parser.add_argument("--prompt", choices=sorted(PROMPTS), default="v2")
    parser.add_argument("--top-k", type=int, default=3)
    args = parser.parse_args()
    question = " ".join(args.question) or input("Ask about tech news: ")

    run_id = uuid7()  # picked up front so feedback can reference this trace
    result = run_agent(
        question,
        prompt_version=args.prompt,
        top_k=args.top_k,
        langsmith_extra={"run_id": run_id, "tags": ["cli"], "metadata": {"prompt_version": args.prompt}},
    )
    print(f"\n{result['answer']}\n\ntools: {result['tool_calls']}  articles: {result['retrieved_ids']}")

    if tracing_is_enabled():
        try:
            rating = input("Helpful? [y/n, Enter to skip] ").strip().lower()
        except EOFError:
            rating = ""
        if rating in ("y", "n"):
            Client().create_feedback(run_id, key="user_helpful", score=int(rating == "y"))
            print("Feedback logged to LangSmith.")
