"""SOLUSDEV-330 P7-05 — the look (`agent/vision/bench_look.py`, P7 spec 1.4 and 1.5): one look is
ONE metered VISUAL_LOG call through the real gateway, on a replay adapter keyed by the provider the
shipped config routes VISUAL_LOG at STANDARD to (no network, no real model), billed to a funded
user, with no Redis. The query is the Solus-authored constant, the mode's line and one fenced data
block; the answer is read through `parse_look_answer`; every failure is an outcome, never a
raise."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import pytest
from PIL import Image
from solus_api.agent.modes import ActionMode
from solus_api.agent.turn_budget import TurnBudget
from solus_api.agent.turn_context import PerceptionTurn
from solus_api.agent.turn_limits import turn_limits
from solus_api.agent.vision import bench_look
from solus_api.agent.vision.bench_look import (
    LOOK_EXPERT_LINE,
    LOOK_GUIDE_LINE,
    LOOK_PROMPT,
    LookCaller,
)
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.livebench.looks import look_types
from solus_api.livebench.looks.look_types import (
    LOOK_BLOCK_MAX_CHARS,
    LOOK_MAX_TOKENS,
    LOOK_STILL_MAX_BYTES,
    WATCH_STILL_MAX_BYTES,
    WATCH_STILLS_PER_LOOK,
    LookRequest,
    LookResult,
    LookStill,
    OfferedPart,
    ScanNumbers,
)
from solus_api.models import CreditLedger, CreditTxnType, SolMode
from solus_api.orchestration.enums import Complexity, RouteType
from solus_api.orchestration.gates import (
    FrequencyCapExceededError,
    InsufficientCreditsError,
    TrialCapReachedError,
    TrialExpiredError,
)
from solus_api.orchestration.gateway import Completion, complete, default_orchestration_config
from solus_api.orchestration.providers import ImageBlock, ToolConversation, ToolUse, Usage
from solus_api.orchestration.retry import CircuitOpenError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_gateway_purpose import _funded_user, gateway_calls

LOGGER: Final = "solus.agent.vision.bench_look"
NO_CONCERN: Final = json.dumps({"sees": "The arm rests on its stand.", "concern": None})
#: A value `redact_text` masks after `api_key=` / `password=` (a placeholder, never a secret).
MASKED: Final = "placeholder-value"
type Maker = async_sessionmaker[AsyncSession]
type CompleteFn = Callable[..., Awaitable[Completion]]


def _tbl_provider() -> str:
    """The provider the shipped config's `visual_standard` role names (the VISUAL_LOG route)."""
    config = default_orchestration_config()
    return next(e.provider for e in config.catalog if "visual_standard" in e.roles)


PROVIDER: Final = _tbl_provider()


def _tbl_jpeg(color: tuple[int, int, int] = (40, 80, 120)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 36), color).save(buffer, "JPEG", quality=75)
    return buffer.getvalue()


def _tbl_still(at_us: int = 1_000_000, jpeg: bytes | None = None) -> LookStill:
    return LookStill(at_us=at_us, jpeg=jpeg or _tbl_jpeg(), width=64, height=36)


def _tbl_part(label: str, name: str) -> OfferedPart:
    return OfferedPart(label=label, part_id=uuid.uuid4(), name=name)


def _tbl_request(user_id: uuid.UUID, **changes: Any) -> LookRequest:
    camera = _tbl_part("P1", "wrist_cam")
    request = LookRequest(
        project_id=uuid.uuid4(),
        team_id=uuid.uuid4(),
        billed_user=user_id,
        bucket=uuid.uuid4(),
        recorded=False,
        recording_run=None,
        camera=camera,
        offered=(camera, _tbl_part("P2", "shoulder servo")),
        moment=datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC),
        stills=(_tbl_still(0), _tbl_still(1_000_000), _tbl_still(2_000_000)),
        numbers={"P2": {"current": (2.41, "A", 120)}},
        scan=None,
        question="Is the cable clear of the wheel?",
        trigger="asked",
        root_id=uuid.uuid4(),
    )
    return replace(request, **changes)


@dataclass
class _TblSent:
    query: str
    images: tuple[ImageBlock, ...]
    conversation: ToolConversation | None
    max_tokens: int


