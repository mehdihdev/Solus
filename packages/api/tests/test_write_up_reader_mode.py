"""SOLUSDEV-330 P4 review round 1 (S4.4): a stored write-up is read in the READER's SOL mode.

The fixed Guide line a block ends with (`GUIDE_LINES`, no fact cited) follows the reader: an
Expert reader of a Guide write-up gets none, a Guide reader of an Expert write-up gets one a
present block within its bound, and the answer states the reader's mode. Model-made prose stays
as written; a line citing facts is never taken for a Guide line. A mode difference alone is never
`trimmed`. `shown_write_up` with no `sol_mode` keeps the stored lines and mode (the stopped
notice's preset strips the Guide lines itself and reads the same either way).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs.recording_types import RunWriteUp, WriteUpLine
from solus_api.livebench.runs.write_up import writing_stamp
from solus_api.livebench.runs.write_up_plan import GUIDE_LINES, fixed_write_up, shown_write_up
from solus_api.models import SolMode
from solus_api.routers.sol_bench_notice import _bn_preset
from sqlalchemy.ext.asyncio import AsyncSession
from test_write_up import _twu_file, _twu_mode, _twu_part, _TwuRig
from test_write_up import twu as twu
from test_write_up_plan import AT, BOUNDS, _twp_shown_rig

_GUIDES = set(GUIDE_LINES.values())


def _wrm_read(written: RunWriteUp, sol_mode: str | None) -> dict[str, Any]:
    """The whole write-up as a reader who may read all of it reads it."""
    finding = {line.finding_id for line in written.blocks.findings if line.finding_id}
    return shown_write_up(
        written,
        hidden=frozenset(),
        findings=frozenset(finding),
        compared_readable=True,
        sol_mode=sol_mode,
    )


def _wrm_texts(shown: dict[str, Any], block: str) -> list[str]:
    return [line["text"] for line in shown["blocks"][block] or []]


def test_an_expert_reader_of_a_guide_write_up_gets_no_guide_line() -> None:
    plan, _, _ = _twp_shown_rig()
    written = fixed_write_up(plan, sol_mode="guide", at=AT)

    shown = _wrm_read(written, "expert")

    assert shown["sol_mode"] == "expert" and shown["trimmed"] is False
    expert = fixed_write_up(plan, sol_mode="expert", at=AT)
    for block in plan.blocks:
        texts = _wrm_texts(shown, block)
        assert not set(texts) & _GUIDES, block
        assert texts == [line.text for line in getattr(expert.blocks, block)][: len(texts)]


def test_a_guide_reader_of_an_expert_write_up_gets_one_guide_line_a_block() -> None:
    plan, _, _ = _twp_shown_rig()
    written = fixed_write_up(plan, sol_mode="expert", at=AT)

    shown = _wrm_read(written, "guide")

    assert shown["sol_mode"] == "guide" and shown["trimmed"] is False
    assert shown == {**_wrm_read(fixed_write_up(plan, sol_mode="guide", at=AT), None)}
    for block in plan.blocks:
        texts = _wrm_texts(shown, block)
        assert texts[-1] == GUIDE_LINES[block] and len(texts) <= BOUNDS[block], block
        assert texts.count(GUIDE_LINES[block]) == 1


def test_no_mode_keeps_the_stored_lines_and_mode() -> None:
    plan, _, _ = _twp_shown_rig()
    written = fixed_write_up(plan, sol_mode="guide", at=AT)

    assert _wrm_read(written, None) == {**written.model_dump(mode="json"), "trimmed": False}


def test_a_line_citing_facts_is_never_taken_for_a_guide_line() -> None:
    plan, _, _ = _twp_shown_rig()
    fixed = fixed_write_up(plan, sol_mode="expert", at=AT)
    cited = WriteUpLine(text=GUIDE_LINES["what_happened"], fact_ids=["f1"])
    happened = [cited, *fixed.blocks.what_happened[:2]]
    blocks = fixed.blocks.model_copy(update={"what_happened": happened})
    written = fixed.model_copy(update={"model_made": True, "blocks": blocks})

    shown = _wrm_read(written, "expert")

    assert shown["blocks"]["what_happened"][0] == cited.model_dump(mode="json")
    assert len(shown["blocks"]["what_happened"]) == 3


def test_a_writing_stamp_read_in_guide_mode_gains_no_line() -> None:
    stamp = writing_stamp("expert", AT)

    shown = _wrm_read(stamp, "guide")

    assert shown["blocks"]["what_happened"] == [] and shown["blocks"]["findings"] == []
    assert shown["sol_mode"] == "guide" and shown["trimmed"] is False


def test_the_stopped_notices_preset_reads_the_same_either_way() -> None:
    plan, _, _ = _twp_shown_rig()
    written = fixed_write_up(plan, sol_mode="guide", at=AT)

    for guide in (True, False):
        stored = _bn_preset(_wrm_read(written, None), 2, guide=guide).text
        expert = _bn_preset(_wrm_read(written, "expert"), 2, guide=guide).text
        assert stored == expert, guide


async def test_the_detail_reads_the_write_up_in_each_readers_mode(
    twu: _TwuRig,
    db: AsyncSession,
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Alice (Guide) records; Bob (Expert) reads it with no Guide line, she with hers."""
    run_id = await _twu_file(twu, db, [await _twu_part(twu, db, "elbow")])
    await _twu_mode(db, twu.alice, SolMode.GUIDE)
    await twu.write(twu.writer(None), run_id)
    url = twu.team.url("bench", "runs", str(run_id))

    his = (await client.get(url, headers=bob_headers)).json()["data"]["write_up"]
    hers = (await client.get(url, headers=alice_headers)).json()["data"]["write_up"]

    assert (his["sol_mode"], his["trimmed"]) == ("expert", False)
    assert not set(_wrm_texts(his, "what_happened")) & _GUIDES
    assert (hers["sol_mode"], hers["trimmed"]) == ("guide", False)
    assert _wrm_texts(hers, "what_happened")[-1] == GUIDE_LINES["what_happened"]
    assert _wrm_texts(hers, "what_happened")[:-1] == _wrm_texts(his, "what_happened")
