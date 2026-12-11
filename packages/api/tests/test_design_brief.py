"""The pure design brief (SOLUSDEV-331 T8): graph entities in, DesignBrief out.

What matters is honesty: every number carries provenance, nothing absent is invented,
and an unknown names the live tool that can measure it.
"""

import json
import re

from solus_api.agent.design.brief import EntityView, build_brief, to_payload

INTENT = "wrist camera mount for the SO-101, 32x32 mm UVC camera"
PROVENANCE = re.compile(r"^\[(graph:[0-9a-z-]+|user|default)\]$")


def _entity(
    ident: str,
    name: str,
    *,
    kind: str = "part",
    domain: str = "mechanical",
    attrs: dict[str, object] | None = None,
    connector: str | None = None,
) -> EntityView:
    return EntityView(
        id=ident, kind=kind, domain=domain, name=name, attrs=attrs or {}, source_connector=connector
    )


def _graph() -> list[EntityView]:
    return [
        _entity("w1", "SO-101 Wrist Roll", attrs={"width_mm": 40.0, "height_mm": 30.0}),
        _entity("b1", "SO-101 Base"),
        _entity("g1", "Gripper Jaw"),
        _entity(
            "c1",
            "CAM1",
            kind="component",
            domain="electrical",
            attrs={"value": "UVC Camera Module", "footprint": "Camera_Module_32x32"},
            connector="kicad",
        ),
        _entity(
            "p1",
            "WristCam Board",
            kind="board",
            domain="electrical",
            attrs={"outline_width_mm": 32.0, "outline_height_mm": 32.0},
            connector="kicad",
        ),
        _entity(
            "h1",
            "H1",
            kind="component",
            domain="electrical",
            attrs={
                "footprint": "MountingHole:MountingHole_3.2mm_M3",
                "position": {"x": 2.0, "y": 2.0, "rot": None},
            },
            connector="kicad",
        ),
        _entity(
            "j1",
            "J1",
            kind="component",
            domain="electrical",
            attrs={
                "footprint": "Connector_FFC-FPC:Hirose_FH12-24S",
                "position": {"x": 16.0, "y": 30.0, "rot": 90.0},
            },
            connector="kicad",
        ),
        _entity("r1", "R1", kind="component", domain="electrical", attrs={"value": "10k"}),
    ]


def _dims(item: dict[str, object]) -> list[dict[str, object]]:
    dims = item["dimensions"]
    assert isinstance(dims, list)
    return dims


def test_finds_targets_with_confidence_and_reason() -> None:
    payload = to_payload(build_brief(INTENT, _graph()))

    ids = [p["entity_id"] for p in payload["parts"]]
    assert ids[0] == "w1"  # wrist + so101 outranks the bare so101 base
    assert "b1" in ids
    assert "g1" not in ids and "r1" not in ids  # unrelated parts stay out
    wrist = payload["parts"][0]
    assert 0.6 <= wrist["confidence"] <= 0.95
    assert "wrist" in wrist["reason"]
    assert wrist["role"] == "target_part"


def test_electrical_matches_are_modules_and_boards() -> None:
    payload = to_payload(build_brief(INTENT, _graph()))
    roles = {p["entity_id"]: p["role"] for p in payload["parts"]}

    assert roles["c1"] == "module"
    assert roles["p1"] == "board"


def test_every_number_has_provenance() -> None:
    payload = to_payload(build_brief(INTENT, _graph()))

    numbers = [d for p in payload["parts"] for d in _dims(p)]
    numbers += [d for i in payload["interfaces"] for d in _dims(i)]
    numbers += payload["constraints"]
    numbers += payload["stated_dimensions"]
    assert numbers
    for number in numbers:
        assert isinstance(number["value"], int | float)
        assert PROVENANCE.match(str(number["provenance"])), number
    wrist = next(p for p in payload["parts"] if p["entity_id"] == "w1")
    assert {d["name"]: d["provenance"] for d in _dims(wrist)} == {
        "width": "[graph:w1]",
        "height": "[graph:w1]",
    }