@dataclass
class _TblAdapter:
    """A provider adapter that replays `answer` with fixed usage; it can hang or raise instead."""

    answer: str = NO_CONCERN
    hang: bool = False
    raises: BaseException | None = None
    sent: list[_TblSent] = field(default_factory=list)

    async def stream(
        self,
        model_name: str,
        query: str,
        *,
        max_tokens: int,
        images: Sequence[ImageBlock] | None = None,
        conversation: ToolConversation | None = None,
        reasoning_effort: str | None = None,
        show_thinking: bool = False,
    ) -> AsyncIterator[str | ToolUse | Usage]:
        self.sent.append(_TblSent(query, tuple(images or ()), conversation, max_tokens))
        if self.hang:
            await asyncio.sleep(30)
        if self.raises is not None:
            raise self.raises
        yield self.answer
        yield Usage(tokens_in=120, tokens_out=80)


@dataclass
class _TblGateway:
    """The real gateway's `complete`, each call's query and keywords kept."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, query: str, **kwargs: Any) -> Completion:
        self.calls.append({"query": query, **kwargs})
        return await complete(query, **kwargs)


def _tbl_raising(error: BaseException) -> CompleteFn:
    async def raising(query: str, **kwargs: Any) -> Completion:
        raise error

    return raising


def _tbl_caller(maker: Maker, adapter: _TblAdapter, fn: CompleteFn | None = None) -> LookCaller:
    return LookCaller(
        fn or _TblGateway(),
        maker,
        InMemorySecretStore(),
        None,
        None,
        adapters={PROVIDER: adapter},
    )


def _tbl_turn(max_model_calls: int = 6, refused: str | None = None) -> PerceptionTurn:
    budget = TurnBudget(replace(turn_limits(ActionMode.DO), max_model_calls=max_model_calls))
    budget.note_model_call()  # the round that proposed the call
    return PerceptionTurn(budget, renders_refused=refused)


async def _tbl_look(
    caller: LookCaller,
    request: LookRequest,
    *,
    turn: PerceptionTurn | None = None,
    turn_id: uuid.UUID | None = None,
    mode: SolMode = SolMode.GUIDE,
    timeout_s: float = 10.0,
    look_id: uuid.UUID | None = None,
) -> LookResult:
    return await caller.run_look(
        request, turn=turn, turn_id=turn_id, mode=mode, timeout_s=timeout_s, look_id=look_id
    )


def _tbl_block(query: str) -> dict[str, Any]:
    """The JSON of the query's one fenced block (line 4: prompt, mode, fence, body, close)."""
    lines = query.split("\n")
    assert len(lines) == 5 and lines[2].startswith("<<<SOLUS-DATA ")
    assert lines[2].endswith(" kind=bench_look>>>") and lines[4].startswith("<<<END-SOLUS-DATA ")
    parsed: dict[str, Any] = json.loads(lines[3])
    return parsed


async def _tbl_usage(maker: Maker, user_id: uuid.UUID) -> list[dict[str, Any]]:
    async with maker() as db:
        rows = await db.scalars(
            select(CreditLedger).where(
                CreditLedger.user_id == user_id, CreditLedger.type == CreditTxnType.USAGE
            )
        )
        return [dict(row.attrs) for row in rows]


@pytest.fixture
def maker(engine: AsyncEngine) -> Maker:
    return async_sessionmaker(engine, expire_on_commit=False)


async def test_one_look_is_one_visual_log_call_billed_and_ledgered(
    maker: Maker, db: AsyncSession
) -> None:
    user_id = await _funded_user(db)
    adapter, gateway = _TblAdapter(), _TblGateway()
    request, turn_id = _tbl_request(user_id), uuid.uuid4()

    result = await _tbl_look(_tbl_caller(maker, adapter, gateway), request, turn_id=turn_id)

    assert result == LookResult("looked", "The arm rests on its stand.", None, 3, True)
    assert len(gateway.calls) == 1 and len(adapter.sent) == 1
    call = gateway.calls[0]
    assert call["purpose"] == "look"
    assert call["type"] is RouteType.VISUAL_LOG and call["complexity"] is Complexity.STANDARD
    assert call["max_tokens"] == LOOK_MAX_TOKENS == 1500
    assert call["turn_id"] == turn_id and call["project_id"] == request.project_id
    assert call["user_id"] == user_id and "conversation" not in call
    sent = adapter.sent[0]
    assert sent.conversation is None and sent.max_tokens == LOOK_MAX_TOKENS
    assert [image.media_type for image in sent.images] == ["image/jpeg"] * 3
    assert [image.data for image in sent.images] == [still.jpeg for still in request.stills]
    assert all(len(image.data) <= LOOK_STILL_MAX_BYTES for image in sent.images)
    [attrs] = await _tbl_usage(maker, user_id)
    assert attrs["purpose"] == "look"
    assert attrs["project_id"] == str(request.project_id)
    assert attrs["turn_id"] == str(turn_id)


