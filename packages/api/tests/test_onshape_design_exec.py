"""The executor against the local Onshape twin: admission, ordered posts, checks and rollback
(docs/api/onshape-design.md sections 5 and 6). No call ever leaves the process."""

from __future__ import annotations

import json
from typing import Any

import pytest
from onshape_design_twin import (
    ASM,
    MICROVERSION,
    PARTS,
    PS,
    TARGET,
    OnshapeTwin,
    assembly_plan,
    mount_plan,
)
from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.onshape_design_compile import compile_plan
from solus_api.connectors.onshape_design_exec import (
    ConnectorCalls,
    OnshapeDesignError,
    execute_plan,
)
from solus_api.connectors.onshape_design_steps import CompiledPlan
from solus_api.connectors.quota import CallMeter, _year_key

ALLOWANCE = 100


class FakeRedis:
    def __init__(self, used: int = 0) -> None:
        self.values: dict[str, int] = {_year_key("onshape", "acct", 2026): used}

    async def get(self, key: str) -> str | None:
        value = self.values.get(key)
        return None if value is None else str(value)

    async def incr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def expire(self, key: str, seconds: int) -> None:
        return None


def _meter(redis: FakeRedis, purpose: str = "agent", allowance: int = ALLOWANCE) -> CallMeter:
    return CallMeter(
        redis,
        provider="onshape",
        account_ref="acct",
        year=2026,
        allowance=allowance,
        degrade_ratio=0.9,
        purpose=purpose,  # type: ignore[arg-type]
        label="agent_write",
    )


def _mount() -> CompiledPlan:
    plan, local = mount_plan()
    return compile_plan(plan, local, TARGET, {})


def _assembly() -> CompiledPlan:
    plan, local = assembly_plan()
    return compile_plan(plan, local, TARGET, {})


async def _execute(
    twin: OnshapeTwin,
    compiled: CompiledPlan,
    *,
    expected: str = "mv0",
    meter: CallMeter | None = None,
    rollback_meter: CallMeter | None = None,
) -> dict[str, Any]:
    client = twin.client()
    connector = OnshapeConnector(client_id="c", client_secret="s", meter=meter)
    rollback = (
        OnshapeConnector(client_id="c", client_secret="s", meter=rollback_meter)
        if rollback_meter
        else None
    )
    calls = ConnectorCalls(connector, client, rollback_connector=rollback)
    try:
        return await execute_plan(
            compiled, calls=calls, meter=meter, expected_microversion=expected
        )
    finally:
        await client.aclose()


def _feature_posts(twin: OnshapeTwin) -> list[dict[str, Any]]:
    return [c.body for c in twin.posts() if c.path.endswith("/features")]


def _methods(twin: OnshapeTwin) -> list[str]:
    return [f"{c.method} {c.path}" for c in twin.calls]


async def test_a_mount_plan_builds_and_uses_exactly_the_estimated_calls() -> None:
    twin, compiled = OnshapeTwin(), _mount()
    result = await _execute(twin, compiled)
    assert result["calls_used"] == compiled.call_estimate == 14
    assert len(twin.calls) == 14
    assert [f["featureType"] for f in twin.features] == [
        "newSketch", "extrude", "cPlane", "newSketch", "extrude",
        "newSketch", "extrude", "newSketch", "extrude", "fillet", "chamfer",
    ]  # fmt: skip
    assert result["feature_states"] == {"ok": 11, "warning": 0, "error": 0}
    assert result["microversions"] == {"before": "mv0", "after": "mv11"}


async def test_the_calls_are_the_documented_reads_posts_and_final_checks() -> None:
    twin = OnshapeTwin()
    await _execute(twin, _mount())
    methods = _methods(twin)
    assert methods[0] == f"GET {MICROVERSION}"
    assert methods[1:12] == [f"POST {PS}/features"] * 11
    assert methods[12:] == [f"GET {PS}/features", f"GET {PARTS}"]


async def test_each_post_chains_the_previous_response_microversion() -> None:
    twin = OnshapeTwin()
    await _execute(twin, _mount())
    sources = [body["sourceMicroversion"] for body in _feature_posts(twin)]
    assert sources == [f"mv{i}" for i in range(11)]
    assert all(body["rejectMicroversionSkew"] is True for body in _feature_posts(twin))
    # versions learnt from the first response are echoed on every later post
    assert [b.get("libraryVersion") for b in _feature_posts(twin)] == [None] + [5] * 10


async def test_built_ops_and_parts_report_plan_ids_and_onshape_ids() -> None:
    twin = OnshapeTwin()
    result = await _execute(twin, _mount())
    by_id = {op["id"]: op for op in result["built_ops"]}
    assert set(by_id) == {"s1", "p1", "s2", "k1", "h1", "f1", "c1"}
    assert by_id["p1"] == {"id": "p1", "op": "pad", "status": "ok", "features": ["F2"]}
    # the shared offset plane is reported under the op that first needed it
    assert by_id["s2"]["features"] == ["F3", "F4"]
    assert len(by_id["h1"]["features"]) == 4
    assert result["parts"] == [{"body": "mount", "part_id": "P2", "name": "Wrist mount"}]


