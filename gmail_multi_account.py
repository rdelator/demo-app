"""
Claude-in-Claude: Multi-account Gmail access via Anthropic API + MCP connector.

Pattern
-------
An outer orchestrator (Level 1 Claude) receives a high-level task.  It calls a
custom Python tool — query_gmail_account — once per configured Gmail account.
Each invocation spawns an inner Claude API call (Level 2) with its own
mcp_servers entry carrying that account's OAuth token.  Anthropic's servers
connect to the Gmail MCP server using that token, execute all needed Gmail tool
calls server-side, and return the final answer.  The outer Claude then
aggregates every account's answer into one response.

Key API surface
---------------
  client.beta.messages.create(
      model="claude-opus-4-8",
      mcp_servers=[{
          "type": "url",
          "url": GMAIL_MCP_SERVER_URL,        # same server for every account
          "name": "gmail",
          "authorization_token": oauth_token, # different per account ← the magic
      }],
      tools=[{"type": "mcp_toolset", "mcp_server_name": "gmail"}],
      betas=["mcp-client-2025-11-20"],
      ...
  )

Beta header required: mcp-client-2025-11-20
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from typing import Any

import anthropic
from anthropic import beta_tool


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

GMAIL_MCP_SERVER_URL = os.environ.get(
    "GMAIL_MCP_SERVER_URL",
    "https://gmail-mcp.example.com/sse",  # replace with your deployed Gmail MCP server
)

MODEL = "claude-opus-4-8"

# Maximum MCP tool-call rounds per inner Claude call before we stop looping.
MAX_CONTINUATION_ROUNDS = 5


@dataclass
class GmailAccount:
    """One Gmail account with its OAuth2 access token."""
    email: str
    oauth_token: str
    label: str = ""          # optional human-readable label
    extra: dict = field(default_factory=dict)   # pass-through metadata

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.email


# ---------------------------------------------------------------------------
# Level-2: inner Claude for a single Gmail account
# ---------------------------------------------------------------------------

def query_single_account_sync(
    account: GmailAccount,
    query: str,
    *,
    gmail_mcp_url: str = GMAIL_MCP_SERVER_URL,
    max_tokens: int = 4096,
) -> dict[str, Any]:
    """
    Synchronous: call Claude API once with this account's OAuth token.

    Returns {"account": ..., "email": ..., "answer": ..., "error": None}
    """
    client = anthropic.Anthropic()

    messages: list[dict] = [{"role": "user", "content": query}]
    final_text = ""
    error = None

    try:
        for _ in range(MAX_CONTINUATION_ROUNDS):
            response = client.beta.messages.create(
                model=MODEL,
                max_tokens=max_tokens,
                thinking={"type": "adaptive"},
                messages=messages,
                # ── The core of multi-account: different token per call ──
                mcp_servers=[{
                    "type": "url",
                    "url": gmail_mcp_url,
                    "name": "gmail",
                    "authorization_token": account.oauth_token,
                }],
                tools=[{
                    "type": "mcp_toolset",
                    "mcp_server_name": "gmail",
                }],
                betas=["mcp-client-2025-11-20"],
            )

            # Collect text blocks from this response turn
            for block in response.content:
                if block.type == "text":
                    final_text += block.text

            if response.stop_reason == "end_turn":
                break

            if response.stop_reason == "pause_turn":
                # Server-side loop hit its iteration cap; continue from here.
                messages = [
                    {"role": "user", "content": query},
                    {"role": "assistant", "content": response.content},
                ]
                continue

            # Any other stop reason (max_tokens, refusal, …) → stop.
            break

    except anthropic.APIError as exc:
        error = str(exc)

    return {
        "account": account.label,
        "email": account.email,
        "answer": final_text,
        "error": error,
    }


async def query_single_account_async(
    account: GmailAccount,
    query: str,
    *,
    gmail_mcp_url: str = GMAIL_MCP_SERVER_URL,
    max_tokens: int = 4096,
) -> dict[str, Any]:
    """Async wrapper: runs the blocking SDK call in a thread pool."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        None,
        lambda: query_single_account_sync(
            account, query, gmail_mcp_url=gmail_mcp_url, max_tokens=max_tokens
        ),
    )


# ---------------------------------------------------------------------------
# Level-1: orchestrator Claude (true Claude-in-Claude)
# ---------------------------------------------------------------------------

