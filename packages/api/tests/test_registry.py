"""Connector registry tests — registration, lookup, catalog (API.md §2.5)."""

import pytest
from solus_api.connectors.contracts import (
    AccountInfo,
    AuthKind,
    Capability,
    Connector,
    Credentials,
    SyncContext,
    SyncResult,
)
from solus_api.connectors.registry import ConnectorRegistry, UnknownConnectorError


class _Fake(Connector):
    provider = "fake"
    auth_kind = AuthKind.PAT
    config_fields = ("repo",)

    async def validate_credentials(self, creds: Credentials) -> AccountInfo:
        return AccountInfo(external_id="1", login="x")

    async def sync(self, ctx: SyncContext) -> SyncResult:
        return SyncResult()

    async def detect_changes(self, ctx: SyncContext) -> bool:
        return False


def test_register_and_create() -> None:
    registry = ConnectorRegistry()
    registry.register("fake", _Fake)
    connector = registry.create("fake")
    assert isinstance(connector, _Fake)


def test_create_unknown_raises() -> None:
    registry = ConnectorRegistry()
    with pytest.raises(UnknownConnectorError):
        registry.create("nope")


def test_providers_sorted() -> None:
    registry = ConnectorRegistry()
    registry.register("zeta", _Fake)
    registry.register("alpha", _Fake)
    assert registry.providers() == ["alpha", "zeta"]


def test_catalog_exposes_auth_and_config() -> None:
    registry = ConnectorRegistry()
    registry.register("fake", _Fake)
    catalog = registry.catalog()
    assert catalog == [
        {
            "type": "fake",
            "auth_kind": "pat",
            "config_fields": ["repo"],
            "scopes": [],
            # None: a connector that declares no selection has nothing to pick.
            "selection": None,
            # None: and no access choice to make either (SOLUS-ONS-A2).
            "access_modes": None,
            "capabilities": [],
        }
    ]


def test_build_registry_ships_the_roster() -> None:
    from solus_api.connectors.altium import AltiumConnector
    from solus_api.connectors.github import GitHubConnector
    from solus_api.connectors.gitlab import GitLabConnector
    from solus_api.connectors.kicad import KicadConnector
    from solus_api.connectors.onshape import OnshapeConnector
    from solus_api.core.config import Settings

    settings = Settings(
        supabase_jwt_secret="dummy-value-tests-only",
        database_url="sqlite+aiosqlite://",
        gitlab_base_url="https://gitlab.example.com",
    )
    from solus_api.connectors.registry import build_registry

    registry = build_registry(settings)
    assert registry.providers() == [
        "altium",
        "freecad",
        "github",
        "gitlab",
        "kicad",
        "local",
        "onshape",
    ]
    assert isinstance(registry.create("github"), GitHubConnector)
    gitlab = registry.create("gitlab")
    assert isinstance(gitlab, GitLabConnector)
    assert isinstance(registry.create("altium"), AltiumConnector)
    assert isinstance(registry.create("kicad"), KicadConnector)
    catalog = {c["type"]: c for c in registry.catalog()}
    assert catalog["gitlab"]["auth_kind"] == "oauth"
    assert "read_api" in catalog["gitlab"]["scopes"]
    # The committed-export EDA family (Altium SOLUSDEV-102, KiCad SOLUSDEV-100):
    # no tool credential, configured with the export content in v1.
    for eda_provider in ("altium", "kicad"):
        assert catalog[eda_provider]["auth_kind"] == "none"
    # Altium additionally advertises the live-acquisition project_path key
    # (SOLUSDEV-102 ALT-8; mcp_acquire.py's config-key decision). KiCad
    # advertises its two design inputs — the netlist export (XML or
    # S-expression) and the .kicad_pcb board (SOLUSDEV-252, §5.2/§5.2a);
    # Its live companion binding also advertises project_path.
    assert catalog["altium"]["config_fields"] == ["export", "project_path"]
    assert catalog["kicad"]["config_fields"] == ["export", "board", "project_path"]
    # Onshape (SOLUSDEV-96 / CAD-01) is the thin-API mechanical CAD connector:
    # OAuth ONLY — an API key pair would reach only the DEVELOPER's documents.
    assert isinstance(registry.create("onshape"), OnshapeConnector)
    assert catalog["onshape"]["auth_kind"] == "oauth"
    assert catalog["onshape"]["scopes"] == ["OAuth2Read"]
    # EMPTY: the OAuth grant is account-level, so connecting takes no typed
    # config. What to track is a post-connect SELECTION of documents.
    assert catalog["onshape"]["config_fields"] == []
    assert catalog["onshape"]["selection"] == {
        "mode": "multi",
        "config_key": "documents",
        "label": "document",
    }


