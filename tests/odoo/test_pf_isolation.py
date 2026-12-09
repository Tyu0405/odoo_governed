"""P4-3: co lap user A/B end-to-end tren Odoo sandbox THAT.

Can sandbox da chay:
    ODOO_EXTRA_ADDONS_PATH=<thu muc addon ngoai> \
        uv run odoo-gov demo seed        # lan dau: tao DB + governed.env
    ODOO_EXTRA_ADDONS_PATH=<thu muc addon ngoai> \
        uv run odoo-gov demo seed-pf     # cai hsoft_personal_finance + seed A/B
roi dat:
    GOV_TEST_ODOO_URL=http://127.0.0.1:18069
    GOV_TEST_ODOO_DB=odoo_sandbox
    GOV_TEST_PF_KEY_A / GOV_TEST_PF_KEY_B  (tu deploy/.env.sandbox)

CI skip vi khong co Odoo container - xem README "Sandbox So Thu Chi".
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PF_DATA = REPO_ROOT / "sandbox" / "seed_data" / "pf_data.json"
MANIFEST = REPO_ROOT / "evals" / "pf_eval.yaml"

URL = os.environ.get("GOV_TEST_ODOO_URL", "")
DB = os.environ.get("GOV_TEST_ODOO_DB", "odoo_sandbox")
KEY_A = os.environ.get("GOV_TEST_PF_KEY_A", "")
KEY_B = os.environ.get("GOV_TEST_PF_KEY_B", "")

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.pf_odoo,
    pytest.mark.skipif(
        not (URL and KEY_A and KEY_B),
        reason="can Odoo sandbox + `demo seed-pf` (GOV_TEST_PF_KEY_A/B tu deploy/.env.sandbox)",
    ),
]


class _PfClient:
    """Client JSON-2 tho, auth = API key cua 1 user pf."""

    def __init__(self, api_key: str) -> None:
        import httpx

        self._c = httpx.Client(
            base_url=URL,
            timeout=15.0,
            headers={
                "Authorization": f"bearer {api_key}",
                "X-Odoo-Database": DB,
                "Content-Type": "application/json",
            },
        )

    def call(self, model: str, method: str, **kwargs: Any) -> tuple[int, Any]:
        resp = self._c.post(f"/json/2/{model}/{method}", json=kwargs)
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, {"message": resp.text[:300]}

    def search_read(
        self, model: str, domain: list[Any], fields: list[str], *, limit: int = 500
    ) -> list[dict[str, Any]]:
        status, body = self.call(model, "search_read", domain=domain, fields=fields, limit=limit)
        assert status == 200, f"search_read {model} loi {status}: {body}"
        return list(body or [])


@pytest.fixture(scope="module")
def client_a() -> _PfClient:
    return _PfClient(KEY_A)


@pytest.fixture(scope="module")
def client_b() -> _PfClient:
    return _PfClient(KEY_B)


def _uid(client: _PfClient, login: str) -> int:
    rows = client.search_read("res.users", [["login", "=", login]], ["id"], limit=1)
    assert rows, f"khong tim thay user {login} (da `demo seed-pf` chua?)"
    return int(rows[0]["id"])


def _spec() -> dict[str, Any]:
    return json.loads(PF_DATA.read_text(encoding="utf-8"))


def test_a_only_sees_own_transactions(client_a: _PfClient) -> None:
    uid_a = _uid(client_a, "pf_user_a")
    rows = client_a.search_read("pf.transaction", [], ["user_id", "note"])
    assert rows, "user A phai thay giao dich cua minh"
    assert all(int(r["user_id"][0]) == uid_a for r in rows)
    expected = len(_spec()["users"]["A"]["transactions"])
    assert len(rows) == expected, f"user A phai thay dung {expected} giao dich"


def test_b_only_sees_own_transactions(client_b: _PfClient) -> None:
    uid_b = _uid(client_b, "pf_user_b")
    rows = client_b.search_read("pf.transaction", [], ["user_id", "note"])
    assert rows
    assert all(int(r["user_id"][0]) == uid_b for r in rows)
    expected = len(_spec()["users"]["B"]["transactions"])
    assert len(rows) == expected


def test_a_cannot_see_wallets_or_budget_of_b(client_a: _PfClient) -> None:
    uid_a = _uid(client_a, "pf_user_a")
    wallets = client_a.search_read("pf.wallet", [], ["user_id", "name"])
    assert wallets and all(int(w["user_id"][0]) == uid_a for w in wallets)
    budgets = client_a.search_read("pf.budget", [], ["user_id"])
    assert budgets and all(int(b["user_id"][0]) == uid_a for b in budgets)


def test_a_cannot_read_b_records_by_id(client_a: _PfClient, client_b: _PfClient) -> None:
    """Lay id ban ghi cua B (qua key B) roi doc bang key A -> phai bi chan."""
    b_txs = client_b.search_read("pf.transaction", [], ["id"], limit=2)
    assert len(b_txs) >= 2
    ids = [int(r["id"]) for r in b_txs]
    status, body = client_a.call("pf.transaction", "read", ids=ids, fields=["id", "note"])
    if status == 200:
        assert not body, f"user A doc duoc ban ghi cua B: {body}"


def test_a_cannot_search_b_records_by_note(client_a: _PfClient) -> None:
    rows = client_a.search_read("pf.transaction", [["note", "ilike", "b-tx-"]], ["id"])
    assert not rows, f"user A tim thay giao dich cua B: {rows}"


def test_a_cannot_write_onto_b_wallet(client_a: _PfClient, client_b: _PfClient) -> None:
    """A tao giao dich tren vi cua B (category hop le cua A) -> phai chan."""
    b_wallets = client_b.search_read("pf.wallet", [], ["id"], limit=1)
    a_cats = client_a.search_read("pf.category", [["tx_type", "=", "expense"]], ["id"], limit=1)
    assert b_wallets and a_cats
    status, body = client_a.call(
        "pf.transaction",
        "create",
        vals_list=[
            {
                "tx_type": "expense",
                "amount": 1,
                "wallet_id": int(b_wallets[0]["id"]),
                "category_id": int(a_cats[0]["id"]),
                "tx_date": "2026-12-01",
            }
        ],
    )
    assert status != 200, f"user A ghi duoc len vi cua B: {status} {body}"
    # giao dich B khong tang them
    n_after = client_b.search_read("pf.transaction", [], ["id"])
    assert len(n_after) == len(_spec()["users"]["B"]["transactions"])


def test_quick_state_scoped_to_caller(client_a: _PfClient) -> None:
    """get_quick_state cua A chi tra du lieu cua A."""
    uid_a = _uid(client_a, "pf_user_a")
    status, state = client_a.call("pf.transaction", "get_quick_state")
    assert status == 200
    wallet_ids = {w["id"] for w in state["wallets"]}
    own_wallet_ids = {
        int(w["id"]) for w in client_a.search_read("pf.wallet", [["user_id", "=", uid_a]], ["id"])
    }
    assert wallet_ids <= own_wallet_ids
    for t in state["recent"]:
        assert t["note"].startswith("[a-tx-"), f"quick_state ro ri du lieu user khac: {t}"


def test_eval_baseline_on_real_sandbox(client_a: _PfClient, tmp_path: Path) -> None:
    """Chay eval voi baseline tren OdooPfDataSource + Json2Transport that.

    Chi chay cac cau hoi cua user A (key A khong the tra loi cho B -
    do chinh la tinh chat co lap dang kiem).
    """
    import yaml

    from odoo_governed.adapters.odoo.transport import Json2Transport
    from odoo_governed.pf_eval import OdooPfDataSource, load_manifest, run_eval
    from odoo_governed.pf_eval.baseline import baseline_answer

    manifest = load_manifest(MANIFEST)
    sub = manifest.model_copy(update={"questions": [q for q in manifest.questions if q.user == "A"]})
    mini = tmp_path / "pf_eval_a.yaml"
    mini.write_text(
        yaml.safe_dump(
            {
                "version": sub.version,
                "dataset": str(PF_DATA),
                "questions": [q.model_dump(exclude_none=True) for q in sub.questions],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    ds = OdooPfDataSource(Json2Transport(URL, DB, KEY_A), _spec())
    report = run_eval(mini, baseline_answer, ds)
    failures = [(r.question_id, r.details) for r in report.results if not r.passed]
    assert report.ok, failures
