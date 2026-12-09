"""ADR-041 amendment (2026-12-06): SOL drives Onshape's UI only for a plan it has dry-run.

`design.dry_run` records each plan it checked, per user, keyed on the plan's build ops (the ops
Onshape builds: never `import_step`, `place` or `save`, which only stage the local preview). A
drive card for an unchecked plan is refused. The record is process-local and expires.
"""

import uuid
from dataclasses import replace

from onshape_design_twin import mount_plan
from solus_api.design.checked_plans import CheckedPlans, build_ops_key
from solus_contracts.design.models import ImportStep, Save

USER = uuid.UUID(int=1)
OTHER = uuid.UUID(int=2)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_key_ignores_staging_ops_title_and_document() -> None:
    plan, _ = mount_plan()
    staged = replace(
        plan,
        title="other",
        document="Local preview",
        ops=(ImportStep(id="i1", path="/tmp/so101.step", name="SO101"), *plan.ops, Save(id="sv")),
    )

    assert build_ops_key(staged) == build_ops_key(plan)
    assert build_ops_key(replace(plan, ops=plan.ops[:-1])) != build_ops_key(plan)


def test_a_checked_plan_is_found_for_its_user_only_with_its_warnings() -> None:
    plans = CheckedPlans(clock=Clock())
    plan, _ = mount_plan()

    plans.record(USER, plan, ["interference"])

    found = plans.lookup(USER, plan)
    assert found is not None and found.warnings == ("interference",)
    assert plans.lookup(OTHER, plan) is None
    assert plans.lookup(USER, replace(plan, ops=plan.ops[:-1])) is None


def test_a_check_expires() -> None:
    clock = Clock()
    plans = CheckedPlans(ttl_seconds=60, clock=clock)
    plan, _ = mount_plan()
    plans.record(USER, plan, [])

    clock.now = 61.0

    assert plans.lookup(USER, plan) is None


def test_the_record_is_bounded() -> None:
    plans = CheckedPlans(max_entries=2, clock=Clock())
    plan, _ = mount_plan()
    users = [uuid.UUID(int=n) for n in range(3)]
    for user in users:
        plans.record(user, plan, [])

    assert plans.lookup(users[0], plan) is None
    assert plans.lookup(users[2], plan) is not None
