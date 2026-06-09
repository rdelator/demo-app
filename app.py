import time
import threading
import os
import json
from flask import Flask, jsonify, render_template, request

from gmail_multi_account import (
    GmailAccount,
    orchestrate_with_claude,
    query_all_accounts,
    GMAIL_MCP_SERVER_URL,
)

app = Flask(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_accounts() -> list[GmailAccount]:
    """
    Load Gmail accounts from the GMAIL_ACCOUNTS environment variable.

    Expected format (JSON array):
      [
        {"email": "work@example.com", "oauth_token": "ya29...", "label": "Work"},
        {"email": "personal@gmail.com", "oauth_token": "ya29..."}
      ]
    """
    raw = os.environ.get("GMAIL_ACCOUNTS", "")
    if not raw:
        return []
    try:
        items = json.loads(raw)
        return [
            GmailAccount(
                email=a["email"],
                oauth_token=a["oauth_token"],
                label=a.get("label", a["email"]),
            )
            for a in items
        ]
    except Exception:
        return []


def _gmail_mcp_url() -> str:
    return os.environ.get("GMAIL_MCP_SERVER_URL", GMAIL_MCP_SERVER_URL)


# ---------------------------------------------------------------------------
# Original routes
# ---------------------------------------------------------------------------

@app.route("/")
def home():
    return render_template("index.html")


@app.route("/api")
def api():
    return jsonify(message="Hello World from the API!")


@app.route("/load")
def load():
    def burn():
        end = time.time() + 30  # Load duration in seconds
        while time.time() < end:
            x = 0
            for i in range(10**6):
                x += i ** 2  # Tight CPU-bound loop

    num_threads = os.cpu_count() or 4  # Use number of available CPU cores
    threads = []

    for _ in range(num_threads):
        t = threading.Thread(target=burn)
        t.start()
        threads.append(t)

    for t in threads:
        t.join()

    return f"🔥 Heavy load generated on {num_threads} threads for 30s."


# ---------------------------------------------------------------------------
# Gmail multi-account routes
# ---------------------------------------------------------------------------

@app.route("/gmail")
def gmail_ui():
    """Serve the multi-account Gmail UI."""
    return render_template("gmail.html")


@app.route("/api/gmail/accounts")
def gmail_accounts():
    """List configured Gmail accounts (emails only, no tokens)."""
    accounts = _load_accounts()
    return jsonify({
        "accounts": [{"email": a.email, "label": a.label} for a in accounts],
        "mcp_server_url": _gmail_mcp_url(),
        "configured": len(accounts) > 0,
    })


@app.route("/api/gmail/query", methods=["POST"])
def gmail_query():
    """
    Run a query across all configured Gmail accounts.

    Body (JSON):
      {
        "query": "Find emails about invoices this month",
        "mode": "orchestrate"   // or "parallel"
      }

    mode="orchestrate"  → outer Claude decides what to ask each account
    mode="parallel"     → same raw query sent to every account in parallel
    """
    body = request.get_json(force=True) or {}
    query = (body.get("query") or "").strip()
    mode = body.get("mode", "orchestrate")

    if not query:
        return jsonify({"error": "query is required"}), 400

    accounts = _load_accounts()
    if not accounts:
        return jsonify({
            "error": (
                "No Gmail accounts configured. "
                "Set the GMAIL_ACCOUNTS environment variable."
            )
        }), 503

    mcp_url = _gmail_mcp_url()

    try:
        if mode == "parallel":
            results = query_all_accounts(accounts, query, gmail_mcp_url=mcp_url)
            return jsonify({"mode": "parallel", "results": results})
        else:
            answer = orchestrate_with_claude(accounts, query, gmail_mcp_url=mcp_url)
            return jsonify({"mode": "orchestrate", "answer": answer})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/gmail/demo")
def gmail_demo():
    """
    Return a code walkthrough explaining how the Claude-in-Claude pattern
    works — useful for the UI's explainer panel.
    """
    snippet = """
# Claude-in-Claude: Multi-account Gmail via Anthropic API + MCP

# 1. Same Gmail MCP server URL for every account
GMAIL_MCP_URL = "https://your-gmail-mcp-server.example.com/sse"

# 2. Each account has its own OAuth2 token
accounts = [
    GmailAccount("work@example.com",     oauth_token="ya29.work_token..."),
    GmailAccount("personal@gmail.com",   oauth_token="ya29.personal_token..."),
    GmailAccount("newsletter@gmail.com", oauth_token="ya29.newsletter_token..."),
]

# 3. Inner Claude: one API call per account, different token each time
def query_single_account(account, query):
    client = anthropic.Anthropic()
    response = client.beta.messages.create(
        model="claude-opus-4-8",
        max_tokens=4096,
        thinking={"type": "adaptive"},
        messages=[{"role": "user", "content": query}],
        # ── Per-account MCP auth ──────────────────────────────────────────
        mcp_servers=[{
            "type": "url",
            "url": GMAIL_MCP_URL,
            "name": "gmail",
            "authorization_token": account.oauth_token,  # ← different each time
        }],
        tools=[{"type": "mcp_toolset", "mcp_server_name": "gmail"}],
        betas=["mcp-client-2025-11-20"],
        # ─────────────────────────────────────────────────────────────────
    )
    return response

# 4. Outer Claude (orchestrate mode): decides WHAT to ask each account
def outer_claude_orchestrates(accounts, task):
    # Per-account Python tools wrap the inner Claude calls
    @beta_tool(name="query_gmail_work")
    def query_work(query: str) -> str:
        return query_single_account(accounts[0], query).content[0].text

    @beta_tool(name="query_gmail_personal")
    def query_personal(query: str) -> str:
        return query_single_account(accounts[1], query).content[0].text

    # Level-1 Claude calls these tools, spawning Level-2 Claudes per account
    runner = client.beta.messages.tool_runner(
        model="claude-opus-4-8",
        tools=[query_work, query_personal],
        messages=[{"role": "user", "content": task}],
        ...
    )
    return "".join(b.text for msg in runner for b in msg.content if b.type == "text")

# 5. Parallel mode: same query to all accounts simultaneously
import asyncio

async def parallel_query(accounts, query):
    results = await asyncio.gather(*[
        query_single_account_async(acc, query) for acc in accounts
    ])
    return results
""".strip()

    return jsonify({
        "pattern": "Claude-in-Claude with per-account MCP tokens",
        "beta_header": "mcp-client-2025-11-20",
        "key_parameter": "authorization_token in mcp_servers[]",
        "snippet": snippet,
    })


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
