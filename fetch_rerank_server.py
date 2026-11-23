import os
import json
import requests
import trafilatura
from flashrank import Ranker, RerankRequest
from mcp.server.mcpserver import MCPServer

# Endpoint for the local one-search-mcp Streamable HTTP proxy
MCP_URL = os.getenv(
    "ONESEARCH_MCP_URL", "http://localhost:3000/mcp"
)

# Initialize MCPServer (MCP SDK v2)
mcp = MCPServer("FetchReranker")

# Load pre-baked FlashRank cross-encoder model from local cache
ranker = Ranker(
    model_name="ms-marco-MiniLM-L-12-v2",
    cache_dir="/opt/flashrank",
)

# NEW: Block binary/archive downloads before calling one_scrape
BLOCKED_EXTENSIONS = (
    ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst",
    ".zip", ".exe", ".msi", ".deb", ".rpm", ".pdf", ".iso"
)


# extracts the JSON payload tucked inside the SSE event wrapper and parses it into a Python dictionary.
def _parse_mcp_sse(resp: requests.Response) -> dict:
    """Extracts JSON payload from SSE event-stream or JSON."""
    text = resp.text.strip()
    ctype = resp.headers.get("Content-Type", "")
    if "text/event-stream" in ctype or text.startswith("event:"):
        for line in text.splitlines():  # find the data field where the JSON payload is located
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    return resp.json()


def _scrape_via_onesearch(url: str) -> str:
    """Calls one_scrape over MCP to render JS-heavy pages."""
    session = requests.Session()
    session.headers.update({
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    })

    # Step 1: Handshake with one-search-mcp to get a session ID
    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {
                "name": "fetch-reranker",
                "version": "1.0",
            },
        },
    }
    r_init = session.post(MCP_URL, json=init_payload, timeout=10)
    r_init.raise_for_status()

    sid = r_init.headers.get("mcp-session-id")
    if sid:
        session.headers.update({"mcp-session-id": sid})

    # Step 2: Invoke one_scrape with 'url' to get full raw HTML
    scrape_payload = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "one_scrape",
            "arguments": {"url": url, "formats": ["rawHtml"]},
        },
    }
    r_scrape = session.post(
        MCP_URL, json=scrape_payload, timeout=30
    )
    r_scrape.raise_for_status()

    data = _parse_mcp_sse(r_scrape)
    items = data.get("result", {}).get("content", [])
    return "\n".join(i.get("text", "") for i in items)


# this is the main or entry point of the script
# mcp.tool stores fetch in an internal lookup table,
# and wraps it so incoming HTTP/JSON requests automatically call it.
# disabling structured_output is better for raw markdown
# enabling structured_output is better for tabluar data from databases
@mcp.tool(structured_output=False)
# OLD:
# def fetch(url: str, query: str = "", top_k: int = 5) -> str:
#     """Scrapes via one_scrape, cleans HTML, and reranks."""
def fetch(url: str, query: str, top_k: int = 5) -> str:
    """PRIMARY WEB PAGE READER & RERANKER.
    Always use this `fetch` tool (and NEVER raw `one_scrape`) to read URLs returned by `one_search`.
    Fetches the webpage, strips HTML to clean Markdown, and uses FlashRank to return only the
    top relevant sections matching `query`.

    Args:
        url: The exact webpage URL from `one_search` (do not pass binary archives like .tar.gz or .zip).
        query: Required search keywords describing what facts, versions, or flags to extract from the page.
        top_k: Number of top-ranked sections to return (default 5; leave at 5 for best recall).
    """
    # NEW: Reject binary/archive URLs before scraping
    clean_url = url.split("?")[0].lower()
    if clean_url.endswith(BLOCKED_EXTENSIONS):
        return (
            f"Error: Refusing to scrape binary/archive file ({url}). "
            "Choose an HTML documentation or release page instead."
        )

    try:
        raw_html = _scrape_via_onesearch(url)
    except Exception as e:
        return f"Error calling one_scrape for {url}: {e}"

    if not raw_html:
        return f"Error: Empty HTML returned from {url}"

    # OLD:
    # clean_md = trafilatura.extract(
    #     raw_html, output_format="markdown", include_links=True
    # )
    clean_md = trafilatura.extract(
        raw_html,
        output_format="markdown",
        include_links=True,
        include_tables=True,
        favor_recall=True,
    )
    if not clean_md:
        return f"Error: No readable text found at {url}"

    if not query.strip():
        # OLD:
        # return clean_md[:15000]
        return f"Source URL: {url}\n\n{clean_md[:6000]}"

    # Group paragraphs under their Markdown headings into ~1,000-char sections
    # so FlashRank ranks complete instructions with context instead of isolated lines
    sections = []
    current = []
    current_len = 0

    for block in clean_md.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        if block.startswith("#") and current_len > 250:
            sections.append("\n\n".join(current))
            current = [block]
            current_len = len(block)
        else:
            current.append(block)
            current_len += len(block)
            if current_len >= 1000:
                sections.append("\n\n".join(current))
                current = []
                current_len = 0

    # OLD (was placed BEFORE flushing 'current' below, dropping the final page section):
    # passages = [
    #     {"id": i, "text": t} for i, t in enumerate(sections)
    # ]

    # Flush any remaining paragraphs left in 'current' after the loop ends
    # so the final section of the webpage is not dropped
    if current:
        sections.append("\n\n".join(current))

    # Safety fallback: if no sections were built, return raw clean Markdown
    # instead of passing an empty list to FlashRank
    if not sections:
        # OLD:
        # return clean_md[:15000]
        return f"Source URL: {url}\n\n{clean_md[:6000]}"

    # NEW: Build passages AFTER flushing 'current' so all sections are ranked
    passages = [
        {"id": i, "text": t} for i, t in enumerate(sections)
    ]

    # OLD:
    # results = ranker.rerank(
    #     RerankRequest(query=query, passages=passages)
    # )
    # top_chunks = [r["text"] for r in results[:top_k]]
    # return "\n\n---\n\n".join(top_chunks)

    # NEW: Enforce a minimum k=4 so top_k=1 cannot starve context, and always keep
    # sections[0] (top page/release header) alongside FlashRank's top matches
    effective_k = max(top_k, 4)
    results = ranker.rerank(
        RerankRequest(query=query, passages=passages)
    )
    top_chunks = [sections[0]]
    for r in results[:effective_k]:
        if r["text"] != sections[0]:
            top_chunks.append(r["text"])

    return f"Source URL: {url}\n\n" + "\n\n---\n\n".join(top_chunks)


# Pass host and port directly to run() in MCP SDK v2
if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=3001,
    )
