"""Execute a compiled design plan in Onshape, safely (ADR-047.3-6 and 9,
docs/api/onshape-design.md sections 5 and 6).

The order is fixed: read the current microversion and compare it with the one the user approved
(`stale_plan`, nothing posted); admit the whole call estimate (`quota_insufficient`, nothing
posted); post every Part Studio step in order, each chained to the previous response's
microversion with skew rejected; read feature states and parts once (any ERROR is a failure
mapped to its plan op, new parts are matched to their bodies by name); post the assembly steps;
on ANY failure delete every posted feature newest first and raise `op_failed` (`committed:
false`), or `rollback_incomplete` with only the Onshape ids that remain.

Unverified against live Onshape (T9 decides): a feature POST response's `sourceMicroversion` is
the document's new microversion (else it is re-read); an instance POST answers with no body, so
the new instance's id is read back by diffing the assembly; a transform answers with no body, so
the microversion is re-read after it; new parts take the name of the extrude that made them.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal, NoReturn
from urllib.parse import quote

from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import ONSHAPE_ID_RE, element_base_path
from solus_api.connectors.onshape_cut import FEATURE_ID_RE
from solus_api.connectors.onshape_design_calls import (
    ConnectorCalls,
    CountingCalls,
    DesignCalls,
)
from solus_api.connectors.onshape_design_fingerprint import microversion_fingerprint
from solus_api.connectors.onshape_design_steps import CompiledPlan, Ids, Step
from solus_api.connectors.quota import CallMeter, QuotaBlockedError

__all__ = [
    "ConnectorCalls",
    "OnshapeDesignError",
    "execute_plan",
    "microversion_fingerprint",
]

#: Onshape's own errors that keep their meaning (the existing Onshape tool errors): the build is
#: rolled back first, then the original error is raised.
_PASS_THROUGH: Final = frozenset({"quota_exhausted", "quota_degraded", "invalid_credentials"})
_INSTANCE_ID_RE: Final = re.compile(r"[A-Za-z0-9_+/-]{1,128}")
_EMPTY_BODY_OK: Final = frozenset({"instance", "move"})
_WHAT: Final = {
    "plane": "design plane",
    "sketch": "design sketch",
    "extrude": "design extrude",
    "fillet": "design fillet",
    "chamfer": "design chamfer",
    "instance": "design instance",
    "move": "design move",
    "mate": "design mate",
}
_STATE_BUCKET: Final = {"OK": "ok", "INFO": "ok", "WARNING": "warning", "ERROR": "error"}


class OnshapeDesignError(Exception):
    """A design build refused or failed. `code` is `stale_plan`, `quota_insufficient`, `op_failed`
    or `rollback_incomplete`; `details` holds Onshape ids, plan op ids and numbers only, never a
    name or geometry (docs section 8)."""

    def __init__(self, code: str, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.details: dict[str, Any] = dict(details or {})


class _StepFailedError(Exception):
    """A step failed: becomes `op_failed` once the build has been rolled back."""

    def __init__(self, step: Step, reason: str) -> None:
        super().__init__(reason)
        self.step = step
        self.reason = reason


@dataclass(frozen=True)
class _Posted:
    surface: Literal["partstudio", "assembly"]
    item: Literal["feature", "instance"]
    item_id: str
    step: Step


def _microversion_of(response: Any) -> str | None:
    value = response.get("sourceMicroversion") if isinstance(response, dict) else None
    return value if isinstance(value, str) and ONSHAPE_ID_RE.fullmatch(value) else None


def _versions_of(response: Any) -> dict[str, Any]:
    if not isinstance(response, dict):
        return {}
    found: dict[str, Any] = {}
    if isinstance(response.get("serializationVersion"), str):
        found["serializationVersion"] = response["serializationVersion"]
    if type(response.get("libraryVersion")) is int:
        found["libraryVersion"] = response["libraryVersion"]
    return found


def _status_of(state: Any) -> str:
    if isinstance(state, dict) and isinstance(state.get("message"), dict):
        state = state["message"]
    status = state.get("featureStatus") if isinstance(state, dict) else None
    return status if isinstance(status, str) else "OK"


def _instance_ids(root: dict[str, Any]) -> set[str]:
    return {
        i["id"] for i in root["instances"] if isinstance(i, dict) and isinstance(i.get("id"), str)
    }


async def _admit(meter: CallMeter | None, needed: int) -> None:
    """Admit the whole estimate before the first post (ADR-047.9)."""
    if meter is None:
        return
    state = await meter.state()
    remaining = 0 if state.exhausted else max(0, state.allowance - state.used)
    if remaining < needed:
        raise OnshapeDesignError("quota_insufficient", {"needed": needed, "remaining": remaining})
    try:
        await meter.admit()
    except QuotaBlockedError as exc:
        details = {"needed": needed, "remaining": remaining, "reason": exc.code}
        raise OnshapeDesignError("quota_insufficient", details) from exc


class _Run:
    def __init__(self, compiled: CompiledPlan, calls: DesignCalls) -> None:
        target = compiled.target
        self.compiled = compiled
        self.calls = calls
        self.ids = Ids(microversion="")
        self.posted: list[_Posted] = []
        self.counts: Counter[str] = Counter()
        self.current: Step | None = None
        self.known_instances: set[str] | None = None
        self.by_key = {step.key: step for step in compiled.steps}
        args = (target.document_id, target.workspace_id)
        self.microversion_path = f"/api/v6/documents/d/{args[0]}/w/{args[1]}/currentmicroversion"
        self.ps_base = element_base_path("partstudios", *args, target.element_id)
        self.parts_path = element_base_path("parts", *args, target.element_id)
        self.asm_base = (
            element_base_path("assemblies", *args, target.assembly_id) if target.assembly_id else ""
        )

    # -- reads
    async def read_microversion(self) -> str:
        body = await self.calls.get(self.microversion_path, what="current microversion")
        value = body.get("microversion") if isinstance(body, dict) else None
        if not isinstance(value, str) or not ONSHAPE_ID_RE.fullmatch(value):
            raise ConnectorError("api_error", "Onshape returned a malformed microversion")
        return value

    async def _advance(self, response: Any) -> None:
        microversion = _microversion_of(response) or await self.read_microversion()
        self.ids = self.ids.with_microversion(microversion, _versions_of(response))

    async def _assembly_root(self) -> dict[str, Any]:
        body = await self.calls.get(self.asm_base, what="design assembly")
        root = body.get("rootAssembly") if isinstance(body, dict) else None
        if not isinstance(root, dict) or not isinstance(root.get("instances"), list):
            raise ConnectorError("api_error", "Onshape returned a malformed assembly")
        return root

    # -- posting
    async def _post(self, step: Step, body: dict[str, Any]) -> Any:
        try:
            return await self.calls.post(
                step.path, body, what=_WHAT[step.kind], allow_empty=step.kind in _EMPTY_BODY_OK
            )
        except ConnectorError as exc:
            if exc.code in _PASS_THROUGH:
                raise
            raise _StepFailedError(step, "feature_rejected") from exc

    async def run_step(self, step: Step) -> None:
        self.current = step
        body = step.build(self.ids)
        if step.kind == "instance":
            await self._instance(step, body)
        elif step.kind == "move":
            await self._advance(await self._post(step, body))
        else:
            await self._feature(step, body)

    async def _feature(self, step: Step, body: dict[str, Any]) -> None:
        response = await self._post(step, body)
        feature = response.get("feature") if isinstance(response, dict) else None
        feature_id = feature.get("featureId") if isinstance(feature, dict) else None
        refused = (
            response.get("error") or response.get("errors") or response.get("microversionSkew")
        )
        if (
            not isinstance(feature_id, str)
            or not FEATURE_ID_RE.fullmatch(feature_id)
            or refused
            or response.get("success") is False
        ):
            raise _StepFailedError(step, "feature_rejected")
        self.posted.append(_Posted(step.surface, "feature", feature_id, step))
        self.ids = self.ids.with_feature(step.key, feature_id)
        if step.surface == "assembly":
            self._judge(step, _status_of(response.get("featureState")))
        await self._advance(response)

    def _judge(self, step: Step, status: str) -> None:
        self.counts[_STATE_BUCKET.get(status, "warning")] += 1
        if status == "ERROR":
            raise _StepFailedError(step, "recompute_failed")

    async def _instance(self, step: Step, body: dict[str, Any]) -> None:
        if self.known_instances is None:
            self.known_instances = _instance_ids(await self._assembly_root())
        await self._post(step, body)
        root = await self._assembly_root()
        everything = _instance_ids(root)
        fresh = sorted(everything - self.known_instances)
        self.known_instances = everything
        if len(fresh) != 1 or not _INSTANCE_ID_RE.fullmatch(fresh[0]):
            raise _StepFailedError(step, "feature_rejected")
        self.posted.append(_Posted("assembly", "instance", fresh[0], step))
        self.ids = self.ids.with_instance(step.op_id, fresh[0])
        await self._advance({"sourceMicroversion": root.get("documentMicroversion")})

    # -- checks
    async def checkpoint(self) -> None:
        """One read of every feature state and one of the parts, after the last Part Studio post."""
        tree = await self.calls.get(f"{self.ps_base}/features", what="design feature states")
        states = tree.get("featureStates") if isinstance(tree, dict) else None
        states = states if isinstance(states, dict) else {}
        for posted in (p for p in self.posted if p.surface == "partstudio"):
            status = _status_of(states.get(posted.item_id))
            self.counts[_STATE_BUCKET.get(status, "warning")] += 1
            if status == "ERROR":
                raise _StepFailedError(posted.step, "recompute_failed")
        parts = await self.calls.get(self.parts_path, what="design parts")
        self.ids = self.ids.with_parts(self._new_parts(parts))

    def _new_parts(self, parts: Any) -> dict[str, str]:
        rows = [p for p in parts if isinstance(p, dict)] if isinstance(parts, list) else []
        known = set(self.compiled.existing_parts.values())
        found: dict[str, str] = {}
        for body_id, name in self.compiled.new_bodies.items():
            ids = [
                p["partId"]
                for p in rows
                if p.get("name") == name
                and isinstance(p.get("partId"), str)
                and ONSHAPE_ID_RE.fullmatch(p["partId"])
                and p["partId"] not in known
            ]
            if len(ids) != 1:
                raise _StepFailedError(
                    self.by_key[self.compiled.creators[body_id]], "feature_rejected"
                )
            found[body_id] = ids[0]
        return found

    # -- outcome
    def result(self, before: str, calls_used: int) -> dict[str, Any]:
        built: dict[str, dict[str, Any]] = {}
        for step in self.compiled.steps:
            item = self.ids.instances.get(step.op_id) if step.kind == "instance" else None
            item = item or self.ids.features.get(step.key)
            if step.kind == "move" or item is None:
                continue
            entry = built.setdefault(
                step.op_id, {"id": step.op_id, "op": step.op, "status": "ok", "features": []}
            )
            entry["features"].append(item)
        names = self.compiled.new_bodies
        return {
            "built_ops": list(built.values()),
            "parts": [
                {"body": body, "part_id": self.ids.part(body), "name": name}
                for body, name in names.items()
            ],
            "feature_states": {k: self.counts[k] for k in ("ok", "warning", "error")},
            "calls_used": calls_used,
            "microversions": {"before": before, "after": self.ids.microversion},
        }

    # -- rollback
    def _delete_path(self, posted: _Posted) -> str:
        item = quote(posted.item_id, safe="")
        if posted.item == "instance":
            return f"{self.asm_base}/instance/nodeid/{item}"
        base = self.ps_base if posted.surface == "partstudio" else self.asm_base
        return f"{base}/features/featureid/{item}"

    async def rollback(self, op_id: str, cause: Exception) -> None:
        newest_first = list(reversed(self.posted))
        for index, posted in enumerate(newest_first):
            try:
                await self.calls.delete(
                    self._delete_path(posted), what="design rollback", rollback=True
                )
            except ConnectorError:
                remaining = [p.item_id for p in newest_first[index:]]
                details = {"op_id": op_id, "remaining": remaining}
                raise OnshapeDesignError("rollback_incomplete", details) from cause

    async def abort(self, cause: Exception) -> NoReturn:
        step = cause.step if isinstance(cause, _StepFailedError) else self.current
        await self.rollback(step.op_id if step else "", cause)
        if isinstance(cause, _StepFailedError):
            details = {
                "op_id": cause.step.op_id,
                "op": cause.step.op,
                "reason": cause.reason,
                "committed": False,
            }
            raise OnshapeDesignError("op_failed", details) from cause.__cause__
        raise cause


async def execute_plan(
    compiled: CompiledPlan,
    *,
    calls: DesignCalls,
    meter: CallMeter | None,
    expected_microversion: str,
) -> dict[str, Any]:
    """Build `compiled` in Onshape. Returns `built_ops`, `parts`, `feature_states`, `calls_used`
    and the `microversions` before and after (the doc's real-run output without the document
    name and fingerprints, which the tool adds). Raises `OnshapeDesignError`, or Onshape's own
    quota and credential errors, always after rolling back whatever was posted."""
    counting = CountingCalls(calls)
    run = _Run(compiled, counting)
    # Admission comes first (the doc reads the microversion first): the metered connector would
    # refuse that very read in the degrade band, and a typed `quota_insufficient` is what the
    # user needs to see. Either order posts nothing.
    await _admit(meter, compiled.call_estimate)
    before = await run.read_microversion()
    if before != expected_microversion:
        raise OnshapeDesignError("stale_plan")
    run.ids = run.ids.with_microversion(before)
    try:
        for step in (s for s in compiled.steps if s.surface == "partstudio"):
            await run.run_step(step)
        await run.checkpoint()
        for step in (s for s in compiled.steps if s.surface == "assembly"):
            await run.run_step(step)
    except Exception as exc:
        await run.abort(exc)
    return run.result(before, counting.count)
