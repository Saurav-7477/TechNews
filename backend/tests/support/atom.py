"""Build small arXiv API (Atom) responses for tests."""

from xml.sax.saxutils import escape


def atom_entry(arxiv_id: str, version: int = 1, category: str = "cs.LG") -> str:
    return f"""<entry>
    <id>http://arxiv.org/abs/{arxiv_id}v{version}</id>
    <title>Paper {escape(arxiv_id)}</title>
    <updated>2026-11-0{min(version, 9)}T10:00:00Z</updated>
    <published>2026-11-01T10:00:00Z</published>
    <summary>Abstract of {escape(arxiv_id)}.</summary>
    <author><name>Author of {escape(arxiv_id)}</name></author>
    <category term="{category}" scheme="http://arxiv.org/schemas/atom"/>
    <arxiv:primary_category term="{category}"/>
  </entry>"""


def atom_page(entries: list[str], total: int) -> bytes:
    return f"""<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">
  <opensearch:totalResults>{total}</opensearch:totalResults>
  {"".join(entries)}
</feed>""".encode()
