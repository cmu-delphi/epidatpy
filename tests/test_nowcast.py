"""Offline tests for the nowcast endpoints, with the HTTP layer stubbed."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pandas import DataFrame, Timestamp

from epidatpy import EpiDataContext, _call

_SIGNAL = "confirmed_admissions_flu_ew"
_CSV_HEADER = "artifact_id,nowcaster,report_time,reference_time,horizon,geo_type,geo_value,signal,output_type,output_type_id,value"


def _fake_response(text: str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.text = text
    resp.json.return_value = json.loads(text) if text.startswith("[") else None
    return resp


def test_artifact_id_list_is_comma_joined() -> None:
    call = EpiDataContext().epidata_nowcast_archive(
        "nhsn", _SIGNAL, artifact_id=["cd8f21f0af76fe06", "0123456789abcdef"]
    )
    assert call.request_arguments()[1]["artifact_id"] == "cd8f21f0af76fe06,0123456789abcdef"


def test_snapshot_request_params() -> None:
    call = EpiDataContext().epidata_nowcast_snapshot(
        "nhsn", _SIGNAL, geo_type="state", geo_values=["pa", "ny"], horizon=[0, -1], snapshot_date=date(2026, 12, 1)
    )
    url, params = call.request_arguments()
    assert url.endswith("/epidata/v5/nowcast/snapshot/")
    assert params == {
        "source": "nhsn",
        "signal": _SIGNAL,
        "geo_type": "state",
        "geo_value": "pa,ny",
        "horizon": "0,-1",
        "artifact_id": "recommended",
        "snapshot_date": "2026-12-01",
    }


def test_archive_request_params() -> None:
    call = EpiDataContext().epidata_nowcast_archive("nhsn", _SIGNAL, artifact_id="all", report_time="<2026-12-01")
    url, params = call.request_arguments()
    assert url.endswith("/epidata/v5/nowcast/archive/")
    assert params["artifact_id"] == "all"
    assert params["report_time_query"] == "<2026-12-01"
    assert "geo_type" not in params


def test_runs_request_params() -> None:
    call = EpiDataContext().epidata_nowcast_runs("nhsn", columns=["run_id", "created_at"], training_days=[189, 365])
    url, params = call.request_arguments()
    assert url.endswith("/epidata/v5/nowcast/metadata/runs/")
    assert params["columns"] == "run_id,created_at"
    assert params["param_keys"] == "training_days:189,training_days:365"


def _artifact(artifact_id: str, recommendations: list[dict[str, Any]], signal: str = _SIGNAL) -> dict[str, Any]:
    return {
        "signal": signal,
        "artifact_id": artifact_id,
        "first_run_time": "2026-12-09T17:30:15.316562Z",
        "latest_run_time": "2026-12-11T14:03:46.598040Z",
        "first_train_data": "2024-11-19",
        "latest_train_data": "2026-12-11",
        "run_count": 205,
        "recommendations": recommendations,
    }


def _model(*artifacts: dict[str, Any], params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"nowcaster": "autodelphirf", "source": "nhsn", "artifacts": list(artifacts), "params": params or {}}


def _recommended_model(artifact_id: str, *geo_types: str | None) -> dict[str, Any]:
    """A model with one artifact, which is recommended for each of `geo_types` (none given: all geo types)."""
    recommendations = [{"geo_type": geo_type, "is_recommended": True} for geo_type in geo_types or (None,)]
    return _model(_artifact(artifact_id, recommendations))


class _NowcastServer:
    """Serves a nowcast snapshot and the ``metadata/`` models of the recommended artifacts."""

    def __init__(self, recommended: list[dict[str, Any]]) -> None:
        self.recommended = recommended
        self.data_requests = 0
        self.meta_requests = 0

    def __call__(self, url: str, params: Mapping[str, str], *_args: Any, **_kwargs: Any) -> MagicMock:
        if "/nowcast/metadata/" in url:
            self.meta_requests += 1
            assert "artifact_id" not in params
            assert "nowcaster" not in params
            return _fake_response(json.dumps(self.recommended))
        self.data_requests += 1
        artifact_id = self.recommended[0]["artifacts"][0]["artifact_id"]
        row = f"{artifact_id},autodelphirf,2026-11-01,2026-10-30,-2,state,pa,{_SIGNAL},quantile,0.5,10"
        return _fake_response(f"{_CSV_HEADER}\n{row}\n")


@pytest.fixture
def nowcast_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _NowcastServer:
    monkeypatch.setattr(_call, "CACHE_DIRECTORY", str(tmp_path))
    server = _NowcastServer([_recommended_model("cd8f21f0af76fe06")])
    monkeypatch.setattr(_call, "_request_with_retry", server)
    return server


def test_recommended_nowcast_is_read_from_the_cache_while_the_recommendations_stay_the_same(
    nowcast_server: _NowcastServer,
) -> None:
    ctx = EpiDataContext(use_cache=True)

    def get() -> DataFrame:
        return ctx.epidata_nowcast_snapshot("nhsn", _SIGNAL, snapshot_date="2026-11-01").df()

    first = get()
    second = get()
    assert nowcast_server.data_requests == 1
    assert nowcast_server.meta_requests == 2
    assert first.equals(second)

    # The recommendation moves, so the cached data is for the old artifact.
    nowcast_server.recommended = [_recommended_model("0b0208814f077a77")]
    assert list(get()["artifact_id"].unique()) == ["0b0208814f077a77"]
    assert nowcast_server.data_requests == 2

    # A new geo-type override is a change too, even with the same artifacts.
    nowcast_server.recommended = [_recommended_model("0b0208814f077a77", None, "nation")]
    get()
    assert nowcast_server.data_requests == 3


def test_pinned_nowcast_artifact_is_cached_without_a_metadata_check(nowcast_server: _NowcastServer) -> None:
    ctx = EpiDataContext(use_cache=True)
    for _ in range(2):
        ctx.epidata_nowcast_snapshot("nhsn", _SIGNAL, artifact_id="cd8f21f0af76fe06", snapshot_date="2026-11-01").df()
    assert nowcast_server.data_requests == 1
    assert nowcast_server.meta_requests == 0


def test_recent_recommended_nowcast_is_not_cached_and_makes_no_metadata_check(nowcast_server: _NowcastServer) -> None:
    ctx = EpiDataContext(use_cache=True)
    for _ in range(2):
        ctx.epidata_nowcast_snapshot("nhsn", _SIGNAL).df()
    assert nowcast_server.data_requests == 2
    assert nowcast_server.meta_requests == 0


def test_snapshot_parses_types() -> None:
    body = "\n".join(
        [
            _CSV_HEADER,
            f"cd8f21f0af76fe06,autodelphirf,2026-12-11,2026-11-11,-4,state,pa,{_SIGNAL},quantile,0.05,771.9",
            f"cd8f21f0af76fe06,autodelphirf,2026-12-11,2026-11-11,-4,state,pa,{_SIGNAL},mean,,772.0",
        ]
    )
    with patch("epidatpy._call._request_with_retry", return_value=_fake_response(body)):
        df = EpiDataContext(use_cache=False).epidata_nowcast_snapshot("nhsn", _SIGNAL).df()
    assert str(df["horizon"].dtype) == "Int64"
    assert str(df["value"].dtype) == "Float64"
    assert df["reference_time"].iloc[0] == Timestamp("2026-11-11")
    assert df["output_type_id"].iloc[0] == "0.05"
    assert df["output_type_id"].isna().iloc[1]


def test_empty_snapshot_warns_without_main_meta_lookup() -> None:
    urls: list[str] = []

    def fake_request(url: str, _params: Mapping[str, str], *_args: Any, **_kwargs: Any) -> MagicMock:
        urls.append(url)
        return _fake_response(_CSV_HEADER + "\n")

    with patch("epidatpy._call._request_with_retry", fake_request), pytest.warns(UserWarning, match="No data"):
        EpiDataContext(use_cache=False).epidata_nowcast_snapshot("nhsn", _SIGNAL).df()
    assert all("/nowcast/" in u for u in urls)


def test_meta_keeps_params_as_dicts() -> None:
    body = json.dumps([_model(_artifact("cd8f21f0af76fe06", []), params={"ref_lag": 28, "probs": [0.05, 0.5, 0.95]})])
    with patch("epidatpy._nowcast._request_with_retry", return_value=_fake_response(body)) as request:
        df = EpiDataContext().epidata_nowcast_meta("nhsn", nowcaster="all", artifact_id="all")
    assert request.call_args.args[1]["artifact_id"] == "all"
    assert df["params"].iloc[0]["ref_lag"] == 28
    assert str(df["latest_run_time"].dt.tz) == "UTC"
    assert df["run_count"].iloc[0] == 205
    assert df.columns[-1] == "params"


def test_meta_flattens_models_to_one_row_per_recommendation() -> None:
    """One model on two signals, one of which is recommended for two geo types, gives three rows."""
    flu = _artifact(
        "cd8f21f0af76fe06",
        [{"geo_type": None, "is_recommended": True}, {"geo_type": "nation", "is_recommended": False}],
    )
    covid = _artifact("0b0208814f077a77", [], signal="confirmed_admissions_covid_ew")
    body = json.dumps([_model(flu, covid, params={"ref_lag": 28})])
    with patch("epidatpy._nowcast._request_with_retry", return_value=_fake_response(body)):
        df = EpiDataContext().epidata_nowcast_meta("nhsn")
    assert df["artifact_id"].tolist() == ["cd8f21f0af76fe06", "cd8f21f0af76fe06", "0b0208814f077a77"]
    assert df["geo_type"].iloc[1] == "nation"
    assert df["geo_type"].isna().tolist() == [True, False, True]
    # An artifact that is not recommended has one row, which is not recommended.
    assert df["is_recommended"].tolist() == [True, False, False]
    assert (df["nowcaster"] == "autodelphirf").all()
    assert all(params == {"ref_lag": 28} for params in df["params"])


def test_meta_empty_has_columns() -> None:
    with patch("epidatpy._nowcast._request_with_retry", return_value=_fake_response("[]")):
        df = EpiDataContext().epidata_nowcast_meta("nhsn")
    assert df.empty
    assert "artifact_id" in df.columns
