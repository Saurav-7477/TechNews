from tech_news.llm import EMBEDDING_DIMENSIONS, chat_client, chat_model, embed


def test_embedding_dimensions():
    vectors = embed(["hello", "world"])
    assert len(vectors) == 2
    assert all(len(v) == EMBEDDING_DIMENSIONS == 1024 for v in vectors)


def test_chat():
    resp = chat_client().chat.completions.create(
        model=chat_model(),
        messages=[{"role": "user", "content": "Reply with just: pong"}],
        max_completion_tokens=200,
    )
    assert resp.choices[0].message.content