async def test_outside_a_turn_the_ledger_row_names_no_turn(maker: Maker, db: AsyncSession) -> None:
    user_id = await _funded_user(db)
    result = await _tbl_look(_tbl_caller(maker, _TblAdapter()), _tbl_request(user_id))
    assert result.outcome == "looked" and result.called
    [attrs] = await _tbl_usage(maker, user_id)
    assert attrs["purpose"] == "look" and attrs.get("turn_id") is None


@pytest.mark.parametrize(
    ("mode", "line"), [(SolMode.GUIDE, LOOK_GUIDE_LINE), (SolMode.EXPERT, LOOK_EXPERT_LINE)]
)
async def test_the_query_is_the_constant_the_mode_line_and_one_block(
    maker: Maker, db: AsyncSession, mode: SolMode, line: str
) -> None:
    user_id = await _funded_user(db)
    adapter = _TblAdapter()
    scan = ScanNumbers(closest_m=0.35, bearing_deg=12.0, sectors_m=(0.35,) + (None,) * 11)
    request = _tbl_request(user_id, scan=scan, trigger="finding")

    await _tbl_look(_tbl_caller(maker, adapter), request, mode=mode)

    query = adapter.sent[0].query
    assert query.startswith(LOOK_PROMPT + "\n" + line + "\n<<<SOLUS-DATA ")
    block = _tbl_block(query)
    assert block == {
        "camera": "P1",
        "parts": {"P1": "wrist_cam", "P2": "shoulder servo"},
        "moment": "2026-11-22T12:00:00+00:00",
        "trigger": "finding",
        "numbers": {"P2": {"current": [2.41, "A", 120]}},
        "scan": {"closest_m": 0.35, "bearing_deg": 12.0, "sectors_m": [0.35] + [None] * 11},
        "question": "Is the cable clear of the wheel?",
    }


async def test_no_scan_is_said_and_no_question_is_null(maker: Maker, db: AsyncSession) -> None:
    adapter = _TblAdapter()
    request = _tbl_request(await _funded_user(db), question=None, trigger="cadence")
    await _tbl_look(_tbl_caller(maker, adapter), request)
    block = _tbl_block(adapter.sent[0].query)
    assert block["scan"] == "no scan" and block["question"] is None
    assert block["trigger"] == "cadence"


async def test_names_and_the_question_ride_only_inside_the_fence_redacted(
    maker: Maker, db: AsyncSession
) -> None:
    adapter = _TblAdapter()
    camera = _tbl_part("P1", f"wrist_cam api_key={MASKED}\nsecond line")
    question = f"Why is it dark? password={MASKED} " + "x" * 400
    request = _tbl_request(
        await _funded_user(db), camera=camera, offered=(camera,), question=question, numbers={}
    )

    await _tbl_look(_tbl_caller(maker, adapter), request)

    query = adapter.sent[0].query
    assert MASKED not in query
    instructions = query.split("\n<<<SOLUS-DATA ")[0]
    assert "wrist_cam" not in instructions and "dark" not in instructions
    block = _tbl_block(query)
    assert block["parts"] == {"P1": "wrist_cam api_key=[REDACTED] second line"}
    assert block["question"].startswith("Why is it dark? password=[REDACTED]")
    assert len(block["question"]) <= 300


async def test_a_concern_on_an_offered_label_with_grounded_numbers_is_raised(
    maker: Maker, db: AsyncSession
) -> None:
    answer = json.dumps(
        {"sees": "A cable hangs by the hub.", "concern": {"part": "P2", "what": "Draws 2.4 A."}}
    )
    result = await _tbl_look(
        _tbl_caller(maker, _TblAdapter(answer)), _tbl_request(await _funded_user(db))
    )
    assert result.outcome == "raised" and result.called
    assert result.concern is not None and result.concern.part == "P2"
    assert result.sees == "A cable hangs by the hub."


async def test_a_concern_with_an_ungrounded_number_is_dropped(
    maker: Maker, db: AsyncSession
) -> None:
    answer = json.dumps(
        {"sees": "A cable hangs by the hub.", "concern": {"part": "P2", "what": "Draws 9.7 A."}}
    )
    result = await _tbl_look(
        _tbl_caller(maker, _TblAdapter(answer)), _tbl_request(await _funded_user(db))
    )
    assert result == LookResult("looked", "A cable hangs by the hub.", None, 3, True)