async def test_a_stale_microversion_posts_nothing() -> None:
    twin = OnshapeTwin()
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount(), expected="mv-old")
    assert raised.value.code == "stale_plan"
    assert twin.posts() == [] and twin.deletes() == []
    assert len(twin.calls) == 1


async def test_insufficient_quota_posts_nothing_and_reports_needed_and_remaining() -> None:
    twin, redis = OnshapeTwin(), FakeRedis(used=ALLOWANCE - 3)
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount(), meter=_meter(redis))
    assert raised.value.code == "quota_insufficient"
    assert raised.value.details["needed"] == 14 and raised.value.details["remaining"] == 3
    assert twin.calls == []  # not even the microversion read


async def test_a_degraded_meter_refuses_before_the_first_post() -> None:
    twin, redis = OnshapeTwin(), FakeRedis(used=900)
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount(), meter=_meter(redis, allowance=1000))
    assert raised.value.code == "quota_insufficient"
    assert raised.value.details["reason"] == "quota_degraded"
    assert twin.posts() == []


async def test_the_meter_ledger_counts_every_call_the_build_made() -> None:
    twin, redis = OnshapeTwin(), FakeRedis(used=10)
    result = await _execute(twin, _mount(), meter=_meter(redis))
    assert redis.values[_year_key("onshape", "acct", 2026)] == 10 + result["calls_used"]


async def test_a_feature_that_regenerates_in_error_rolls_everything_back_newest_first() -> None:
    twin = OnshapeTwin(error_features={5})
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount())
    error = raised.value
    assert error.code == "op_failed"
    assert error.details == {
        "op_id": "k1", "op": "pocket", "reason": "recompute_failed", "committed": False,
    }  # fmt: skip
    deleted = [c.path.rsplit("/", 1)[-1] for c in twin.deletes()]
    assert deleted == [f"F{i}" for i in range(11, 0, -1)]
    assert twin.features == []


async def test_a_failing_delete_reports_only_the_remaining_feature_ids() -> None:
    twin = OnshapeTwin(error_features={5}, fail_deletes={"F7"})
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount())
    assert raised.value.code == "rollback_incomplete"
    assert raised.value.details["op_id"] == "k1"
    assert raised.value.details["remaining"] == ["F7", "F6", "F5", "F4", "F3", "F2", "F1"]
    assert sorted(twin.feature_ids()) == ["F1", "F2", "F3", "F4", "F5", "F6", "F7"]
    assert "Wrist" not in json.dumps(raised.value.details)


async def test_a_skew_refusal_mid_build_rolls_back_the_earlier_posts() -> None:
    twin = OnshapeTwin(edit_after_write={3})
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount())
    assert raised.value.details["reason"] == "feature_rejected"
    assert raised.value.details["op_id"] == "s2"  # the 4th step, refused
    assert [c.path.rsplit("/", 1)[-1] for c in twin.deletes()] == ["F3", "F2", "F1"]
    assert twin.features == []


async def test_a_refused_post_rolls_back_the_posts_before_it() -> None:
    twin = OnshapeTwin(reject_writes={2: 400})
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount())
    assert raised.value.details["op_id"] == "p1"
    assert raised.value.details["reason"] == "feature_rejected"
    assert [c.path.rsplit("/", 1)[-1] for c in twin.deletes()] == ["F1"]


async def test_a_first_post_refused_has_nothing_to_roll_back() -> None:
    twin = OnshapeTwin(reject_writes={1: 400})
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount())
    assert raised.value.code == "op_failed" and raised.value.details["op_id"] == "s1"
    assert twin.deletes() == []


async def test_the_providers_own_quota_error_passes_through_after_the_rollback() -> None:
    twin = OnshapeTwin(reject_writes={3: 402})
    with pytest.raises(ConnectorError) as raised:
        await _execute(twin, _mount())
    assert raised.value.code == "quota_exhausted"
    assert twin.features == []


async def test_rollback_deletes_are_admitted_without_the_degrade_check() -> None:
    # 12 calls of headroom pass the pre-flight, then the pool crosses the degrade band mid-build
    twin, redis = OnshapeTwin(), FakeRedis(used=80)
    meter = _meter(redis)
    with pytest.raises(ConnectorError) as raised:
        await _execute(twin, _mount(), meter=meter, rollback_meter=_meter(redis, "user"))
    assert raised.value.code == "quota_degraded"
    assert twin.features == []  # every posted feature was still deleted
    assert twin.deletes()


async def test_assembly_insert_move_and_fastened_mate_use_exactly_the_estimate() -> None:
    twin, compiled = OnshapeTwin(), _assembly()
    result = await _execute(twin, compiled)
    assert result["calls_used"] == compiled.call_estimate == 11
    assert [c.path for c in twin.calls][-6:] == [
        f"{ASM}",
        f"{ASM}/instances",
        f"{ASM}",
        f"{ASM}/occurrencetransforms",
        MICROVERSION,
        f"{ASM}/features",
    ]
    instance = twin.instances[0]
    assert instance["partId"] == "P2"  # the part the extrude created, read from the parts list
    transform = next(c.body for c in twin.calls if c.path.endswith("occurrencetransforms"))
    assert transform["occurrences"] == [{"path": [instance["id"]]}]
    mate = twin.assembly_features[0]
    assert mate["featureType"] == "mate"
    assert result["built_ops"][-2:] == [
        {"id": "ins", "op": "insert", "status": "ok", "features": [instance["id"]]},
        {"id": "m1", "op": "mate", "status": "ok", "features": [mate["featureId"]]},
    ]


