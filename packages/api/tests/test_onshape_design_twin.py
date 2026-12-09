"""The local Onshape twin behaves like the endpoints it stands in for (so its failures mean
something): microversion bumps, skew refusal, state, parts, deletes and injection."""

from __future__ import annotations

from typing import Any

from onshape_design_twin import ASM, MICROVERSION, PARTS, PS, OnshapeTwin

FEATURE = {
    "btType": "BTMFeature-134",
    "featureType": "extrude",
    "name": "Body",
    "parameters": [{"parameterId": "operationType", "value": "NEW"}],
}


def _body(source: str, *, skew: bool = True) -> dict[str, Any]:
    return {"sourceMicroversion": source, "rejectMicroversionSkew": skew, "feature": FEATURE}


async def test_every_write_bumps_the_microversion_and_is_recorded() -> None:
    twin = OnshapeTwin()
    async with twin.client() as client:
        first = (await client.post(f"{PS}/features", json=_body("mv0"))).json()
        second = (await client.post(f"{PS}/features", json=_body("mv1"))).json()
        current = (await client.get(MICROVERSION)).json()
    assert first["sourceMicroversion"] == "mv1" and second["sourceMicroversion"] == "mv2"
    assert current == {"microversion": "mv2"}
    assert [c.method for c in twin.calls] == ["POST", "POST", "GET"]
    assert twin.writes == 2


async def test_a_stale_source_is_refused_only_when_skew_rejection_is_on() -> None:
    twin = OnshapeTwin()
    async with twin.client() as client:
        await client.post(f"{PS}/features", json=_body("mv0"))
        refused = await client.post(f"{PS}/features", json=_body("mv0"))
        allowed = await client.post(f"{PS}/features", json=_body("mv0", skew=False))
    assert refused.status_code == 409 and allowed.status_code == 200
    assert len(twin.features) == 2


async def test_a_feature_that_regenerates_in_error_shows_in_the_states_and_parts() -> None:
    twin = OnshapeTwin(error_features={2}, existing_parts=[{"partId": "JHD", "name": "Base"}])
    async with twin.client() as client:
        await client.post(f"{PS}/features", json=_body("mv0"))
        bad = (await client.post(f"{PS}/features", json=_body("mv1"))).json()
        tree = (await client.get(f"{PS}/features")).json()
        parts = (await client.get(PARTS)).json()
    assert bad["featureState"]["featureStatus"] == "ERROR"
    assert sorted(s["featureStatus"] for s in tree["featureStates"].values()) == ["ERROR", "OK"]
    assert [p["partId"] for p in parts] == ["JHD", "P1", "P2"]


async def test_a_delete_removes_the_feature_unless_it_is_set_to_fail() -> None:
    twin = OnshapeTwin(fail_deletes={"F2"})
    async with twin.client() as client:
        await client.post(f"{PS}/features", json=_body("mv0"))
        await client.post(f"{PS}/features", json=_body("mv1"))
        failed = await client.delete(f"{PS}/features/featureid/F2")
        deleted = await client.delete(f"{PS}/features/featureid/F1")
    assert failed.status_code == 500 and deleted.status_code == 200
    assert twin.feature_ids() == ["F2"]


async def test_an_injected_status_refuses_the_nth_write() -> None:
    twin = OnshapeTwin(reject_writes={2: 400})
    async with twin.client() as client:
        ok = await client.post(f"{PS}/features", json=_body("mv0"))
        refused = await client.post(f"{PS}/features", json=_body("mv1"))
    assert (ok.status_code, refused.status_code) == (200, 400)
    assert len(twin.features) == 1


async def test_an_outside_edit_makes_the_next_chained_post_stale() -> None:
    twin = OnshapeTwin(edit_after_write={1})
    async with twin.client() as client:
        first = (await client.post(f"{PS}/features", json=_body("mv0"))).json()
        second = await client.post(f"{PS}/features", json=_body(first["sourceMicroversion"]))
    assert second.status_code == 409


async def test_instances_move_and_assembly_features_are_recorded() -> None:
    twin = OnshapeTwin()
    async with twin.client() as client:
        added = await client.post(f"{ASM}/instances", json={"partId": "P1"})
        moved = await client.post(f"{ASM}/occurrencetransforms", json={"transform": []})
        feature = await client.post(f"{ASM}/features", json=_body("mv2"))
        root = (await client.get(ASM)).json()["rootAssembly"]
        gone = await client.delete(f"{ASM}/instance/nodeid/I1")
    assert added.content == b"" and moved.content == b"" and feature.status_code == 200
    assert [i["id"] for i in root["instances"]] == ["I1"] and root["documentMicroversion"] == "mv3"
    assert gone.status_code == 200 and twin.instances == []


async def test_an_unrouted_path_is_a_404_not_a_silent_success() -> None:
    twin = OnshapeTwin()
    async with twin.client() as client:
        response = await client.get("/api/v6/somethingelse")
    assert response.status_code == 404
