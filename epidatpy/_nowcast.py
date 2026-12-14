"""Methods for the cast-API (V5) nowcast routes under ``nowcast/``.

`NowcastMixin` is a base class of `EpiDataContext`; it uses the context's
`_create_call`, `_cast_base_url`, and `_session`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from pandas import DataFrame, to_datetime
from requests import Session

from ._call import EpiDataCall, _raise_for_status, _request_with_retry
from ._cast_params import _serialize_key_filters, _validate_limit
from ._model import (
    ApiVersion,
    CastPostFilter,
    EpidataFieldInfo,
    EpidataFieldType,
    EpiRange,
    EpiRangeParam,
    InvalidArgumentException,
    StringParam,
    add_endpoint_to_url,
    format_list,
)
from ._parse import format_geo_values, format_reference_times, format_report_time_bound, validate_report_time_query

_NOWCAST_DATA_FIELDS: Sequence[EpidataFieldInfo] = [
    EpidataFieldInfo("artifact_id", EpidataFieldType.text),
    EpidataFieldInfo("nowcaster", EpidataFieldType.text),
    EpidataFieldInfo("report_time", EpidataFieldType.datetimetz),
    EpidataFieldInfo("reference_time", EpidataFieldType.date),
    EpidataFieldInfo("horizon", EpidataFieldType.int),
    EpidataFieldInfo("geo_type", EpidataFieldType.text),
    EpidataFieldInfo("geo_value", EpidataFieldType.text),
    EpidataFieldInfo("signal", EpidataFieldType.text),
    EpidataFieldInfo("output_type", EpidataFieldType.text),
    # Quantile levels, or empty for point outputs such as "mean".
    EpidataFieldInfo("output_type_id", EpidataFieldType.text),
    EpidataFieldInfo("value", EpidataFieldType.float),
]

_NOWCAST_RUNS_FIELDS: Sequence[EpidataFieldInfo] = [
    EpidataFieldInfo("run_id", EpidataFieldType.int),
    EpidataFieldInfo("nowcaster", EpidataFieldType.text),
    EpidataFieldInfo("source", EpidataFieldType.text),
    EpidataFieldInfo("signal", EpidataFieldType.text),
    EpidataFieldInfo("artifact_id", EpidataFieldType.text),
    EpidataFieldInfo("params", EpidataFieldType.text),
    EpidataFieldInfo("created_at", EpidataFieldType.datetimetz),
    EpidataFieldInfo("obsolete_at", EpidataFieldType.datetimetz),
    EpidataFieldInfo("train_data_start", EpidataFieldType.date),
    EpidataFieldInfo("train_data_end", EpidataFieldType.date),
    EpidataFieldInfo("data_hash", EpidataFieldType.text),
]

_NOWCAST_META_COLUMNS = [
    "nowcaster",
    "source",
    "signal",
    "artifact_id",
    "first_run_time",
    "latest_run_time",
    "first_train_data",
    "latest_train_data",
    "run_count",
    "geo_type",
    "is_recommended",
    "params",
]


def _nowcast_meta_rows(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten the ``nowcast/metadata/`` models to one row per artifact and recommendation of it.

    An artifact that is not recommended gives one row, with no ``geo_type`` and ``is_recommended`` false.
    """
    not_recommended = [{"geo_type": None, "is_recommended": False}]
    return [
        {
            "nowcaster": model["nowcaster"],
            "source": model["source"],
            **{key: value for key, value in artifact.items() if key != "recommendations"},
            **recommendation,
            "params": model["params"],
        }
        for model in models
        for artifact in model["artifacts"]
        for recommendation in artifact["recommendations"] or not_recommended
    ]