async def test_a_scan_number_grounds_a_concern(maker: Maker, db: AsyncSession) -> None:
    answer = json.dumps(
        {"sees": "Close wall.", "concern": {"part": "P1", "what": "Wall 0.35 m ahead."}}
    )
    scan = ScanNumbers(closest_m=0.35, bearing_deg=None, sectors_m=(None,) * 12)
    request = _tbl_request(await _funded_user(db), scan=scan)
    result = await _tbl_look(_tbl_caller(maker, _TblAdapter(answer)), request)
    assert result.outcome == "raised"


async def test_an_answer_outside_the_shape_is_unreadable_once(
    maker: Maker, db: AsyncSession
) -> None:
    adapter, gateway = _TblAdapter("ok"), _TblGateway()
    request = _tbl_request(await _funded_user(db))
    result = await _tbl_look(_tbl_caller(maker, adapter, gateway), request)
    assert result == LookResult("unreadable", None, None, 3, True)
    assert len(gateway.calls) == 1 and len(adapter.sent) == 1


async def test_a_watch_look_sends_up_to_ten_small_stills(maker: Maker, db: AsyncSession) -> None:
    adapter = _TblAdapter()
    stills = tuple(_tbl_still(i * 500_000) for i in range(WATCH_STILLS_PER_LOOK + 2))
    request = _tbl_request(await _funded_user(db), stills=stills, watch=True, trigger="watch")
    result = await _tbl_look(_tbl_caller(maker, adapter), request)
    images = adapter.sent[0].images
    assert len(images) == WATCH_STILLS_PER_LOOK == 10 and result.stills == 10
    assert all(len(image.data) <= WATCH_STILL_MAX_BYTES for image in images)


async def test_more_than_three_stills_send_three_and_oversized_ones_are_dropped(
    maker: Maker, db: AsyncSession
) -> None:
    adapter = _TblAdapter()
    big = _tbl_still(5, b"\xff\xd8" + b"0" * LOOK_STILL_MAX_BYTES)
    stills = (big, *(_tbl_still(i) for i in range(4)))
    request = _tbl_request(await _funded_user(db), stills=stills)
    result = await _tbl_look(_tbl_caller(maker, adapter), request)
    assert result.stills == 3
    assert [image.data for image in adapter.sent[0].images] == [s.jpeg for s in stills[1:4]]


async def test_no_still_is_no_picture_and_no_call(maker: Maker, db: AsyncSession) -> None:
    adapter, gateway, turn = _TblAdapter(), _TblGateway(), _tbl_turn()
    request = _tbl_request(await _funded_user(db), stills=())
    caller = _tbl_caller(maker, adapter, gateway)
    result = await _tbl_look(caller, request, turn=turn, turn_id=uuid.uuid4())
    assert result == LookResult("no_picture", None, None, 0, False)
    assert gateway.calls == [] and turn.budget.model_calls == 1


async def test_a_turn_that_refused_pixels_makes_no_call_and_notes_nothing(
    maker: Maker, db: AsyncSession
) -> None:
    gateway, turn = _TblGateway(), _tbl_turn(refused="counts come from the graph")
    result = await _tbl_look(
        _tbl_caller(maker, _TblAdapter(), gateway),
        _tbl_request(await _funded_user(db)),
        turn=turn,
        turn_id=uuid.uuid4(),
    )
    assert result == LookResult("pixels_refused", None, None, 0, False)
    assert gateway.calls == [] and turn.budget.model_calls == 1