def test_providers_of_asks_capabilities_not_names() -> None:
    """SOLUSDEV-320 T4: shared code asks `providers_of(capability)`; the roster declares."""
    from solus_api.connectors.contracts import Capability
    from solus_api.connectors.registry import build_registry
    from solus_api.core.config import Settings

    registry = build_registry(
        Settings(supabase_jwt_secret="dummy-value-tests-only", database_url="sqlite+aiosqlite://")
    )
    assert registry.providers_of(Capability.NETLIST) == ["kicad"]
    assert registry.providers_of(Capability.WEBHOOK) == ["onshape"]
    # SOLUSDEV-321 P5 (R104): the two connectors that draw a view declare it, and say how — KiCad
    # through the companion's flagged PDF exports, Onshape through its own API.
    # SOLUSDEV-331 T7a: and FreeCAD, through the companion's flagged `get_view` image.
    assert registry.providers_of(Capability.RENDER) == ["freecad", "kicad", "onshape"]
    assert dict(getattr(registry.create("kicad"), "render_tools", {})) == {
        "sheet": "kicad.export_schematic_pdf",
        "board": "kicad.export_board_pdf",
        "board3d": "kicad.render_board",
    }
    assert callable(getattr(registry.create("onshape"), "render_view", None))
    catalog = {c["type"]: c for c in registry.catalog()}
    for provider in registry.providers():
        assert Capability.CHANGE_SIGNAL in registry.create(provider).capabilities, provider
        assert "change_signal" in catalog[provider]["capabilities"]
    assert catalog["kicad"]["capabilities"] == ["change_signal", "netlist", "render", "structure"]
    assert catalog["altium"]["capabilities"] == ["change_signal", "structure"]


def test_the_scoped_freecad_factory_uses_the_freecad_acquirer_in_the_same_scope() -> None:
    """SOLUSDEV-331 T7a: `freecad.export_document` takes `{document, format}`, so the scoped
    factory must not hand the connector the KiCad-protocol acquirer."""
    import uuid
    from typing import Any, cast

    from solus_api.connectors.freecad_acquire import (
        FreecadExportAcquirer,
        RenderingFreecadConnector,
    )
    from solus_api.connectors.mcp_acquire import BridgeExportAcquirer
    from solus_api.connectors.registry import ConnectorContext, build_registry
    from solus_api.core.config import Settings

    asked: list[str] = []
    project, team, user = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    def factory(ctx: ConnectorContext, tool_name: str) -> BridgeExportAcquirer:
        asked.append(tool_name)
        return BridgeExportAcquirer(
            sessions=cast(Any, None),
            sessionmaker=cast(Any, None),
            store=cast(Any, None),
            project_id=cast(uuid.UUID, ctx.project_id),
            team_id=cast(uuid.UUID, ctx.team_id),
            acting_user_id=ctx.acting_user_id,
            tool_name=tool_name,
            call_cap_bytes=1,
            artifact_ttl_seconds=1,
            inline_max_bytes=1,
        )

    registry = build_registry(
        Settings(supabase_jwt_secret="dummy-value-tests-only", database_url="sqlite+aiosqlite://"),
        acquirer_factory=factory,
    )
    scoped = registry.create_scoped(
        "freecad", ConnectorContext(project_id=project, team_id=team, acting_user_id=user)
    )

    assert isinstance(scoped, RenderingFreecadConnector)
    acquirer: Any = scoped._acquirer  # type: ignore[attr-defined]
    assert isinstance(acquirer, FreecadExportAcquirer)
    assert asked == ["freecad.export_document"]
    assert (acquirer._project_id, acquirer._team_id, acquirer._acting_user_id) == (  # noqa: SLF001
        project,
        team,
        user,
    )
    assert isinstance(registry.create("freecad"), RenderingFreecadConnector)  # worker: no acquirer
    assert registry.create("freecad")._acquirer is None  # type: ignore[attr-defined]
    assert registry.providers_of(Capability.RENDER).count("freecad") == 1