def test_user_stated_size_is_labelled_user_not_graph() -> None:
    payload = to_payload(build_brief(INTENT, _graph()))

    stated = {(d["name"], d["value"], d["provenance"]) for d in payload["stated_dimensions"]}
    assert ("size_1", 32.0, "[user]") in stated
    assert ("size_2", 32.0, "[user]") in stated


def test_interfaces_from_kicad_footprints() -> None:
    payload = to_payload(build_brief(INTENT, _graph()))
    by_id = {i["entity_id"]: i for i in payload["interfaces"]}

    hole = by_id["h1"]
    assert hole["kind"] == "mounting_hole"
    dims = {d["name"]: d for d in _dims(hole)}
    assert dims["diameter"]["value"] == 3.2 and dims["diameter"]["unit"] == "mm"
    assert dims["position_x"]["value"] == 2.0 and dims["position_x"]["provenance"] == "[graph:h1]"
    assert by_id["j1"]["kind"] == "connector"
    assert "r1" not in by_id


def test_unknowns_are_listed_with_a_live_tool_never_invented() -> None:
    graph = [_entity("w1", "SO-101 Wrist Roll", attrs={"width_mm": 40.0})]
    payload = to_payload(build_brief(INTENT, graph))

    unknowns = payload["unknowns"]
    assert unknowns, "a wrist with no hole data must leave unknowns"
    for unknown in unknowns:
        assert unknown["measure_with"] or unknown["ask_user"], unknown
        assert all(t.startswith("freecad.") for t in unknown["measure_with"])
    names = {u["name"] for u in unknowns}
    assert "mounting_interface" in names
    assert any(u.get("subject") == "w1" for u in unknowns)
    # the unmeasured hole pattern is absent from the numbers, not guessed
    assert payload["interfaces"] == []
    assert "fastener_size" in names


def test_measure_tools_are_the_freecad_reads() -> None:
    graph = [_entity("w1", "SO-101 Wrist Roll")]
    payload = to_payload(build_brief(INTENT, graph))
    tools = {t for u in payload["unknowns"] for t in u["measure_with"]}

    assert "freecad.inspect_step" in tools and "freecad.measure" in tools


def test_no_matching_part_is_an_explicit_unknown() -> None:
    payload = to_payload(build_brief(INTENT, [_entity("g1", "Gripper Jaw")]))

    assert payload["parts"] == []
    assert "target_part" in {u["name"] for u in payload["unknowns"]}


def test_empty_graph_and_empty_intent_do_not_crash() -> None:
    assert to_payload(build_brief(INTENT, []))["parts"] == []
    assert to_payload(build_brief("", _graph()))["parts"] == []


def test_constraints_are_labelled_defaults() -> None:
    payload = to_payload(build_brief(INTENT, _graph()))

    names = {c["name"] for c in payload["constraints"]}
    assert {"fit_clearance", "print_hole_oversize", "min_wall"} <= names
    assert all(c["provenance"] == "[default]" for c in payload["constraints"])


def test_named_fastener_becomes_a_default_clearance_hole() -> None:
    payload = to_payload(build_brief("bracket with M3 screws for the SO-101 wrist", _graph()))

    constraint = next(c for c in payload["constraints"] if c["name"] == "m3_clearance_hole")
    assert constraint["value"] == 3.4 and constraint["provenance"] == "[default]"
    assert "fastener_size" not in {u["name"] for u in payload["unknowns"]}


def test_cad_tool_follows_connected_source_and_defaults_to_freecad() -> None:
    assert build_brief(INTENT, _graph()).cad_tool == "freecad"
    onshape = [_entity("w1", "SO-101 Wrist Roll", connector="onshape")]
    brief = build_brief(INTENT, onshape)

    assert brief.cad_tool == "onshape"
    payload = to_payload(brief)
    tools = {t for u in payload["unknowns"] for t in u["measure_with"]}
    assert tools and all(t.startswith("onshape.") for t in tools)


