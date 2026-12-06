"""A local fake Onshape and plan fixtures for the design compiler and executor tests (SOLUSDEV-331
T4). Nothing here touches the network: `OnshapeTwin` is an `httpx.MockTransport` handler that
answers exactly the endpoints the design executor uses, bumps the microversion on every write,
refuses a stale `sourceMicroversion` when `rejectMicroversionSkew` is set, records every call and
injects failures on demand (a feature that regenerates in ERROR, an HTTP 4xx on the Nth write, a
failing DELETE, an edit by someone else between two writes).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx
from solus_api.connectors.onshape import ONSHAPE_API_BASE
from solus_api.connectors.onshape_design_steps import CompiledPlan, DesignTarget, Ids
from solus_api.design.types import Anchor, Frame, LocalBuild, MateMove
from solus_contracts.design.models import (
    Body,
    Chamfer,
    Circle,
    Counterbore,
    DesignPlan,
    EdgeSelector,
    FaceRef,
    FaceSelector,
    Fillet,
    Hole,
    Insert,
    Mate,
    MateSide,
    Op,
    Pad,
    PlaneRef,
    Pocket,
    Rect,
    Sketch,
)

DID, WID, EID, AID = "d" * 24, "w" * 24, "e" * 24, "a" * 24
TARGET = DesignTarget(document_id=DID, workspace_id=WID, element_id=EID, assembly_id=AID)
PS = f"/api/v6/partstudios/d/{DID}/w/{WID}/e/{EID}"
ASM = f"/api/v6/assemblies/d/{DID}/w/{WID}/e/{AID}"
PARTS = f"/api/v6/parts/d/{DID}/w/{WID}/e/{EID}"
MICROVERSION = f"/api/v6/documents/d/{DID}/w/{WID}/currentmicroversion"
TOP_FACE = FaceSelector(normal=(0.0, 0.0, 1.0), near=(20.0, 15.0, 12.0))
TOP_FRAME = Frame(origin=(0.0, 0.0, 12.0), u=(1.0, 0.0, 0.0), v=(0.0, 1.0, 0.0), n=(0.0, 0.0, 1.0))


# --------------------------------------------------------------------------- plan fixtures
def plan_of(*ops: Op) -> DesignPlan:
    return DesignPlan(schema_version=1, title="t", document="doc", ops=tuple(ops))


def local_of(
    anchors: dict[str, Anchor] | None = None,
    frames: dict[str, Frame] | None = None,
    moves: tuple[MateMove, ...] = (),
) -> LocalBuild:
    return LocalBuild(metrics={}, anchors=anchors or {}, frames=frames or {}, mate_moves=moves)


def edge_anchor(point: tuple[float, float, float], body: str = "mount") -> Anchor:
    return Anchor(kind="edge", point=point, body=body, axis=(1.0, 0.0, 0.0))


def mount_plan() -> tuple[DesignPlan, LocalBuild]:
    """A bracket: new body, pad, a sketched pocket on its top face, a counterbored hole, a fillet
    and a chamfer. Ids and names are distinctive so tests can prove they never reach a query."""
    plan = plan_of(
        Body(id="mount", name="Wrist mount"),
        Sketch(
            id="s1",
            body="mount",
            support=PlaneRef(plane="XY"),
            geometry=(Rect(id="g1", origin=(0.0, 0.0), width=40.0, height=30.0),),
        ),
        Pad(id="p1", sketch="s1", length_mm=12.0),
        Sketch(
            id="s2",
            body="mount",
            support=FaceRef(face=TOP_FACE),
            geometry=(Circle(id="g2", center=(30.0, 5.0), radius=4.0),),
        ),
        Pocket(id="k1", sketch="s2", depth_mm=3.0),
        Hole(
            id="h1",
            body="mount",
            face=TOP_FACE,
            positions=((10.0, 5.0, 12.0),),
            diameter_mm=3.2,
            depth_mm=8.0,
            counterbore=Counterbore(diameter_mm=6.0, depth_mm=2.0),
        ),
        Fillet(id="f1", body="mount", edges=(EdgeSelector(near=(0.0, 0.0, 6.0)),), radius_mm=1.0),
        Chamfer(id="c1", body="mount", edges=(EdgeSelector(near=(40.0, 0.0, 6.0)),), size_mm=0.5),
    )
    local = local_of(
        anchors={
            "$.ops[6].edges[0]": edge_anchor((0.0, 0.0, 6.0)),
            "$.ops[7].edges[0]": edge_anchor((40.0, 0.0, 6.0)),
        },
        frames={"s2": TOP_FRAME, "h1": TOP_FRAME},
    )
    return plan, local


def assembly_plan() -> tuple[DesignPlan, LocalBuild]:
    """Insert the mount twice-removed: one new body inserted, fastened to an existing part."""
    plan = plan_of(
        Body(id="mount", name="Wrist mount"),
        Sketch(
            id="s1",
            body="mount",
            support=PlaneRef(plane="XY"),
            geometry=(Rect(id="g1", origin=(0.0, 0.0), width=40.0, height=30.0),),
        ),
        Pad(id="p1", sketch="s1", length_mm=12.0),
        Insert(id="ins", body="mount"),
        Mate(
            id="m1",
            kind="fastened",
            moving=MateSide(instance="ins", face=FaceSelector(normal=(0, 0, -1), near=(20, 15, 0))),
            fixed=MateSide(part="Base", face=FaceSelector(normal=(0, 0, 1), near=(20, 15, 5))),
            offset_mm=0.0,
        ),
    )
    move = MateMove(
        mate="m1",
        instance="ins",
        transform=(1.0, 0, 0, 5.0, 0, 1.0, 0, 0.0, 0, 0, 1.0, 5.0, 0, 0, 0, 1.0),
    )
    local = local_of(
        anchors={
            "$.ops[4].moving.face": Anchor(
                kind="plane", point=(20.0, 15.0, 0.0), body="mount", normal=(0.0, 0.0, -1.0)
            ),
            "$.ops[4].fixed.face": Anchor(
                kind="plane", point=(25.0, 15.0, 5.0), body="part:Base", normal=(0.0, 0.0, 1.0)
            ),
        },
        moves=(move,),
    )
    return plan, local


def run_builders(
    compiled: CompiledPlan, parts: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """What the executor would post, with synthetic ids: features `F1..`, instances `I1..`, new
    parts `P<body>`. The microversion advances by one per step like the twin's."""
    ids = Ids(microversion="mv0").with_parts(parts or {})
    ids = ids.with_parts({body: f"P{body}" for body in compiled.new_bodies})
    bodies: list[dict[str, Any]] = []
    for number, step in enumerate(compiled.steps, start=1):
        bodies.append(step.build(ids))
        ids = ids.with_microversion(f"mv{number}")
        if step.kind == "instance":
            ids = ids.with_instance(step.op_id, f"I{number}")
        elif step.kind != "move":
            ids = ids.with_feature(step.key, f"F{number}")
    return bodies


