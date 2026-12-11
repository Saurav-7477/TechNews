"""Run an evaluation experiment against the LangSmith dataset.

    uv run tech-news-eval                         # prompt v2, top_k 3
    uv run tech-news-eval --prompt v1 --top-k 1   # a second experiment to compare
    uv run tech-news-eval --dry-run 2             # score 2 examples locally, no LangSmith

Each run creates one experiment under the dataset "tech-news-qa" in LangSmith
(Datasets & Experiments). Select two experiments there to compare them row by row.
"""

import argparse
import inspect
from collections import defaultdict

from langsmith import Client, evaluate

from tech_news.agent import PROMPTS, run_agent
from tech_news.data import EVAL_EXAMPLES
from tech_news.evaluators import ROW_EVALUATORS, SUMMARY_EVALUATORS, retrieval_f1
from tech_news.llm import chat_model, embedding_model

DATASET_NAME = "tech-news-qa"


def _reference(example: dict) -> dict:
    return {k: example[k] for k in ("answer", "article_ids", "expected_tools")}


def ensure_dataset(client: Client) -> None:
    """Upload the examples once. Later edits are best made in the LangSmith UI,
    which versions the dataset; experiments record which version they ran on."""
    if client.has_dataset(dataset_name=DATASET_NAME):
        return
    dataset = client.create_dataset(DATASET_NAME, description="Q&A over the fictional tech-news corpus")
    client.create_examples(
        dataset_id=dataset.id,
        examples=[
            {
                "inputs": {"question": e["question"]},
                "reference_outputs": _reference(e),
                "metadata": {"category": e["category"]},
            }
            for e in EVAL_EXAMPLES
        ],
    )
    print(f"Created dataset '{DATASET_NAME}' with {len(EVAL_EXAMPLES)} examples.")


def _call(evaluator, inputs: dict, outputs: dict, reference_outputs: dict) -> dict:
    """Call an evaluator with just the arguments it declares (what LangSmith does too)."""
    available = {"inputs": inputs, "outputs": outputs, "reference_outputs": reference_outputs}
    return evaluator(**{name: available[name] for name in inspect.signature(evaluator).parameters})


def _print_scores(scores: dict[str, list[float]], outputs: list[dict], references: list[dict]) -> None:
    print(f"\n{'metric':<22}{'mean':>8}{'n':>5}")
    for key, values in sorted(scores.items()):
        print(f"{key:<22}{sum(values) / len(values):>8.3f}{len(values):>5}")
    f1 = retrieval_f1(outputs, references)
    print(f"{f1['key']:<22}{f1['score']:>8.3f}  (summary)")


def dry_run(n: int, prompt: str, top_k: int) -> None:
    scores: dict[str, list[float]] = defaultdict(list)
    outputs, references = [], []
    for e in EVAL_EXAMPLES[:n]:
        inputs, ref = {"question": e["question"]}, _reference(e)
        out = run_agent(e["question"], prompt_version=prompt, top_k=top_k)
        print(f"\nQ: {e['question']}\nA: {out['answer']}\n   tools={out['tool_calls']} retrieved={out['retrieved_ids']}")
        for evaluator in ROW_EVALUATORS:
            r = _call(evaluator, inputs, out, ref)
            print(f"   {r['key']:<20} {r['score']}  {r.get('comment', '')}")
            if r["score"] is not None:
                scores[r["key"]].append(float(r["score"]))
        outputs.append(out)
        references.append(ref)
    _print_scores(scores, outputs, references)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the tech-news agent with LangSmith.")
    parser.add_argument("--prompt", choices=sorted(PROMPTS), default="v2")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--repetitions", type=int, default=1, help="Run each example N times to see variance.")
    parser.add_argument("--dry-run", type=int, metavar="N", help="Score the first N examples locally only.")
    args = parser.parse_args()

    if args.dry_run:
        dry_run(args.dry_run, args.prompt, args.top_k)
        return

    client = Client()
    ensure_dataset(client)

    def target(inputs: dict) -> dict:
        return run_agent(inputs["question"], prompt_version=args.prompt, top_k=args.top_k)

    results = evaluate(
        target,
        data=DATASET_NAME,
        evaluators=ROW_EVALUATORS,
        summary_evaluators=SUMMARY_EVALUATORS,
        experiment_prefix=f"prompt-{args.prompt}-k{args.top_k}",
        description=f"Prompt {args.prompt}, top_k={args.top_k}",
        # Metadata becomes filterable/groupable columns in the experiments table.
        metadata={
            "prompt_version": args.prompt,
            "top_k": args.top_k,
            "chat_model": chat_model(),
            "embedding_model": embedding_model(),
        },
        num_repetitions=args.repetitions,
        max_concurrency=4,
        client=client,
    )

    scores: dict[str, list[float]] = defaultdict(list)
    outputs, references = [], []
    for row in results:
        outputs.append(row["run"].outputs or {})
        references.append(row["example"].outputs or {})
        for r in row["evaluation_results"]["results"]:
            if r.score is not None:
                scores[r.key].append(float(r.score))
    _print_scores(scores, outputs, references)
    print(f"\nExperiment: {results.experiment_name}\n{results.url or ''}")


if __name__ == "__main__":
    main()
