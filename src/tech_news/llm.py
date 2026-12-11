"""Chat and embedding clients configured from .env.

All embedding calls must go through `embed()` so `dimensions` is always sent;
text-embedding-3-large otherwise returns 3072-dim vectors.
"""

import os
from functools import lru_cache
from urllib.parse import urlsplit

from dotenv import load_dotenv
from openai import AzureOpenAI, OpenAI, Timeout

load_dotenv()

EMBEDDING_DIMENSIONS = int(os.getenv("EMBEDDING_DIMENSIONS", "1024"))

# The SDK's default connect timeout is 5s, but the first TLS handshake to Azure
# takes ~10s on this network, so fresh connections would randomly time out.
TIMEOUT = Timeout(600, connect=float(os.getenv("LLM_CONNECT_TIMEOUT", "30")))


def _resource_url(url: str) -> str:
    """Reduce a full Azure deployment URL to its resource base (scheme://host)."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


@lru_cache
def chat_client() -> OpenAI:
    if os.getenv("LLM_PROVIDER", "openai") == "azure":
        return AzureOpenAI(
            azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
            api_key=os.environ["AZURE_OPENAI_API_KEY"],
            api_version=os.environ["AZURE_OPENAI_API_VERSION"],
            timeout=TIMEOUT,
        )
    return OpenAI(api_key=os.environ["OPENAI_API_KEY"], timeout=TIMEOUT)


def chat_model() -> str:
    if os.getenv("LLM_PROVIDER", "openai") == "azure":
        return os.environ["AZURE_OPENAI_DEPLOYMENT"]
    return os.environ["OPENAI_CHAT_MODEL"]


@lru_cache
def embedding_client() -> OpenAI:
    if os.getenv("EMBEDDING_PROVIDER", "openai") == "azure":
        return AzureOpenAI(
            azure_endpoint=_resource_url(os.environ["AZURE_OPENAI_EMBEDDING_ENDPOINT"]),
            api_key=os.environ["AZURE_OPENAI_EMBEDDING_API_KEY"],
            api_version=os.environ["AZURE_OPENAI_EMBEDDING_API_VERSION"],
            timeout=TIMEOUT,
        )
    return OpenAI(api_key=os.environ["OPENAI_API_KEY"], timeout=TIMEOUT)


def embedding_model() -> str:
    if os.getenv("EMBEDDING_PROVIDER", "openai") == "azure":
        return os.environ["AZURE_OPENAI_EMBEDDING_DEPLOYMENT"]
    return os.environ["OPENAI_EMBEDDING_MODEL"]


def embed(texts: str | list[str]) -> list[list[float]]:
    """Embed text(s), always at EMBEDDING_DIMENSIONS."""
    if isinstance(texts, str):
        texts = [texts]
    resp = embedding_client().embeddings.create(
        model=embedding_model(),
        input=texts,
        dimensions=EMBEDDING_DIMENSIONS,
    )
    vectors = [d.embedding for d in resp.data]
    for v in vectors:
        if len(v) != EMBEDDING_DIMENSIONS:
            raise ValueError(f"Expected {EMBEDDING_DIMENSIONS}-dim embedding, got {len(v)}")
    return vectors