def query_strings(value: Any) -> list[str]:
    """Every `queryString` anywhere in a JSON-like value."""
    if isinstance(value, dict):
        found = [value["queryString"]] if isinstance(value.get("queryString"), str) else []
        return found + [s for item in value.values() for s in query_strings(item)]
    if isinstance(value, list):
        return [s for item in value for s in query_strings(item)]
    return []


# --------------------------------------------------------------------------- the twin
@dataclass
class Call:
    method: str
    path: str
    body: Any
    status: int


@dataclass
class OnshapeTwin:
    """State and failure injection. Writes are counted 1-based across every POST that changes the
    document (features, instances, transforms) as `write number`."""

    microversion_seed: int = 0
    existing_parts: list[dict[str, Any]] = field(default_factory=list)
    existing_instances: list[dict[str, Any]] = field(default_factory=list)
    error_features: set[int] = field(default_factory=set)
    reject_writes: dict[int, int] = field(default_factory=dict)
    fail_deletes: set[str] = field(default_factory=set)
    edit_after_write: set[int] = field(default_factory=set)
    instance_id_in_response: bool = False
    drop_instance_posts: bool = False
    omit_feature_id: bool = False
    omit_microversion: bool = False
    calls: list[Call] = field(default_factory=list)
    features: list[dict[str, Any]] = field(default_factory=list)
    assembly_features: list[dict[str, Any]] = field(default_factory=list)
    instances: list[dict[str, Any]] = field(default_factory=list)
    writes: int = 0
    _counter: int = 0
    _feature_posts: int = 0

    def __post_init__(self) -> None:
        self.instances = list(self.existing_instances)

    # -- plumbing
    @property
    def microversion(self) -> str:
        return f"mv{self.microversion_seed}"

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=ONSHAPE_API_BASE, transport=httpx.MockTransport(self.handle)
        )

    def posts(self) -> list[Call]:
        return [c for c in self.calls if c.method == "POST"]

    def deletes(self) -> list[Call]:
        return [c for c in self.calls if c.method == "DELETE"]

    def feature_ids(self) -> list[str]:
        return [f["featureId"] for f in self.features + self.assembly_features]

    def _next(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}{self._counter}"

    def _bump(self) -> None:
        self.microversion_seed += 1

    def _reply(self, request: httpx.Request, body: Any, status: int = 200) -> httpx.Response:
        raw = request.content.decode() or "null"
        self.calls.append(Call(request.method, request.url.path, json.loads(raw), status))
        content = b"" if body is None else json.dumps(body).encode()
        return httpx.Response(status, content=content, headers={"content-type": "application/json"})

    # -- routing
    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if method == "GET":
            return self._get(request, path)
        if method == "POST":
            return self._post(request, path)
        if method == "DELETE":
            return self._delete(request, path)
        return self._reply(request, {"message": "unrouted"}, 404)

    def _get(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == MICROVERSION:
            return self._reply(request, {"microversion": self.microversion})
        if path == f"{PS}/features":
            return self._reply(request, self._tree(self.features))
        if path == PARTS:
            return self._reply(request, self._parts())
        if path == ASM:
            root = {"instances": self.instances, "documentMicroversion": self.microversion}
            return self._reply(request, {"rootAssembly": root})
        return self._reply(request, {"message": "unrouted"}, 404)

    def _post(self, request: httpx.Request, path: str) -> httpx.Response:
        body = json.loads(request.content or b"null")
        self.writes += 1
        status = self.reject_writes.get(self.writes)
        if status is not None:
            return self._reply(request, {"message": "refused"}, status)
        if path in (f"{PS}/features", f"{ASM}/features"):
            return self._post_feature(request, path, body)
        if path == f"{ASM}/instances":
            return self._post_instance(request, body)
        if path == f"{ASM}/occurrencetransforms":
            return self._after_write(request, None)
        return self._reply(request, {"message": "unrouted"}, 404)

    def _after_write(self, request: httpx.Request, body: Any, status: int = 200) -> httpx.Response:
        response = self._reply(request, body, status)
        self._bump()
        if self.writes in self.edit_after_write:
            self._bump()  # someone else edits the document right after this write
        return response

    # -- writes
    def _post_feature(
        self, request: httpx.Request, path: str, body: dict[str, Any]
    ) -> httpx.Response:
        if (
            body.get("rejectMicroversionSkew")
            and body.get("sourceMicroversion") != self.microversion
        ):
            return self._reply(request, {"message": "microversion skew"}, 409)
        self._feature_posts += 1
        feature_id = self._next("F")
        state = "ERROR" if self._feature_posts in self.error_features else "OK"
        stored = {**body["feature"], "featureId": feature_id, "state": state}
        (self.features if path == f"{PS}/features" else self.assembly_features).append(stored)
        reply: dict[str, Any] = {
            "feature": {**body["feature"], "featureId": feature_id},
            "featureState": {"featureStatus": state},
            "sourceMicroversion": f"mv{self.microversion_seed + 1}",
            "serializationVersion": "1.1.0",
            "libraryVersion": 5,
            "microversionSkew": False,
        }
        if self.omit_feature_id:
            reply["feature"] = {}
        if self.omit_microversion:
            del reply["sourceMicroversion"]
        return self._after_write(request, reply)

    def _post_instance(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        if self.drop_instance_posts:
            return self._after_write(request, None)
        instance_id = self._next("I")
        self.instances.append({**body, "id": instance_id, "type": "Part", "name": "Part"})
        reply = {"instances": [{"id": instance_id}]} if self.instance_id_in_response else None
        return self._after_write(request, reply)

    def _delete(self, request: httpx.Request, path: str) -> httpx.Response:
        target = path.rsplit("/", 1)[-1]
        if target in self.fail_deletes or "*" in self.fail_deletes:
            return self._reply(request, {"message": "cannot delete"}, 500)
        if "/instance/nodeid/" in path:
            self.instances = [i for i in self.instances if i["id"] != target]
        else:
            self.features = [f for f in self.features if f["featureId"] != target]
            self.assembly_features = [f for f in self.assembly_features if f["featureId"] != target]
        return self._after_write(request, {})

    # -- reads
    def _tree(self, features: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "features": [{k: v for k, v in f.items() if k != "state"} for f in features],
            "featureStates": {f["featureId"]: {"featureStatus": f["state"]} for f in features},
            "sourceMicroversion": self.microversion,
            "serializationVersion": "1.1.0",
            "libraryVersion": 5,
            "isComplete": True,
        }

    def _parts(self) -> list[dict[str, Any]]:
        made = [
            {"partId": f"P{f['featureId'][1:]}", "name": f["name"]}
            for f in self.features
            if f["featureType"] == "extrude" and _is_new(f)
        ]
        return [*self.existing_parts, *made]


def _is_new(feature: dict[str, Any]) -> bool:
    return any(
        p.get("parameterId") == "operationType" and p.get("value") == "NEW"
        for p in feature["parameters"]
    )
