import json
from pathlib import Path

from taos.review.render import review_json, review_text
from tests.unit.review.seed import add_trade, open_trades


def _seeded(tmp_path: Path) -> dict[str, object]:
    conn = open_trades(tmp_path)
    add_trade(conn, opened_min=0, pnl="10", exit_price="110", stop="95", held_min=90)
    add_trade(conn, opened_min=200, pnl="-5", exit_price="95", stop="95",
              exit_role="protective_stop", exit_origin="guardian")  # fmt: skip
    add_trade(conn, opened_min=400, name="rsi-bounce", pnl="3", exit_price="103", stop=None)
    return review_json(conn, limit=50)


def test_json_has_no_floats_and_is_serializable(tmp_path: Path) -> None:
    data = _seeded(tmp_path)
    text = json.dumps(data)
    assert json.loads(text) == data

    def walk(v: object) -> None:
        assert not isinstance(v, float)
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        if isinstance(v, list):
            for x in v:
                walk(x)

    walk(data)


def test_json_shape(tmp_path: Path) -> None:
    data = _seeded(tmp_path)
    assert data["count"] == 3
    summary = data["summary"]
    assert isinstance(summary, dict)
    assert summary["wins"] == 2
    assert summary["losses"] == 1
    assert summary["total_pnl"] == "8"
    trades = data["trades"]
    assert isinstance(trades, list)
    assert [t["exit_reason"] for t in trades] == ["close_agent", "stop", "close_agent"]
    assert trades[0]["r_multiple"] is None  # tanpa stop
    assert trades[2]["r_multiple"] == "2"
    assert {r["name"] for r in data["by_strategy"]} == {"ema-trend", "rsi-bounce"}  # type: ignore[attr-defined]


def test_json_carries_nothing_but_codes_and_numbers(tmp_path: Path) -> None:
    keys = set(_seeded(tmp_path)["trades"][0])  # type: ignore[index]
    assert keys == {
        "id", "symbol", "strategy", "side", "qty", "entry_price", "exit_price", "stop",
        "opened_at", "closed_at", "hold_s", "pnl", "r_multiple", "exit_reason",
    }  # fmt: skip


def test_text_non_empty(tmp_path: Path) -> None:
    text = review_text(_seeded(tmp_path))
    assert "Tinjauan trade" in text
    assert "win rate 66.7%" in text
    assert "ema-trend" in text
    assert "rsi-bounce" in text
    assert "terburuk" in text
    assert "stop" in text
    assert "2R" in text or "2.0R" in text


def test_text_empty_state(tmp_path: Path) -> None:
    data = review_json(open_trades(tmp_path), limit=50)
    assert data["count"] == 0
    assert review_text(data) == "Belum ada trade tertutup di profil ini."


def test_text_is_bounded_for_telegram(tmp_path: Path) -> None:
    conn = open_trades(tmp_path)
    for i in range(40):
        add_trade(conn, opened_min=i * 100)
    assert len(review_text(review_json(conn, limit=50))) < 3500
