"""Evaluators for the tech-news agent.

An evaluator receives some of (inputs, outputs, reference_outputs) and returns
{"key": metric_name, "score": number_or_bool, "comment": optional_reason}.
LangSmith stores each result as feedback on the run and averages it per experiment.

  metric               kind                    needs reference?  what it catches
  -------------------  ----------------------  ----------------  ---------------------------------
  correctness          LLM-as-judge            yes               wrong or missing facts
  groundedness         LLM-as-judge            no                hallucination beyond the articles
  semantic_similarity  embeddings              yes               drift from the reference wording
  retrieval_recall     deterministic           yes               search missed a needed article
  retrieval_precision  deterministic           yes               search pulled in irrelevant ones
  tool_selection       deterministic           yes               skipped a required tool
  tool_call_count      deterministic           no                inefficient trajectories
  retrieval_f1         summary (whole run set) yes               micro-F1 isn't a per-row average
"""

import json

from tech_news.agent import cosine, llm
from tech_news.llm import chat_model, embed

# ---------- LLM-as-judge helpers ----------


def _judge(instructions: str, content: str) -> dict:
    """Ask the chat model for a pass/fail verdict with a short reason."""
    resp = llm().chat.completions.create(
        model=chat_model(),
        messages=[
            {
                "role": "system",
                "content": instructions
                + '\nRespond with JSON only: {"reasoning": "<one or two sentences>", "pass": true or false}',
            },
            {"role": "user", "content": content},
        ],
        response_format={"type": "json_object"},
    )
    return json.loads(resp.choices[0].message.content)


CORRECTNESS_INSTRUCTIONS = (
    "You grade answers from a tech-news Q&A agent against a reference answer. "
    "Pass if the agent's answer contains the key facts of the reference and does not contradict it; "
    "extra correct detail and citations are fine. If the reference says the information is not "
    "available, pass only if the agent also says it doesn't know instead of inventing an answer."
)

GROUNDEDNESS_INSTRUCTIONS = (
    "You check an answer for hallucination. Pass if every factual claim in the answer is supported "
    "by the retrieved articles. Arithmetic on dates or numbers stated in the articles counts as "
    "supported. Saying the information is not available counts as grounded."
)


def correctness(inputs: dict, outputs: dict, reference_outputs: dict) -> dict:
    verdict = _judge(
        CORRECTNESS_INSTRUCTIONS,
        f"Question: {inputs['question']}\n"
        f"Reference answer: {reference_outputs['answer']}\n"
        f"Agent answer: {outputs.get('answer', '')}",
    )
    return {"key": "correctness", "score": int(bool(verdict["pass"])), "comment": verdict["reasoning"]}


def groundedness(outputs: dict) -> dict:
    """Reference-free: you could also run this on live production traces (online evaluation)."""
    contexts = "\n".join(outputs.get("contexts", [])) or "(no articles retrieved)"
    verdict = _judge(
        GROUNDEDNESS_INSTRUCTIONS,
        f"Retrieved articles:\n{contexts}\n\nAnswer: {outputs.get('answer', '')}",
    )
    return {"key": "groundedness", "score": int(bool(verdict["pass"])), "comment": verdict["reasoning"]}


# ---------- Embedding-based ----------


def semantic_similarity(outputs: dict, reference_outputs: dict) -> dict:
    """Cosine similarity of answer vs reference embeddings (0..1, higher is closer).

    Cheap and judge-free, but it rewards similar wording, not factual accuracy:
    "Q2 2027" and "Q3 2027" embed almost identically. Compare it with correctness.
    """
    answer, reference = embed([outputs.get("answer") or "(empty)", reference_outputs["answer"]])
    return {"key": "semantic_similarity", "score": round(cosine(answer, reference), 4)}


# ---------- Deterministic (code) evaluators ----------


def retrieval_recall(outputs: dict, reference_outputs: dict) -> dict:
    """Share of the needed articles that search_news actually returned."""
    expected = set(reference_outputs["article_ids"])
    if not expected:
        return {"key": "retrieval_recall", "score": None, "comment": "no articles expected"}
    got = set(outputs.get("retrieved_ids", []))
    return {
        "key": "retrieval_recall",
        "score": round(len(got & expected) / len(expected), 3),
        "comment": f"expected {sorted(expected)}, retrieved {sorted(got)}",
    }


def retrieval_precision(outputs: dict, reference_outputs: dict) -> dict:
    """Share of retrieved articles that were actually needed. Drops as top_k grows."""
    got = set(outputs.get("retrieved_ids", []))
    expected = set(reference_outputs["article_ids"])
    if not got or not expected:
        return {"key": "retrieval_precision", "score": None, "comment": "nothing to score"}
    return {"key": "retrieval_precision", "score": round(len(got & expected) / len(got), 3)}


def tool_selection(outputs: dict, reference_outputs: dict) -> dict:
    """Trajectory check: did the agent call every tool this question needs?"""
    used = set(outputs.get("tool_calls", []))
    missing = set(reference_outputs["expected_tools"]) - used
    return {
        "key": "tool_selection",
        "score": int(not missing),
        "comment": f"missing {sorted(missing)}" if missing else f"used {outputs.get('tool_calls', [])}",
    }


def tool_call_count(outputs: dict) -> dict:
    """Not pass/fail, just a number to watch: fewer calls means cheaper and faster."""
    return {"key": "tool_call_count", "score": len(outputs.get("tool_calls", []))}


# ---------- Summary evaluator (runs once over the whole experiment) ----------


def retrieval_f1(outputs: list[dict], reference_outputs: list[dict]) -> dict:
    """Micro-averaged retrieval F1 across all examples.

    F1 is not an average of per-row scores, which is why it has to be a summary
    evaluator: it receives lists covering every example in the experiment.
    """
    tp = fp = fn = 0
    for out, ref in zip(outputs, reference_outputs):
        got, want = set(out.get("retrieved_ids", [])), set(ref["article_ids"])
        tp, fp, fn = tp + len(got & want), fp + len(got - want), fn + len(want - got)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"key": "retrieval_f1", "score": round(f1, 3)}


ROW_EVALUATORS = [
    correctness,
    groundedness,
    semantic_similarity,
    retrieval_recall,
    retrieval_precision,
    tool_selection,
    tool_call_count,
]
SUMMARY_EVALUATORS = [retrieval_f1]