class NowcastMixin:
    """Nowcast endpoints of `EpiDataContext`."""

    if TYPE_CHECKING:

        @property
        def _cast_base_url(self) -> str: ...

        @property
        def _session(self) -> Session | None: ...

        def _create_call(
            self,
            endpoint: str,
            params: Mapping[str, EpiRangeParam | None],
            meta: Sequence[EpidataFieldInfo] | None = None,
            only_supports_classic: bool = False,
            api_version: ApiVersion = "classic",
            post_filter: CastPostFilter | None = None,
            return_empty: bool = False,
        ) -> EpiDataCall: ...

    def _nowcast_data_call(
        self,
        endpoint: str,
        version_params: Mapping[str, str | None],
        source: str,
        signals: StringParam,
        geo_type: str | None,
        geo_values: StringParam,
        reference_time: EpiRangeParam,
        horizon: int | Sequence[int] | None,
        artifact_id: StringParam,
        columns: Sequence[str] | None,
        limit: int | None,
        return_empty: bool,
    ) -> EpiDataCall:
        return self._create_call(
            endpoint,
            {
                "source": source,
                "signal": format_list(signals),
                "geo_type": geo_type,
                "geo_value": format_geo_values(geo_values),
                "reference_times": format_reference_times(reference_time),
                "horizon": format_list(horizon) if horizon is not None else None,
                "artifact_id": format_list(artifact_id),
                "columns": format_list(columns) if columns else None,
                "limit": _validate_limit(limit),
                **version_params,
            },
            _NOWCAST_DATA_FIELDS,
            api_version="cast",
            return_empty=return_empty,
        )

    def epidata_nowcast_snapshot(
        self,
        source: str,
        signals: StringParam,
        geo_type: str | None = None,
        geo_values: StringParam = "*",
        reference_time: EpiRangeParam = "*",
        horizon: int | Sequence[int] | None = None,
        artifact_id: StringParam = "recommended",
        snapshot_date: str | date | datetime | int | None = None,
        columns: Sequence[str] | None = None,
        limit: int | None = None,
        return_empty: bool = False,
    ) -> EpiDataCall:
        """Fetch the latest nowcast run as of `snapshot_date`.

        Each row is one output (such as a quantile) of one nowcast, made on
        ``report_time`` for ``reference_time``, with ``horizon`` the offset
        between them. Each nowcaster configuration has an ``artifact_id``; use
        :meth:`epidata_nowcast_meta` to find the available signals and artifacts.

        Parameters
        ----------
        source : str
            The nowcast source: ``"nhsn"``, ``"nssp"``, ``"claims_inpatient"``,
            or ``"claims_outpatient"``.
        signals : StringParam
            One or more signals, as a sequence or a comma-joined string.
        geo_type : str, optional
            One geography type (e.g. ``"state"``); ``None`` (default) returns all.
        geo_values : StringParam
            Locations to keep; ``"*"`` (default) keeps all.
        reference_time : EpiRangeParam
            Reference dates to keep; see :meth:`epidata_snapshot`. ``"*"``
            (default) keeps all.
        horizon : int or Sequence[int], optional
            Horizons to keep (e.g. ``[0, -1]``); ``None`` (default) keeps all.
        artifact_id : StringParam
            ``"recommended"`` (default) returns the recommended artifact of each
            signal and geo type across all nowcasters. To use another nowcaster,
            look up its artifact IDs with :meth:`epidata_nowcast_meta`.
            ``"all"`` returns every artifact.
            Otherwise, one or more 16-character hex artifact IDs.
        snapshot_date : date, datetime, str, or int, optional
            Return the latest run as of the end of this UTC day; ``None``
            (default) returns the latest run.
        columns : Sequence[str], optional
            Columns to return; ``None`` (default) returns all.
        limit : int, optional
            Cap on the rows the server returns; see :meth:`epidata_snapshot`.
        return_empty : bool
            Return an empty frame silently instead of warning about it.

        Returns
        -------
        EpiDataCall
            Columns: ``artifact_id``, ``nowcaster``, ``report_time``,
            ``reference_time``, ``horizon``, ``geo_type``, ``geo_value``,
            ``signal``, ``output_type``, ``output_type_id``, ``value``.

        Notes
        -----
        The API picks the ``"recommended"`` artifacts from its current
        recommendations, not from the recommendations as of the requested
        version. So a cached call with ``artifact_id="recommended"`` stores the
        recommendations it used, and a later read makes one metadata request to
        check that they are the same before it uses the cache.
        """
        snapshot_date_str = None if snapshot_date is None else format_report_time_bound(snapshot_date)
        if snapshot_date is not None and snapshot_date_str is None:
            raise InvalidArgumentException(f"Invalid `snapshot_date` value: {snapshot_date!r}")
        return self._nowcast_data_call(
            "nowcast/snapshot/",
            {"snapshot_date": snapshot_date_str},
            source,
            signals,
            geo_type,
            geo_values,
            reference_time,
            horizon,
            artifact_id,
            columns,
            limit,
            return_empty,
        )

    def epidata_nowcast_archive(
        self,
        source: str,
        signals: StringParam,
        geo_type: str | None = None,
        geo_values: StringParam = "*",
        reference_time: EpiRangeParam = "*",
        horizon: int | Sequence[int] | None = None,
        artifact_id: StringParam = "recommended",
        report_time: str | EpiRange | None = "*",
        columns: Sequence[str] | None = None,
        limit: int | None = None,
        return_empty: bool = False,
    ) -> EpiDataCall:
        """Fetch every nowcast run, filtered by `report_time`.

        See :meth:`epidata_nowcast_snapshot` for the shared arguments and the
        columns returned.

        Parameters
        ----------
        report_time : str or EpiRange, optional
            Filter on ``report_time``; see :meth:`epidata_archive`. ``"*"``
            (default) returns all report times.
        """
        return self._nowcast_data_call(
            "nowcast/archive/",
            {"report_time_query": validate_report_time_query(report_time)},
            source,
            signals,
            geo_type,
            geo_values,
            reference_time,
            horizon,
            artifact_id,
            columns,
            limit,
            return_empty,
        )

    def epidata_nowcast_meta(
        self,
        source: str,
        nowcaster: str = "recommended",
        signals: StringParam | None = None,
        artifact_id: StringParam = "recommended",
        **param_keys: Any,
    ) -> DataFrame:
        """Fetch one row per nowcaster configuration ("artifact") of `source` and recommendation of it.

        Each row aggregates all training runs of the artifact. An artifact
        recommended for two geo types has two rows. The API groups the
        artifacts by model (nowcaster and ``params``); this flattens them. Unlike the data methods,
        this fetches at once and returns a DataFrame.

        Parameters
        ----------
        source : str
            The nowcast source; see :meth:`epidata_nowcast_snapshot`.
        nowcaster : str
            ``"recommended"`` (default) returns the recommended artifact of each
            signal across all nowcasters, which the data methods use; with it,
            `artifact_id` must stay ``"recommended"``. A nowcaster name (e.g.
            ``"autodelphirf"``) returns only that nowcaster's artifacts, and
            ``"all"`` returns the artifacts of every nowcaster.
        signals : StringParam, optional
            Signals to keep; ``None`` (default) keeps all.
        artifact_id : StringParam
            ``"recommended"`` (default) returns the recommended artifacts of the
            `nowcaster`: for a name or ``"all"``, the recommendation of each
            nowcaster. ``"all"`` returns every artifact.
            Otherwise, one or more 16-character hex artifact IDs.
        **param_keys : Any
            Filters on keys in the artifact ``params``, such as
            ``training_days=[189, 365]`` (matched as OR).

        Returns
        -------
        DataFrame
            Columns: ``nowcaster``, ``source``, ``signal``, ``artifact_id``,
            ``first_run_time``, ``latest_run_time``, ``first_train_data``,
            ``latest_train_data``, ``run_count``, ``geo_type`` (the geo type
            that a recommendation applies to; missing for all other geo types,
            or for an artifact that is not recommended), ``is_recommended``
            (whether it is recommended across all nowcasters, which the data
            methods use for ``"recommended"``), and
            ``params`` (a dict per row; equal for the artifacts of one model).
        """
        params = {
            "source": source,
            "nowcaster": nowcaster,
            "signal": format_list(signals) if signals is not None else None,
            "artifact_id": format_list(artifact_id),
            "param_keys": _serialize_key_filters(param_keys),
        }
        url = add_endpoint_to_url(self._cast_base_url, "nowcast/metadata/")
        response = _request_with_retry(
            url, {k: v for k, v in params.items() if v is not None}, self._session, api_version="cast"
        )
        _raise_for_status(response)
        df = DataFrame(_nowcast_meta_rows(response.json()), columns=_NOWCAST_META_COLUMNS)
        for col in ("first_run_time", "latest_run_time"):
            df[col] = to_datetime(df[col], format="ISO8601", utc=True)
        for col in ("first_train_data", "latest_train_data"):
            df[col] = to_datetime(df[col], format="%Y-%m-%d")
        df["run_count"] = df["run_count"].astype("Int64")
        df["is_recommended"] = df["is_recommended"].astype("boolean")
        return df

    def epidata_nowcast_runs(
        self,
        source: str,
        nowcaster: str = "recommended",
        artifact_id: StringParam = "recommended",
        columns: Sequence[str] | None = None,
        limit: int | None = None,
        **param_keys: Any,
    ) -> EpiDataCall:
        """Fetch one row per training run of the nowcast artifacts of `source`.

        See :meth:`epidata_nowcast_meta` for `nowcaster`, `artifact_id`, and
        `param_keys`.

        Parameters
        ----------
        columns : Sequence[str], optional
            Columns to return. ``None`` (default) returns ``nowcaster``,
            ``source``, ``signal``, ``artifact_id``, ``created_at``,
            ``obsolete_at``, ``train_data_start``, and ``train_data_end``.
            ``run_id``, ``params`` (a JSON string), and ``data_hash`` are also
            available.
        limit : int, optional
            Cap on the rows the server returns; ``None`` (default) or ``-1``
            means no limit.
        """
        return self._create_call(
            "nowcast/metadata/runs/",
            {
                "source": source,
                "nowcaster": nowcaster,
                "artifact_id": format_list(artifact_id),
                "param_keys": _serialize_key_filters(param_keys),
                "columns": format_list(columns) if columns else None,
                "limit": _validate_limit(limit),
            },
            _NOWCAST_RUNS_FIELDS,
            api_version="cast",
            return_empty=True,
        )
