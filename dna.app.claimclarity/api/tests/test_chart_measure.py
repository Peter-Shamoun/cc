import pytest

from analyzer.answer import AnalyzerAnswer
from analyzer.b1_commands import checked_chart_choice, checked_chart_choices
from analyzer.tools import ToolError
from api.mapping import answer_parts, chart_for, columns_for
from api.plot import to_vega_lite
from api.store import DownloadRegistry, Principal

NAMES = ["payment_month", "payer_name", "denial_rate"]
ROWS = [["2026-07-01", "Aetna", 0.1], ["2026-08-01", "Aetna", 0.2], ["2026-07-01", "Cigna", 0.3],
        ["2026-08-01", "Cigna", 0.25]]
TWO_MEASURES = ["payment_month", "paid_amount", "denial_rate"]
TWO_MEASURE_ROWS = [["2026-07-01", 1200.0, 0.1], ["2026-08-01", 1500.0, 0.2]]


def _parts(columns, rows, charts=()):
    answer = AnalyzerAnswer(kind="answer", text="x", sql="SELECT 1", rows=rows, columns=columns, charts=list(charts),
                            table={"title": "Result", "sql": "SELECT 1", "columns": columns, "rows": rows})
    return answer_parts(answer, Principal("labcorp", "u"), DownloadRegistry())


def test_no_chart_choice_means_no_chart():
    assert not [p for p in _parts(["carc_code", "claims"], [["CO", 12], ["PR", 3]]) if p["type"] == "chart"]
    assert not [p for p in _parts(NAMES, ROWS) if p["type"] == "chart"]


def test_the_chosen_chart_is_drawn_from_the_result_rows():
    choice = checked_chart_choice({"type": "line", "x": "payment_month", "y": "denial_rate", "series": "payer_name",
                                   "title": "Monthly denial rate"}, NAMES, ROWS)
    (chart,) = [p for p in _parts(NAMES, ROWS, [choice]) if p["type"] == "chart"]
    assert chart["plot"]["kind"] == "line" and chart["title"] == "Monthly denial rate"
    assert chart["plot"]["series"]["field"] == "payer_name" and chart["plot"]["y"]["format"] == "percent"
    assert [r["denial_rate"] for r in chart["plot"]["data"]] == [0.1, 0.2, 0.3, 0.25]


def test_two_measures_are_two_charts_over_the_same_table():
    choices = checked_chart_choices([{"type": "line", "x": "payment_month", "y": "paid_amount"},
                                     {"type": "line", "x": "payment_month", "y": "denial_rate"}],
                                    TWO_MEASURES, TWO_MEASURE_ROWS)
    parts = _parts(TWO_MEASURES, TWO_MEASURE_ROWS, choices)
    (table,) = [p for p in parts if p["type"] == "table"]
    charts = [p for p in parts if p["type"] == "chart"]
    assert [c["plot"]["y"]["field"] for c in charts] == ["paid_amount", "denial_rate"]
    assert all(c["tablePartId"] == table["id"] for c in charts)


def test_one_chart_object_is_a_list_of_one():
    assert checked_chart_choices({"type": "bar", "x": "payer_name", "y": "denial_rate"}, NAMES, ROWS) == \
        [{"type": "bar", "x": "payer_name", "y": "denial_rate"}]


@pytest.mark.parametrize("charts, message", [
    ([{"type": "line", "x": "payment_month", "y": "paid_amount"},
      {"type": "bar", "x": "payment_month", "y": "paid_amount"}], "different y columns"),
    ([{"type": "line", "x": "payment_month", "y": "paid_amount"},
      {"type": "line", "x": "payment_month", "y": "denial_rate"},
      {"type": "bar", "x": "payment_month", "y": "denial_rate"}], "at most 2 charts"),
    ([], "at most 2 charts"),
])
def test_more_than_two_charts_or_a_repeated_measure_is_an_error(charts, message):
    with pytest.raises(ToolError, match=message):
        checked_chart_choices(charts, TWO_MEASURES, TWO_MEASURE_ROWS)


@pytest.mark.parametrize("chart, message", [
    ({"type": "pie", "x": "payer_name", "y": "denial_rate"}, "type must be one of"),
    ({"type": "bar", "x": "payer", "y": "denial_rate"}, "not a column of the final SQL result"),
    ({"type": "bar", "x": "denial_rate", "y": "payer_name"}, "must be a numeric column"),
    ({"type": "bar", "x": "payer_name", "y": "payer_name"}, "must be different columns"),
    ({"type": "bar", "x": "payer_name"}, "needs x and y"),
    ({"type": "bar", "x": "payer_name", "y": "denial_rate", "color": "red"}, "unknown keys color"),
    ("line", "must be a JSON object"),
])
def test_an_invalid_chart_choice_is_an_error_the_model_sees(chart, message):
    with pytest.raises(ToolError, match=message):
        checked_chart_choice(chart, NAMES, ROWS)


def test_a_month_column_gets_month_ticks_not_daily_ones():
    choice = {"type": "line", "x": "payment_month", "y": "denial_rate"}
    rows = [["2026-07-01", "Aetna", 0.1], ["2026-08-01", "Aetna", 0.2]]
    plot = chart_for(choice, columns_for(NAMES, rows), rows)["plot"]
    assert plot["x"]["format"] == "month"
    x = to_vega_lite(plot)["encoding"]["x"]
    assert x["timeUnit"] == "yearmonth" and x["axis"]["format"] == "%b %Y"
    assert x["axis"]["values"] == [{"year": 2026, "month": 7, "date": 1, "utc": True},
                                   {"year": 2026, "month": 8, "date": 1, "utc": True}]


def test_day_one_dates_are_months_whatever_the_name_and_long_spans_tick_monthly():
    names = ["period_start", "claims"]
    rows = [[f"{2024 + i // 12}-{i % 12 + 1:02d}-01", i] for i in range(24)]
    plot = chart_for({"type": "line", "x": "period_start", "y": "claims"}, columns_for(names, rows), rows)["plot"]
    assert plot["x"]["format"] == "month"
    assert to_vega_lite(plot)["encoding"]["x"]["axis"]["tickCount"] == {"interval": "month", "step": 1}
    daily = [["2026-07-01", 1], ["2026-07-02", 2]]
    plot = chart_for({"type": "line", "x": "period_start", "y": "claims"}, columns_for(names, daily), daily)["plot"]
    assert "format" not in plot["x"] and "timeUnit" not in to_vega_lite(plot)["encoding"]["x"]
