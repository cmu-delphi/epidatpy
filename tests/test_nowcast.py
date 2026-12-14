"""Offline tests for the nowcast endpoints, with the HTTP layer stubbed."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pandas import Timestamp

from epidatpy import EpiDataContext
from epidatpy._call import _is_fixed_past_version
from epidatpy._nowcast import _format_artifact_id

_SIGNAL = "confirmed_admissions_flu_ew"
_CSV_HEADER = "artifact_id,nowcaster,report_time,reference_time,horizon,geo_type,geo_value,signal,output_type,output_type_id,value"


def _fake_response(text: str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.text = text
    resp.json.return_value = json.loads(text) if text.startswith("[") else None
    return resp


@pytest.mark.parametrize("value", ["all", "ALL", ""])
def test_artifact_id_all_maps_to_empty(value: str) -> None:
    assert _format_artifact_id(value) == ""


def test_artifact_id_list_is_comma_joined() -> None:
    assert _format_artifact_id(["cd8f21f0af76fe06", "0123456789abcdef"]) == "cd8f21f0af76fe06,0123456789abcdef"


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
    assert params["artifact_id"] == ""
    assert params["report_time_query"] == "<2026-12-01"
    assert "geo_type" not in params


def test_runs_request_params() -> None:
    call = EpiDataContext().epidata_nowcast_runs("nhsn", columns=["run_id", "created_at"], training_days=[189, 365])
    url, params = call.request_arguments()
    assert url.endswith("/epidata/v5/nowcast/metadata/runs/")
    assert params["columns"] == "run_id,created_at"
    assert params["param_keys"] == "training_days:189,training_days:365"


def test_recommended_artifact_is_not_cached() -> None:
    assert not _is_fixed_past_version({"snapshot_date": "2020-01-01", "artifact_id": "recommended"})
    assert _is_fixed_past_version({"snapshot_date": "2020-01-01", "artifact_id": "cd8f21f0af76fe06"})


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
    body = json.dumps(
        [
            {
                "nowcaster": "autodelphirf",
                "source": "nhsn",
                "signal": _SIGNAL,
                "artifact_id": "cd8f21f0af76fe06",
                "first_run_time": "2026-12-09T17:30:15.316562Z",
                "latest_run_time": "2026-12-11T14:03:46.598040Z",
                "first_train_data": "2024-11-19",
                "latest_train_data": "2026-12-11",
                "run_count": 205,
                "params": {"ref_lag": 28, "probs": [0.05, 0.5, 0.95]},
            }
        ]
    )
    with patch("epidatpy._nowcast._request_with_retry", return_value=_fake_response(body)) as request:
        df = EpiDataContext().epidata_nowcast_meta("nhsn", artifact_id="all")
    assert request.call_args.args[1]["artifact_id"] == ""
    assert df["params"].iloc[0]["ref_lag"] == 28
    assert str(df["latest_run_time"].dt.tz) == "UTC"
    assert df["run_count"].iloc[0] == 205


def test_meta_empty_has_columns() -> None:
    with patch("epidatpy._nowcast._request_with_retry", return_value=_fake_response("[]")):
        df = EpiDataContext().epidata_nowcast_meta("nhsn")
    assert df.empty
    assert "artifact_id" in df.columns