async def test_a_bound_turn_with_no_turn_id_fails_with_no_call(
    maker: Maker, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    gateway, turn = _TblGateway(), _tbl_turn()
    caller, request = _tbl_caller(maker, _TblAdapter(), gateway), _tbl_request(uuid.uuid4())
    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = await _tbl_look(caller, request, turn=turn)
    assert result == LookResult("failed", None, None, 0, False)
    assert gateway.calls == [] and turn.budget.model_calls == 1
    assert any("no turn id" in record.getMessage() for record in caplog.records)


async def test_the_turn_call_is_taken_first(maker: Maker, db: AsyncSession) -> None:
    turn = _tbl_turn(max_model_calls=6)
    result = await _tbl_look(
        _tbl_caller(maker, _TblAdapter()),
        _tbl_request(await _funded_user(db)),
        turn=turn,
        turn_id=uuid.uuid4(),
    )
    assert result.outcome == "looked" and turn.budget.model_calls == 2


async def test_a_turn_with_only_its_closing_call_left_makes_no_call(
    maker: Maker, db: AsyncSession
) -> None:
    gateway, turn = _TblGateway(), _tbl_turn(max_model_calls=2)
    result = await _tbl_look(
        _tbl_caller(maker, _TblAdapter(), gateway),
        _tbl_request(await _funded_user(db)),
        turn=turn,
        turn_id=uuid.uuid4(),
    )
    assert result == LookResult("turn_budget", None, None, 0, False)
    assert gateway.calls == [] and turn.budget.model_calls == 1


async def test_a_frequency_cap_is_rate_limited_with_its_retry_after(maker: Maker) -> None:
    caller = _tbl_caller(maker, _TblAdapter(), _tbl_raising(FrequencyCapExceededError(17)))
    result = await _tbl_look(caller, _tbl_request(uuid.uuid4()))
    assert result == LookResult("rate_limited", None, None, 3, False, retry_after_s=17)


@pytest.mark.parametrize(
    "error",
    [TrialCapReachedError(cap=10, spend=10), TrialExpiredError(None), InsufficientCreditsError()],
)
async def test_each_402_is_budget(maker: Maker, error: Exception) -> None:
    caller = _tbl_caller(maker, _TblAdapter(), _tbl_raising(error))
    result = await _tbl_look(caller, _tbl_request(uuid.uuid4()))
    assert result == LookResult("budget", None, None, 3, False)


async def test_an_open_circuit_is_breaker(maker: Maker) -> None:
    caller = _tbl_caller(maker, _TblAdapter(), _tbl_raising(CircuitOpenError("open")))
    result = await _tbl_look(caller, _tbl_request(uuid.uuid4()))
    assert result == LookResult("breaker", None, None, 3, False)


async def test_a_real_frequency_cap_from_the_gateway_is_rate_limited(
    maker: Maker, db: AsyncSession
) -> None:
    user_id = await _funded_user(db)
    caller = _tbl_caller(maker, _TblAdapter())
    outcomes = [(await _tbl_look(caller, _tbl_request(user_id))).outcome for _ in range(21)]
    assert outcomes[:20] == ["looked"] * 20
    assert outcomes[20] == "rate_limited"


async def test_a_provider_past_the_timeout_is_timed_out_and_usage_unknown(
    maker: Maker, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    look_id = uuid.uuid4()
    caller = _tbl_caller(maker, _TblAdapter(hang=True))
    request = _tbl_request(await _funded_user(db))
    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = await _tbl_look(caller, request, timeout_s=0.2, look_id=look_id)
    assert result == LookResult("timed_out", None, None, 3, True)
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    unknown = [line for line in lines if "usage unknown" in line]
    assert len(unknown) == 1 and str(look_id) in unknown[0]


async def test_a_provider_error_fails_with_its_class_name_logged_only(
    maker: Maker, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caller = _tbl_caller(maker, _TblAdapter(raises=RuntimeError("secret pixels")))
    request = _tbl_request(await _funded_user(db))
    with caplog.at_level(logging.DEBUG):
        result = await _tbl_look(caller, request)
    assert result == LookResult("failed", None, None, 3, True)
    assert "secret pixels" not in caplog.text
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    # The gateway wraps a provider's raise in its own error class: that class name is logged.
    unknown = [line for line in lines if "usage unknown" in line]
    assert len(unknown) == 1 and "(ProviderError)" in unknown[0]


class _TblBoom(BaseException):
    """A BaseException that is not cancellation."""


@pytest.mark.parametrize("error", [_TblBoom("secret pixels"), ValueError("secret pixels")])
async def test_run_look_never_raises(maker: Maker, error: BaseException) -> None:
    caller = _tbl_caller(maker, _TblAdapter(), _tbl_raising(error))
    result = await _tbl_look(caller, _tbl_request(uuid.uuid4()))
    assert result == LookResult("failed", None, None, 3, True)


async def test_cancellation_is_not_swallowed(maker: Maker) -> None:
    caller = _tbl_caller(maker, _TblAdapter(), _tbl_raising(asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await _tbl_look(caller, _tbl_request(uuid.uuid4()))


@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit(1), GeneratorExit()])
async def test_an_interrupt_or_an_exit_is_not_swallowed(maker: Maker, error: BaseException) -> None:
    """ "Never raises" is about what a call can do, not about the process being told to stop."""
    caller = _tbl_caller(maker, _TblAdapter(), _tbl_raising(error))
    with pytest.raises(type(error)):
        await _tbl_look(caller, _tbl_request(uuid.uuid4()))


async def test_a_block_past_its_cap_drops_numbers_from_the_last_label(
    maker: Maker, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    adapter = _TblAdapter()
    labels = ("P1", "P2", "P3")
    offered = tuple(_tbl_part(label, f"part {label}") for label in labels)
    numbers: Mapping[str, Mapping[str, tuple[float, str, int]]] = {
        label: {f"signal_{i:02d}_{'x' * 40}": (float(i), "V", 10) for i in range(64)}
        for label in labels
    }
    request = _tbl_request(
        await _funded_user(db), camera=offered[0], offered=offered, numbers=numbers
    )
    with caplog.at_level(logging.INFO, logger=LOGGER):
        await _tbl_look(_tbl_caller(maker, adapter), request)
    body = adapter.sent[0].query.split("\n")[3]
    assert len(body) <= LOOK_BLOCK_MAX_CHARS
    kept = json.loads(body)["numbers"]
    assert "P1" in kept and "P3" not in kept
    assert any("dropped" in r.getMessage() for r in caplog.records if r.name == LOGGER)


_TBL_WIDE: Final = "\U0001f600"  # one character, twelve escaped: the block's widest name


async def test_a_block_over_its_cap_with_no_numbers_drops_whole_fields_and_stays_json(
    maker: Maker, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Finding 11: eight 80-emoji names and a 300-emoji question, no numbers. The block drops
    whole fields (the scan, then the question), never a cut value: it parses, every name whole."""
    adapter = _TblAdapter()
    offered = tuple(_tbl_part(f"P{i}", _TBL_WIDE * 80) for i in range(1, 9))
    request = _tbl_request(
        await _funded_user(db), camera=offered[0], offered=offered, numbers={},
        question=_TBL_WIDE * 300,
    )  # fmt: skip
    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = await _tbl_look(_tbl_caller(maker, adapter), request)

    assert result.outcome == "looked" and len(adapter.sent) == 1
    body = adapter.sent[0].query.split("\n")[3]
    assert len(body) <= LOOK_BLOCK_MAX_CHARS
    block = json.loads(body)
    assert block["parts"] == {part.label: _TBL_WIDE * 80 for part in offered}
    assert "question" not in block and "scan" not in block
    assert (block["camera"], block["trigger"]) == ("P1", "asked") and block["numbers"] == {}
    assert any("dropped" in r.getMessage() for r in caplog.records if r.name == LOGGER)


def test_the_scan_is_dropped_before_the_question(monkeypatch: pytest.MonkeyPatch) -> None:
    scan = ScanNumbers(closest_m=0.35, bearing_deg=12.0, sectors_m=(1.5,) * 12)
    request = _tbl_request(uuid.uuid4(), numbers={}, scan=scan)
    whole = bench_look._bl_fitted(request)
    assert whole is not None
    monkeypatch.setattr(look_types, "LOOK_BLOCK_MAX_CHARS", bench_look._bl_body_chars(whole[0]) - 1)

    fitted = bench_look._bl_fitted(request)

    assert fitted is not None
    payload, numbers = fitted
    assert "scan" not in payload and payload["question"] == "Is the cable clear of the wheel?"
    assert bench_look._bl_grounds(payload, numbers)["envelopes"] == []  # nothing unseen grounds


async def test_a_block_that_cannot_fit_refuses_the_look_before_any_call(
    maker: Maker, db: AsyncSession, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    gateway, turn = _TblGateway(), _tbl_turn(max_model_calls=6)
    monkeypatch.setattr(look_types, "LOOK_BLOCK_MAX_CHARS", 100)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = await _tbl_look(
            _tbl_caller(maker, _TblAdapter(), gateway), _tbl_request(await _funded_user(db)),
            turn=turn, turn_id=uuid.uuid4(),
        )  # fmt: skip

    assert result == LookResult("failed", None, None, 0, False)
    assert gateway.calls == [] and turn.budget.model_calls == 1  # nothing noted on the turn
    assert any("cannot fit" in r.getMessage() for r in caplog.records if r.name == LOGGER)


def test_the_purpose_sweep_sees_exactly_one_call_naming_purpose_project_and_turn() -> None:
    source = Path(bench_look.__file__).read_text(encoding="utf-8")
    [call] = gateway_calls(source)
    named = {keyword.arg for keyword in call.keywords}
    assert {"purpose", "project_id", "turn_id"} <= named
    [purpose] = [k.value for k in call.keywords if k.arg == "purpose"]
    assert getattr(purpose, "value", None) == "look"