async def test_the_mate_post_follows_the_refreshed_microversion() -> None:
    twin = OnshapeTwin()
    await _execute(twin, _assembly())
    mate_post = [c.body for c in twin.posts() if c.path == f"{ASM}/features"][0]
    # sketch, extrude, instance, transform: four writes since mv0
    assert mate_post["sourceMicroversion"] == "mv4"


async def test_a_mate_in_error_deletes_the_mate_the_instance_and_the_part_features() -> None:
    twin = OnshapeTwin(error_features={3})
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _assembly())
    assert raised.value.details["op_id"] == "m1"
    assert raised.value.details["reason"] == "recompute_failed"
    paths = [c.path for c in twin.deletes()]
    assert [p.rsplit("/", 1)[-1] for p in paths] == ["F4", "I3", "F2", "F1"]
    assert "/instance/nodeid/" in paths[1]
    assert twin.features == [] and twin.assembly_features == [] and twin.instances == []


async def test_a_pre_existing_instance_of_the_same_part_does_not_confuse_the_instance_diff() -> (
    None
):
    twin = OnshapeTwin(existing_instances=[{"id": "Iold", "partId": "P2", "type": "Part"}])
    result = await _execute(twin, _assembly())
    # the pre-existing instance of the same part does not confuse the diff
    assert result["built_ops"][-2]["features"] == [twin.instances[-1]["id"]]
    assert twin.instances[-1]["id"] != "Iold"


class _BrokenMicroversion:
    async def get(self, path: str, *, what: str) -> Any:
        return {"microversion": 5}

    async def post(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("nothing may be posted")

    async def delete(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("nothing may be deleted")


async def test_a_malformed_microversion_read_posts_nothing() -> None:
    with pytest.raises(ConnectorError) as raised:
        await execute_plan(
            _mount(), calls=_BrokenMicroversion(), meter=None, expected_microversion="mv0"
        )
    assert raised.value.code == "api_error"


async def test_an_ambiguous_part_name_fails_the_build_and_rolls_it_back() -> None:
    twin = OnshapeTwin(existing_parts=[{"partId": "JZZ", "name": "Wrist mount"}])
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount())
    assert raised.value.details["op_id"] == "p1"
    assert raised.value.details["reason"] == "feature_rejected"
    assert twin.features == []


async def test_an_instance_that_never_appears_fails_the_build_and_rolls_it_back() -> None:
    twin = OnshapeTwin(drop_instance_posts=True)
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _assembly())
    assert raised.value.details["op_id"] == "ins"
    assert twin.features == [] and twin.instances == []


async def test_a_feature_response_without_an_id_is_a_rejected_post() -> None:
    twin = OnshapeTwin(omit_feature_id=True)
    with pytest.raises(OnshapeDesignError) as raised:
        await _execute(twin, _mount())
    assert raised.value.details["op_id"] == "s1"
    assert raised.value.details["reason"] == "feature_rejected"


async def test_a_response_without_a_microversion_is_refreshed_with_one_read() -> None:
    twin, compiled = OnshapeTwin(omit_microversion=True), _mount()
    result = await _execute(twin, compiled)
    assert result["calls_used"] == compiled.call_estimate + 11
    sources = [body["sourceMicroversion"] for body in _feature_posts(twin)]
    assert sources == [f"mv{i}" for i in range(11)]


async def test_rejected_credentials_pass_through_after_the_rollback() -> None:
    twin = OnshapeTwin(reject_writes={2: 401})
    with pytest.raises(ConnectorError) as raised:
        await _execute(twin, _mount())
    assert raised.value.code == "invalid_credentials"
    assert twin.features == []


async def test_an_unexpected_error_still_rolls_back_before_it_propagates() -> None:
    from solus_api.connectors.onshape_design_features import envelope
    from solus_api.connectors.onshape_design_steps import Ids, Step

    def good(ids: Ids) -> dict[str, Any]:
        return envelope(ids, {"btType": "BTMFeature-134", "featureType": "x", "name": "n"})

    def bad(_ids: Ids) -> dict[str, Any]:
        raise ValueError("boom")

    def step(key: str, build: Any) -> Step:
        return Step(
            key=key, op_id=key, op="sketch", kind="sketch", surface="partstudio",
            path=f"{PS}/features", build=build,
        )  # fmt: skip

    compiled = CompiledPlan(steps=(step("a", good), step("b", bad)), target=TARGET)
    twin = OnshapeTwin()
    with pytest.raises(ValueError, match="boom"):
        await _execute(twin, compiled)
    assert twin.features == [] and len(twin.deletes()) == 1
