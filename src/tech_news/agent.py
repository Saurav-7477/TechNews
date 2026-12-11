"""A small tool-calling agent over the tech-news corpus, traced with LangSmith.

With LANGSMITH_TRACING=true, each call to `run_agent` produces one trace:

    tech_news_agent         (chain)      <- @traceable on run_agent
    |- chat completion      (llm)        <- wrap_openai: prompt, response, tokens, latency
    |- search_news          (retriever)  <- @traceable(run_type="retriever")
    |- days_between         (tool)       <- @traceable(run_type="tool")
    `- chat completion      (llm)        <- final answer

No LangChain or LangGraph is needed: `traceable` and `wrap_openai` work on plain Python.
"""

import json
import math
from datetime import date
from functools import lru_cache

from langsmith import traceable
from langsmith.wrappers import wrap_openai

from tech_news.data import ARTICLES
from tech_news.llm import chat_client, chat_model, embed

# Two prompt versions so you can run an experiment per version and compare
# them side by side in LangSmith.
PROMPTS = {
    "v1": "You are a tech news assistant. Use the tools to answer the user's question.",
    "v2": (
        "You are a tech news assistant. Answer only from articles returned by search_news; "
        "never use outside knowledge. If articles disagree, trust the most recent one. "
        "Use days_between for any date arithmetic. If the articles don't contain the answer, "
        "say you don't know. Answer in one or two sentences and cite article ids like [a01]."
    ),
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_news",
            "description": "Semantic search over the tech news archive. Returns the most relevant "
            "articles with id, title, date and full text.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "What to search for."}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "days_between",
            "description": "Number of days from start_date to end_date (ISO dates, YYYY-MM-DD).",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                },
                "required": ["start_date", "end_date"],
            },
        },
    },
]


@lru_cache
def llm():
    """The chat client from llm.py, wrapped so every call is traced as an llm run."""
    return wrap_openai(chat_client())


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


@lru_cache
def _index() -> list[tuple[dict, list[float]]]:
    """Embed every article once per process (one batched embedding call)."""
    vectors = embed([f"{a['title']}\n{a['text']}" for a in ARTICLES])
    return list(zip(ARTICLES, vectors))


@traceable(run_type="retriever")
def search_news(query: str, k: int = 3) -> list[dict]:
    """Return the k closest articles.

    The {"type": "Document", "page_content", "metadata"} shape is what LangSmith
    renders as a document list in the trace view.
    """
    qv = embed(query)[0]
    scored = sorted(((cosine(qv, v), a) for a, v in _index()), key=lambda s: s[0], reverse=True)
    return [
        {
            "type": "Document",
            "page_content": a["text"],
            "metadata": {"id": a["id"], "title": a["title"], "date": a["date"], "score": round(s, 4)},
        }
        for s, a in scored[:k]
    ]


@traceable(run_type="tool")
def days_between(start_date: str, end_date: str) -> int:
    return (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days


@traceable(name="tech_news_agent")
def run_agent(question: str, prompt_version: str = "v2", top_k: int = 3, max_steps: int = 6) -> dict:
    """Run the tool-calling loop and return the answer plus what the agent did.

    The extra fields (tool_calls, retrieved_ids, contexts) aren't for the user;
    the evaluators use them to score retrieval, groundedness and trajectory.
    """
    messages: list[dict] = [
        {"role": "system", "content": PROMPTS[prompt_version]},
        {"role": "user", "content": question},
    ]
    tool_calls: list[str] = []
    seen: dict[str, dict] = {}  # article id -> document, everything retrieved

    for _ in range(max_steps):
        msg = llm().chat.completions.create(model=chat_model(), messages=messages, tools=TOOLS).choices[0].message
        if not msg.tool_calls:
            return _result(msg.content or "", tool_calls, seen)

        messages.append(
            {"role": "assistant", "content": msg.content, "tool_calls": [tc.model_dump() for tc in msg.tool_calls]}
        )
        for tc in msg.tool_calls:
            name = tc.function.name
            tool_calls.append(name)
            try:
                args = json.loads(tc.function.arguments)
                if name == "search_news":
                    docs = search_news(args["query"], k=top_k)
                    seen.update({d["metadata"]["id"]: d for d in docs})
                    content = json.dumps([{**d["metadata"], "text": d["page_content"]} for d in docs])
                elif name == "days_between":
                    content = str(days_between(args["start_date"], args["end_date"]))
                else:
                    content = f"Error: unknown tool {name}"
            except (KeyError, ValueError, TypeError) as e:
                content = f"Error: {e}"  # let the model see the error and retry
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": content})

    return _result("Stopped: reached the step limit without an answer.", tool_calls, seen)


def _result(answer: str, tool_calls: list[str], seen: dict[str, dict]) -> dict:
    return {
        "answer": answer,
        "tool_calls": tool_calls,
        "retrieved_ids": sorted(seen),
        "contexts": [
            f"[{i}] {d['metadata']['title']} ({d['metadata']['date']}): {d['page_content']}"
            for i, d in sorted(seen.items())
        ],
    }