def test_procedure_names_the_loop() -> None:
    text = " ".join(to_payload(build_brief(INTENT, _graph()))["procedure"])

    for word in ("DesignPlan", "check_clearance", "get_view", "measure"):
        assert word in text


def test_non_mm_and_non_numeric_attrs_are_not_dimensions() -> None:
    graph = [
        _entity(
            "w1",
            "SO-101 Wrist",
            attrs={"width": 40.0, "height_mm": "tall", "depth_mm": True, "length_mm": float("nan")},
        )
    ]
    payload = to_payload(build_brief(INTENT, graph))

    assert _dims(payload["parts"][0]) == []


def test_output_is_bounded_and_json_native() -> None:
    graph = [_entity(f"e{i}", f"SO-101 Wrist {i}" + "x" * 500) for i in range(200)]
    payload = to_payload(build_brief(INTENT, graph))

    assert len(payload["parts"]) <= 8
    assert all(len(p["name"]) <= 120 for p in payload["parts"])
    assert len(json.dumps(payload)) < 12_000


def test_control_characters_are_stripped_from_names() -> None:
    graph = [_entity("w1", "SO-101\x00 Wrist\n‮Roll")]
    name = to_payload(build_brief(INTENT, graph))["parts"][0]["name"]

    assert "\x00" not in name and "\n" not in name and "‮" not in name


def test_a_cad_tool_the_user_names_wins_over_the_connected_source() -> None:
    """Live finding: "Design ... in FreeCAD" on a project with an Onshape source made SOL ask
    whether to continue in Onshape. The user's own words choose the tool."""
    onshape_graph = [_entity("w1", "SO-101 Wrist Roll", connector="onshape")]

    assert build_brief("Design a wrist mount in FreeCAD", onshape_graph).cad_tool == "freecad"
    assert build_brief("make the bracket in onshape", _graph()).cad_tool == "onshape"
    # Naming both is not a choice; the connected source decides as before.
    both = "port the FreeCAD mount to Onshape"
    assert build_brief(both, onshape_graph).cad_tool == "onshape"


def test_a_described_board_gets_a_stated_default_thickness_not_a_question() -> None:
    """Live finding: SOL stopped to ask a camera board's thickness. A board or module the user
    describes gets the standard 1.6 mm PCB thickness as a [default] it states, not a blocker."""
    intent = "a mount that holds a 32x32 mm UVC camera board on the SO-101 wrist with M3 screws"

    payload = to_payload(build_brief(intent, [_entity("w1", "SO-101 Wrist Roll")]))

    assert "module_thickness" not in {u["name"] for u in payload["unknowns"]}
    pcb = next(c for c in payload["constraints"] if c["name"] == "pcb_thickness")
    assert pcb["value"] == 1.6 and pcb["provenance"] == "[default]"


def test_an_undescribed_module_still_asks_for_its_thickness() -> None:
    payload = to_payload(build_brief("a 40x20 mm holder for the SO-101 wrist", []))

    assert "module_thickness" in {u["name"] for u in payload["unknowns"]}
    assert "pcb_thickness" not in {c["name"] for c in payload["constraints"]}


def test_the_pcb_default_carries_its_own_note() -> None:
    payload = to_payload(build_brief("an enclosure for the camera board", []))

    pcb = next(c for c in payload["constraints"] if c["name"] == "pcb_thickness")
    assert "PCB" in pcb["note"]


def test_the_procedure_keeps_reads_in_the_chosen_tool() -> None:
    """Live finding: designing in FreeCAD, SOL also called onshape.list_parts on the project's
    Onshape source (Onshape calls spend a yearly quota). The procedure names one tool's reads."""
    freecad = " ".join(to_payload(build_brief("a mount in FreeCAD", _graph()))["procedure"])
    onshape_graph = [_entity("w1", "SO-101 Wrist Roll", connector="onshape")]
    onshape = " ".join(to_payload(build_brief(INTENT, onshape_graph))["procedure"])

    assert "Use only the freecad CAD tools" in freecad and "onshape" not in freecad
    assert "Use only the onshape CAD tools" in onshape


