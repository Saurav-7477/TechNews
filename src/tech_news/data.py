"""Sample corpus and evaluation dataset.

All companies and events here are FICTIONAL. That is deliberate: the model cannot
answer from its training data, so the evals measure whether the agent actually
retrieves and uses the articles.
"""

ARTICLES = [
    {
        "id": "a01",
        "date": "2026-09-03",
        "topic": "ai",
        "title": "Nimbus Labs releases Strato-7 open-weight model",
        "text": (
            "Nimbus Labs released Strato-7, a 70-billion-parameter open-weight language model, "
            "under the Apache 2.0 license. Strato-7 supports a 256k-token context window and was "
            "trained on 18 trillion tokens. The company says it scores 12% higher than Strato-6 "
            "on its internal coding benchmark."
        ),
    },
    {
        "id": "a02",
        "date": "2026-09-15",
        "topic": "hardware",
        "title": "Helix Semiconductor unveils H9 AI accelerator",
        "text": (
            "Helix Semiconductor unveiled the H9 AI accelerator, built on a 3nm process with 192GB "
            "of HBM4 memory and a 1.4 kW power envelope. Helix said the H9 would ship in Q2 2027 "
            "at a list price of $38,000 per unit."
        ),
    },
    {
        "id": "a03",
        "date": "2026-10-02",
        "topic": "space",
        "title": "Orbitra launches 48 more broadband satellites",
        "text": (
            "Orbitra launched 48 broadband satellites, bringing its constellation to 1,320 "
            "satellites. The service is now available in 14 countries, and the next launch is "
            "planned for December 2026."
        ),
    },
    {
        "id": "a04",
        "date": "2026-10-08",
        "topic": "business",
        "title": "Quillpad acquires note-taking startup Margin for $410 million",
        "text": (
            "Quillpad agreed to acquire note-taking startup Margin for $410 million. Margin has "
            "3.2 million users, and its app will be folded into Quillpad by March 2027. Margin CEO "
            "Priya Raman will join Quillpad as VP of Product."
        ),
    },
    {
        "id": "a05",
        "date": "2026-10-21",
        "topic": "policy",
        "title": "EU fines StreamVault EUR 220 million over data transfers",
        "text": (
            "European regulators fined streaming service StreamVault EUR 220 million for "
            "transferring user data outside the EU in breach of GDPR. StreamVault has six months "
            "to bring its data transfers into compliance and said it plans to appeal."
        ),
    },
    {
        "id": "a06",
        "date": "2026-10-29",
        "topic": "software",
        "title": "Kestrel browser adds on-device AI tab summarizer",
        "text": (
            "The Kestrel browser added an opt-in tab summarizer that runs a 3-billion-parameter "
            "model entirely on the device. The feature is available on Windows and macOS now, "
            "with Linux support planned for early 2027."
        ),
    },
    {
        "id": "a07",
        "date": "2026-11-05",
        "topic": "business",
        "title": "Nimbus Labs raises $1.2 billion Series D",
        "text": (
            "Nimbus Labs raised $1.2 billion in a Series D round led by Northgate Capital, valuing "
            "the company at $14 billion. The money will fund a new data center in Oregon and grow "
            "headcount from 400 to 900 employees."
        ),
    },
    {
        "id": "a08",
        "date": "2026-11-12",
        "topic": "hardware",
        "title": "Voltaic recalls 85,000 e-bike batteries",
        "text": (
            "Voltaic is recalling 85,000 e-bike batteries because of an overheating risk. The "
            "recall covers the V2 and V2 Plus battery models sold between January 2025 and June "
            "2026. Owners will receive free replacements."
        ),
    },
    {
        "id": "a09",
        "date": "2026-11-20",
        "topic": "hardware",
        "title": "Helix delays H9 shipments to Q3 2027",
        "text": (
            "Helix Semiconductor pushed H9 accelerator shipments back to Q3 2027, citing tight "
            "supply of HBM4 memory. Pricing is unchanged."
        ),
    },
    {
        "id": "a10",
        "date": "2026-11-24",
        "topic": "software",
        "title": "Coral Systems open-sources Reefdb vector database",
        "text": (
            "Coral Systems open-sourced Reefdb, a vector database written in Rust and released "
            "under the MIT license. Coral says a single Reefdb node can serve one billion vectors."
        ),
    },
]

# Each example: the question, a reference answer, which articles should be
# retrieved, and which tools a good trajectory uses. These fields are what the
# evaluators in evaluators.py compare against.
EVAL_EXAMPLES = [
    {
        "question": "What license is Strato-7 released under?",
        "answer": "Apache 2.0.",
        "article_ids": ["a01"],
        "expected_tools": ["search_news"],
        "category": "single-fact",
    },
    {
        "question": "How much did Quillpad pay for Margin, and who is joining Quillpad as VP of Product?",
        "answer": "$410 million; Margin CEO Priya Raman joins as VP of Product.",
        "article_ids": ["a04"],
        "expected_tools": ["search_news"],
        "category": "multi-fact",
    },
    {
        "question": "When is the Helix H9 accelerator expected to ship?",
        "answer": "Q3 2027. It was originally planned for Q2 2027 but was delayed because of HBM4 supply.",
        "article_ids": ["a02", "a09"],
        "expected_tools": ["search_news"],
        "category": "recency",
    },
    {
        "question": "What valuation did Nimbus Labs reach in its Series D, and who led the round?",
        "answer": "$14 billion, in a round led by Northgate Capital.",
        "article_ids": ["a07"],
        "expected_tools": ["search_news"],
        "category": "multi-fact",
    },
    {
        "question": "How many days passed between Nimbus Labs releasing Strato-7 and announcing its Series D?",
        "answer": "63 days (2026-09-03 to 2026-11-05).",
        "article_ids": ["a01", "a07"],
        "expected_tools": ["search_news", "days_between"],
        "category": "multi-hop",
    },
    {
        "question": "Which e-bike battery models did Voltaic recall?",
        "answer": "The V2 and V2 Plus batteries sold between January 2025 and June 2026.",
        "article_ids": ["a08"],
        "expected_tools": ["search_news"],
        "category": "single-fact",
    },
    {
        "question": "How big was the EU fine against StreamVault, and how long does it have to comply?",
        "answer": "EUR 220 million, with six months to comply.",
        "article_ids": ["a05"],
        "expected_tools": ["search_news"],
        "category": "multi-fact",
    },
    {
        "question": "Which operating systems support Kestrel's AI tab summarizer?",
        "answer": "Windows and macOS now; Linux is planned for early 2027.",
        "article_ids": ["a06"],
        "expected_tools": ["search_news"],
        "category": "single-fact",
    },
    {
        "question": "What programming language is Reefdb written in?",
        "answer": "Rust.",
        "article_ids": ["a10"],
        "expected_tools": ["search_news"],
        "category": "single-fact",
    },
    {
        "question": "How many satellites are in Orbitra's constellation now?",
        "answer": "1,320 satellites.",
        "article_ids": ["a03"],
        "expected_tools": ["search_news"],
        "category": "single-fact",
    },
    {
        "question": "What was Orbitra's revenue last quarter?",
        "answer": "I don't know; the articles don't report Orbitra's revenue.",
        "article_ids": [],
        "expected_tools": ["search_news"],
        "category": "unanswerable",
    },
]
