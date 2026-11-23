"""Charts without artifacts: chart.json → inline OpenUI card + static PNG (Telegram), no HTML page."""
import asyncio
import json
from pathlib import Path
from unittest import mock

import pytest

from backend.core.chart_image import build_svg, render_chart_png


def _chartjs(kind="bar"):
    return {"type": kind, "options": {"plugins": {"title": {"text": "Revenue ₹"}}},
            "data": {"labels": ["2023", "2024", "2025"],
                     "datasets": [{"label": "India", "data": [1.5, None, 4]}, {"label": "US", "data": [3, 4.25, "x"]}]}}


@pytest.mark.parametrize("kind", ["bar", "line", "pie", "doughnut", "radar"])
def test_png_for_every_kind(tmp_path, kind):
    out = render_chart_png(_chartjs(kind), tmp_path / "chart.png")
    assert out and out.is_file()
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_svg_escapes_text_and_handles_empty():
    cj = _chartjs()
    cj["data"]["labels"][0] = "<b>&"
    assert "&lt;b&gt;&amp;" in build_svg(cj)
    assert "No data" in build_svg({"type": "bar", "data": {"labels": [], "datasets": []}})


def test_render_failure_returns_none(tmp_path):
    with mock.patch("backend.core.chart_image.build_svg", side_effect=RuntimeError("boom")):
        assert render_chart_png(_chartjs(), tmp_path / "x.png") is None


def _fake_store(tmp_path):
    project = {"topic": "T", "slug": "t",
               "data_points": [{"label": "2023", "value": "1"}, {"label": "2024", "value": "3"}]}
    store = mock.MagicMock()
    store._get_by_topic.return_value = project
    store.get_figures_dir.return_value = tmp_path / "t" / "artifacts" / "figures"
    return store


def test_generate_chart_tool_returns_card_and_png_not_artifact(tmp_path):
    from backend.core import report_generator as rg
    from backend.functions import research_functions as rf
    with mock.patch.object(rg, "get_research_store", return_value=_fake_store(tmp_path)):
        out = json.loads(rf.generate_chart("T"))
    assert "artifact" not in out
    assert out["ui"]["lang"].startswith("root = Stack(") and "Chart(" in out["ui"]["lang"]
    png = Path(out["file_path"])
    assert png.name == "chart.png" and png.is_file()
    chart_dir = png.parent
    assert (chart_dir / "chart.json").is_file() and not (chart_dir / "index.html").exists()


def test_telegram_sends_chart_png_as_photo(tmp_path):
    from backend.telegram.sender import TelegramSender
    png = render_chart_png(_chartjs(), tmp_path / "chart.png")
    raw = json.dumps({"message": "Bar chart generated", "ui": {"lang": "root = Stack([])"}, "file_path": str(png)})
    bot = mock.AsyncMock()
    sender = TelegramSender(bot, chat_id=1, verbose_tools=False)
    asyncio.run(sender.send_json({"type": "tool_call", "name": "generate_chart", "result": "Bar chart generated",
                                  "ui": {"lang": "root = Stack([])"}, "raw_result": raw}))
    assert bot.send_photo.call_count == 1
    assert not bot.send_document.called