def build_orchestrator_tools(
    accounts: list[GmailAccount],
    *,
    gmail_mcp_url: str = GMAIL_MCP_SERVER_URL,
) -> list:
    """
    Return a list of @beta_tool-decorated functions, one per account.

    Each tool is a closure over that account so the orchestrator Claude
    can call "query_gmail_{safe_email}(query)" and get back that account's
    answer without knowing anything about OAuth tokens.
    """
    tools = []

    for account in accounts:
        safe_name = account.email.replace("@", "_at_").replace(".", "_")
        tool_name = f"query_gmail_{safe_name}"

        def make_tool(acc: GmailAccount) -> Any:
            @beta_tool(name=tool_name)
            def _query(query: str) -> str:
                """
                Search or read emails for a specific Gmail account.

                Args:
                    query: What to search for or what to retrieve from this inbox.
                """
                result = query_single_account_sync(
                    acc, query, gmail_mcp_url=gmail_mcp_url
                )
                if result["error"]:
                    return f"Error accessing {acc.email}: {result['error']}"
                return result["answer"] or "(no results)"

            return _query

        tools.append(make_tool(account))

    return tools


def orchestrate_with_claude(
    accounts: list[GmailAccount],
    task: str,
    *,
    gmail_mcp_url: str = GMAIL_MCP_SERVER_URL,
    max_tokens: int = 8192,
) -> str:
    """
    True Claude-in-Claude orchestration.

    Level 1 Claude decides which accounts to query and how to phrase each
    sub-query.  It calls per-account tools that each spin up a Level 2 Claude
    connected to that account's Gmail MCP session.  Level 1 then synthesises
    all results.
    """
    client = anthropic.Anthropic()
    per_account_tools = build_orchestrator_tools(accounts, gmail_mcp_url=gmail_mcp_url)

    account_list = "\n".join(f"  • {a.label} ({a.email})" for a in accounts)
    system = (
        "You are a multi-account Gmail assistant.  You have access to several "
        "Gmail inboxes through individual tools, one per account.  When the user "
        "gives you a task, decide which accounts to query, call the relevant tool(s) "
        "— potentially in parallel — and synthesise the results into a single, "
        "well-structured reply.\n\n"
        f"Available accounts:\n{account_list}"
    )

    runner = client.beta.messages.tool_runner(
        model=MODEL,
        max_tokens=max_tokens,
        thinking={"type": "adaptive"},
        system=system,
        messages=[{"role": "user", "content": task}],
        tools=per_account_tools,
    )

    final_text = ""
    for message in runner:
        for block in message.content:
            if block.type == "text":
                final_text += block.text

    return final_text


# ---------------------------------------------------------------------------
# Parallel (simpler) alternative: no outer Claude, just gather results
# ---------------------------------------------------------------------------

async def query_all_accounts_parallel(
    accounts: list[GmailAccount],
    query: str,
    *,
    gmail_mcp_url: str = GMAIL_MCP_SERVER_URL,
) -> list[dict[str, Any]]:
    """
    Fire one inner Claude per account in parallel (no outer orchestrator).
    Returns a list of per-account result dicts.
    """
    tasks = [
        query_single_account_async(account, query, gmail_mcp_url=gmail_mcp_url)
        for account in accounts
    ]
    return await asyncio.gather(*tasks)


def query_all_accounts(
    accounts: list[GmailAccount],
    query: str,
    *,
    gmail_mcp_url: str = GMAIL_MCP_SERVER_URL,
) -> list[dict[str, Any]]:
    """Synchronous entry point for the parallel pattern."""
    return asyncio.run(
        query_all_accounts_parallel(accounts, query, gmail_mcp_url=gmail_mcp_url)
    )


# ---------------------------------------------------------------------------
# Demo / CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    # Load accounts from GMAIL_ACCOUNTS env var (JSON array) or use stubs.
    raw = os.environ.get("GMAIL_ACCOUNTS", "")
    if raw:
        raw_accounts = json.loads(raw)
        demo_accounts = [
            GmailAccount(
                email=a["email"],
                oauth_token=a["oauth_token"],
                label=a.get("label", a["email"]),
            )
            for a in raw_accounts
        ]
    else:
        print(
            "No GMAIL_ACCOUNTS env var set — using stub accounts (will fail without "
            "real tokens and a real GMAIL_MCP_SERVER_URL).\n"
            "Set GMAIL_ACCOUNTS='[{\"email\":\"...\",\"oauth_token\":\"ya29...\"}]'\n"
        )
        demo_accounts = [
            GmailAccount("work@example.com", "stub-token-work", "Work"),
            GmailAccount("personal@gmail.com", "stub-token-personal", "Personal"),
        ]

    query = " ".join(sys.argv[1:]) or "Summarise the 3 most recent unread emails."
    mode = os.environ.get("MODE", "orchestrate")  # "orchestrate" | "parallel"

    if mode == "parallel":
        print(f"=== Parallel mode — querying {len(demo_accounts)} accounts ===\n")
        results = query_all_accounts(demo_accounts, query)
        for r in results:
            print(f"── {r['account']} ({r['email']}) ──")
            if r["error"]:
                print(f"  ERROR: {r['error']}")
            else:
                print(f"  {r['answer']}")
            print()
    else:
        print(f"=== Orchestrator mode — task: {query!r} ===\n")
        answer = orchestrate_with_claude(demo_accounts, query)
        print(answer)
