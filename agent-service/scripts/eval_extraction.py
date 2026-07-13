#!/usr/bin/env python3
"""Offline extraction eval against the real dataset (docs/PLAN.md Phase 11).

Best-effort, qualitative signal for prompt calibration - NOT a scored test
(docs/TEST_SDD.md section 5). Samples N conversations from
dataset/conversations.parquet, replays each lead's text turns through the
real extract_and_merge pipeline (app/extraction.py, using whatever LLM is
configured via LLM_API_KEY), and compares the final extracted idade /
veiculo_ano against the dataset's own ground-truth columns
(lead_idade_informada, veiculo_texto).

Requires the `eval` dependency group (pandas/pyarrow):
    uv run --group eval python3 scripts/eval_extraction.py --n 25
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from app.extraction import extract_and_merge
from app.llm_client import LlmClient
from app.models import LeadProfile

DATASET_PATH = Path(__file__).resolve().parent.parent.parent / "dataset" / "conversations.parquet"
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


def _ground_truth_year(veiculo_texto: str | None) -> int | None:
    if not veiculo_texto:
        return None
    m = _YEAR_RE.search(veiculo_texto)
    return int(m.group(1)) if m else None


async def _replay(llm: LlmClient, lead_turns: list[str]) -> LeadProfile:
    profile = LeadProfile()
    for turn in lead_turns:
        result = await extract_and_merge(llm, turn, profile)
        profile = result.profile
    return profile


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=25, help="number of conversations to sample")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    df = pd.read_parquet(DATASET_PATH)
    conv_ids = (
        df.drop_duplicates("conversation_id")["conversation_id"]
        .sample(n=min(args.n, df["conversation_id"].nunique()), random_state=args.seed)
        .tolist()
    )

    llm = LlmClient()
    if not llm.configured:
        print(
            "LLM_API_KEY not set - extraction will no-op for every turn (this is the "
            "documented graceful-degradation behavior, not a bug). Set LLM_API_KEY to "
            "get a real accuracy signal.\n",
            file=sys.stderr,
        )

    idade_total = idade_correct = idade_missing = 0
    ano_total = ano_correct = ano_missing = 0
    cep_extracted = plano_extracted = 0

    for conv_id in conv_ids:
        conv_rows = df[df.conversation_id == conv_id].sort_values("message_index")
        lead_turns = conv_rows[
            (conv_rows.sender_role == "lead") & (conv_rows.message_type == "text")
        ]["message_body"].tolist()
        if not lead_turns:
            continue

        idade_gt_series = conv_rows["lead_idade_informada"].dropna()
        idade_gt = int(idade_gt_series.iloc[0]) if not idade_gt_series.empty else None
        veiculo_texto = conv_rows["veiculo_texto"].dropna()
        ano_gt = _ground_truth_year(veiculo_texto.iloc[0] if not veiculo_texto.empty else None)

        profile = await _replay(llm, lead_turns)

        if idade_gt is not None:
            idade_total += 1
            if profile.idade is None:
                idade_missing += 1
            elif profile.idade == idade_gt:
                idade_correct += 1

        if ano_gt is not None:
            ano_total += 1
            if profile.veiculo_ano is None:
                ano_missing += 1
            elif profile.veiculo_ano == ano_gt:
                ano_correct += 1

        if profile.cep is not None:
            cep_extracted += 1
        if profile.plano_id is not None:
            plano_extracted += 1

    n = len(conv_ids)
    print(f"Sampled {n} conversations (seed={args.seed})\n")
    print(f"idade:       {idade_correct}/{idade_total} correct, {idade_missing}/{idade_total} not extracted")
    print(f"veiculo_ano: {ano_correct}/{ano_total} correct, {ano_missing}/{ano_total} not extracted")
    print(f"cep extracted in {cep_extracted}/{n} conversations (no ground truth column to compare against)")
    print(f"plano_id extracted in {plano_extracted}/{n} conversations (leads rarely name a plan themselves - see docs/PLAN.md Phase 0)")


if __name__ == "__main__":
    asyncio.run(main())