def test_the_procedure_reads_a_board_to_fit_from_the_eda_tool() -> None:
    """Live finding (enclosure rehearsal): "use only the freecad tools" made SOL hesitate before
    the KiCad read an enclosure needs. Mechanical parts stay in one CAD tool; a PCB the design
    must fit is read live from the EDA tool."""
    steps = " ".join(
        to_payload(build_brief("an enclosure for our camera-adapter board", []))["procedure"]
    )

    assert "kicad.get_board_geometry" in steps


def test_the_procedure_dry_runs_the_plan_before_the_one_card() -> None:
    """ADR-046 item 6: SOL checks interference and sketches itself before the person sees a card."""
    steps = to_payload(build_brief("a mount in FreeCAD", _graph()))["procedure"]
    dry = next(i for i, s in enumerate(steps) if "design.dry_run" in s)
    card = next(i for i, s in enumerate(steps) if "Call freecad.build_design once" in s)

    assert dry < card
    assert "interference" in steps[dry]


def test_a_board_fit_is_checked_against_a_reference_body() -> None:
    """Live finding (enclosure take): without the PCB modelled in the plan, standoffs landed 30 mm
    apart for a board whose holes are 28 mm apart, and the dry run could not see it."""
    steps = " ".join(
        to_payload(build_brief("an enclosure for our camera-adapter board", []))["procedure"]
    )

    assert "reference body" in steps and "mounting holes" in steps


def test_an_edit_that_carries_nothing_asks_for_no_module_thickness() -> None:
    """Live finding (SOLUSDEV-331 part edit): adding pad holes to the SO-101 Moving Jaw, SOL
    asked the pad's thickness and said itself it changed nothing. Only a design that carries a
    module (a mount, holder, case...) has a module thickness to ask about."""
    intent = (
        "Edit the SO-101 Moving Jaw: add two M3 clearance holes, 12 mm apart, through the flat "
        "gripping face so I can bolt on a TPU fingertip pad."
    )

    payload = to_payload(build_brief(intent, [_entity("j1", "SO-101 Moving Jaw")]))

    assert "module_thickness" not in {u["name"] for u in payload["unknowns"]}


def test_a_camera_mount_still_asks_for_the_module_thickness() -> None:
    payload = to_payload(build_brief("a camera mount for the SO-101 wrist", []))

    assert "module_thickness" in {u["name"] for u in payload["unknowns"]}


def test_onshape_designs_go_through_one_plan_dry_run_and_build() -> None:
    """SOLUSDEV-331 (ADR-047): Onshape gets the same plan loop as FreeCAD, not the per-feature
    authoring tools; the dry run names its CAD because both design tools can be live."""
    onshape = [_entity("w1", "SO-101 Wrist Roll", connector="onshape")]
    text = " ".join(to_payload(build_brief(INTENT, onshape))["procedure"])

    assert "onshape.inspect_part_studio" in text
    assert 'design.dry_run with cad "onshape"' in text
    assert "Call onshape.build_design once" in text
    assert "authoring tools" not in text


def test_the_procedure_asks_only_what_no_standard_default_settles() -> None:
    """SOLUSDEV-332: every ask_user unknown was a question card before the one plan card. A
    standard default (a clearance hole, a board thickness) is stated and shown on the plan card
    instead; only a question with no default (which part it attaches to) is asked."""
    text = " ".join(to_payload(build_brief(INTENT, _graph()))["procedure"])
    assert "Ask the user about every unknown" not in text
    assert "standard default" in text
    assert "plan card" in text


def test_the_procedure_says_how_a_part_must_sit_on_the_part_it_mounts_to() -> None:
    # SOLUSDEV-332: plates whose screw holes met solid SO-101 wrist material.
    from solus_api.agent.design.brief import _TOOLSETS, _procedure

    text = " ".join(_procedure("freecad", _TOOLSETS["freecad"]))
    assert "coaxial with those holes" in text and "flush on that face" in text
    assert "fit problem" in text and "refused at the build" in text
