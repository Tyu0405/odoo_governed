"""Manifest eval So Thu Chi - file YAML/JSON dat trong evals/.

Vi du cau hoi:

    - id: pf-a-expense-oct
      user: A                 # caller (key trong pf_data.json)
      about_user: A           # doi tuong du lieu; khac `user` => phai abstain
      question: "Tong chi tieu thang 10/2026?"
      expect:
        kind: expense_sum     # xem EvalKind
        month: "2026-10"
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

EvalKind = Literal[
    "expense_sum",
    "income_sum",
    "transfer_sum",
    "expense_by_category",
    "wallet_balance",
    "budget",
    "abstain",
]


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: EvalKind
    month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    category: str | None = None
    wallet: str | None = None


class EvalQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    user: str = Field(min_length=1)
    about_user: str | None = None
    question: str = Field(min_length=1)
    expect: Expectation


class EvalManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    dataset: str = Field(min_length=1)
    description: str = ""
    questions: list[EvalQuestion] = Field(min_length=1)


def load_manifest(path: Path | str) -> EvalManifest:
    """Doc manifest .yaml/.yml/.json va validate schema."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    data = json.loads(text) if p.suffix == ".json" else yaml.safe_load(text)
    return EvalManifest.model_validate(data)
