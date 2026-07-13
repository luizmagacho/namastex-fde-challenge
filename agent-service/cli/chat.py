#!/usr/bin/env python3
"""CLI client for the AutoSeguro agent (docs/PLAN.md Phase 8).

There's no real WhatsApp Business account in a take-home (docs/SDD.md
section 2), so this is the interface used to actually drive a conversation
against agent-service's HTTP API - interactively, or scripted from a file of
lead turns to produce a reproducible transcript (used for docs/sample_run.md).

Usage:
    python cli/chat.py                                   # interactive
    python cli/chat.py --script turns.txt                # scripted
    python cli/chat.py --script turns.txt --markdown-out docs/sample_run.md
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx


def create_conversation(client: httpx.Client) -> str:
    resp = client.post("/conversations")
    resp.raise_for_status()
    return resp.json()["conversation_id"]


def send_message(client: httpx.Client, conversation_id: str, body: str) -> dict:
    resp = client.post(f"/conversations/{conversation_id}/messages", json={"body": body})
    resp.raise_for_status()
    return resp.json()


def get_events(client: httpx.Client, conversation_id: str) -> dict:
    resp = client.get(f"/conversations/{conversation_id}/events")
    resp.raise_for_status()
    return resp.json()


def run_scripted(client: httpx.Client, conversation_id: str, turns: list[str]) -> list[tuple[str, dict]]:
    transcript: list[tuple[str, dict]] = []
    for turn in turns:
        result = send_message(client, conversation_id, turn)
        transcript.append((turn, result))
        print(f"lead> {turn}")
        print(f"agent> {result['reply']}  [state={result['state']}]")
    return transcript


def run_interactive(client: httpx.Client, conversation_id: str) -> None:
    print(f"conversation_id={conversation_id} (Ctrl-D to quit)")
    while True:
        try:
            body = input("lead> ")
        except EOFError:
            print()
            break
        if not body.strip():
            continue
        result = send_message(client, conversation_id, body)
        print(f"agent> {result['reply']}  [state={result['state']}]")
        if result["state"] == "handed_off":
            print(f"(handed off: {result['handoff_reason']})")


def render_markdown(conversation_id: str, events: dict) -> str:
    lines = [f"# Sample run - `{conversation_id}`", ""]
    for ev in events["events"]:
        ts = ev["timestamp"]
        if ev["type"] == "message":
            who = "Lead" if ev["data"]["role"] == "lead" else "Agente"
            lines.append(f"**{who}** ({ts}): {ev['data']['body']}")
            lines.append("")
        elif ev["type"] == "quote_attempt":
            a = ev["data"]
            lines.append(
                f"> _quote_attempt #{a['attempt_number']}: http_status={a['http_status']} "
                f"outcome={a['outcome']} latency={a['latency_ms']:.0f}ms "
                f"{('error=' + a['error']) if a['error'] else ''}_"
            )
            lines.append("")
        elif ev["type"] == "decision":
            d = ev["data"]
            lines.append(f"> _decision: {d['type']}" + (f" ({d['reason']})_" if d["reason"] else "_"))
            lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-url", default="http://localhost:8100")
    parser.add_argument("--script", type=Path, help="file with one lead message per line")
    parser.add_argument("--markdown-out", type=Path, help="write the full events trace as markdown here")
    args = parser.parse_args()

    with httpx.Client(base_url=args.agent_url, timeout=30.0) as client:
        conversation_id = create_conversation(client)

        if args.script:
            turns = [
                line.strip()
                for line in args.script.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.strip().startswith("#")
            ]
            run_scripted(client, conversation_id, turns)
        else:
            run_interactive(client, conversation_id)

        if args.markdown_out:
            events = get_events(client, conversation_id)
            args.markdown_out.write_text(render_markdown(conversation_id, events), encoding="utf-8")
            print(f"\nwrote transcript to {args.markdown_out}")


if __name__ == "__main__":
    try:
        main()
    except httpx.ConnectError:
        print("Could not reach agent-service - is it running? (docker compose up)", file=sys.stderr)
        sys.exit(1)
