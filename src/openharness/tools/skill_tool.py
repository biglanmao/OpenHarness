"""Tool for reading skill contents."""

from __future__ import annotations

from pydantic import BaseModel, Field

from openharness.skills import load_skill_registry
from openharness.tools.base import BaseTool, ToolExecutionContext, ToolResult


class SkillToolInput(BaseModel):
    """Arguments for skill lookup."""

    name: str = Field(description="Skill name")


class SkillTool(BaseTool):
    """Return the content of a loaded skill."""

    name = "skill"
    description = "Read a bundled, user, project, or plugin skill by name."
    input_model = SkillToolInput

    def is_read_only(self, arguments: SkillToolInput) -> bool:
        del arguments
        return True

    async def execute(self, arguments: SkillToolInput, context: ToolExecutionContext) -> ToolResult:
        registry = load_skill_registry(
            context.cwd,
            extra_skill_dirs=context.metadata.get("extra_skill_dirs"),
            extra_plugin_roots=context.metadata.get("extra_plugin_roots"),
        )
        skill = registry.get(arguments.name) or registry.get(arguments.name.lower()) or registry.get(arguments.name.title())
        if skill is None:
            return ToolResult(output=f"Skill not found: {arguments.name}", is_error=True)
        if skill.disable_model_invocation:
            command_name = skill.command_name or skill.name
            return ToolResult(
                output=f"Skill {command_name} can only be invoked by the user as /{command_name}.",
                is_error=True,
            )
        return ToolResult(output=skill.content)


class SkillToolV2(SkillTool):
    """v2-sync copy of :class:`SkillTool` (migrate upstream changes here).

    Intentional delta: reads the injected ``context.metadata["skill_registry"]``
    and falls back to the v2 ``assemble_skill_registry`` loader when absent.
    """

    async def execute(self, arguments: SkillToolInput, context: ToolExecutionContext) -> ToolResult:
        # v2 delta: prefer the injected skill registry.
        registry = (context.metadata or {}).get("skill_registry")
        if registry is None:
            from openharness.config import load_settings
            from openharness.plugins.discovery import discover_enabled_plugin_manifests
            from openharness.skills.loader import assemble_skill_registry

            metadata = context.metadata or {}
            settings = load_settings()
            plugins = discover_enabled_plugin_manifests(
                settings,
                context.cwd,
                extra_roots=metadata.get("extra_plugin_roots"),
            )
            registry = assemble_skill_registry(
                context.cwd,
                extra_skill_dirs=metadata.get("extra_skill_dirs"),
                settings=settings,
                plugins=plugins,
            )
        skill = registry.get(arguments.name) or registry.get(arguments.name.lower()) or registry.get(arguments.name.title())
        if skill is None:
            return ToolResult(output=f"Skill not found: {arguments.name}", is_error=True)
        if skill.disable_model_invocation:
            command_name = skill.command_name or skill.name
            return ToolResult(
                output=f"Skill {command_name} can only be invoked by the user as /{command_name}.",
                is_error=True,
            )
        return ToolResult(output=skill.content)
