"""Workflow declaration for the LLM prose-format workflow."""

from __future__ import annotations

from ..toolkit import HookType, Workflow, subscription
from . import hooks
from .config import ANALYZE_TOOL, CONFIG_DEFAULTS, CONFIG_SCHEMA, PATCH_TOOL, REPORT_TOOL, WORKFLOW_ID

WORKFLOW = Workflow(
    id=WORKFLOW_ID,
    display_name="Prose Format (LLM)",
    tools=[ANALYZE_TOOL, REPORT_TOOL, PATCH_TOOL],
    config_defaults=CONFIG_DEFAULTS,
    config_schema=CONFIG_SCHEMA,
    subscriptions=[
        subscription(HookType.PRE_PIPELINE, hooks.pre_pipeline),
        subscription(HookType.POST_PIPELINE, hooks.post_pipeline, priority=-5),
        subscription(HookType.ON_DEMAND, hooks.on_demand),
    ],
)
