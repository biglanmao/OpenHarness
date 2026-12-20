"""v2-sync copy of the runtime system prompt builder.

Upstream ``build_runtime_system_prompt`` remains untouched; this copy carries
the v2-only delta (``settings.bare`` skips project auto-discovery sections).
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from openharness.config.paths import (
    get_project_active_repo_context_path,
    get_project_issue_file,
    get_project_pr_comments_file,
)
from openharness.config.settings import Settings
from openharness.coordinator.coordinator_mode import (
    get_coordinator_system_prompt,
    is_coordinator_mode,
)
from openharness.memory import load_memory_prompt
from openharness.memory.relevance import format_relevant_memories, select_relevant_memories
from openharness.memory.usage import mark_memory_used
from openharness.personalization.rules import load_local_rules
from openharness.prompts.claudemd import load_claude_md_prompt
from openharness.prompts.context import (
    _build_delegation_section,
    _build_permission_mode_section,
    _build_skills_section,
)
from openharness.prompts.system_prompt import build_system_prompt
from openharness.skills.registry import SkillRegistry


def build_runtime_system_prompt_v2(
    settings: Settings,
    *,
    cwd: str | Path,
    latest_user_prompt: str | None = None,
    extra_skill_dirs: Iterable[str | Path] | None = None,
    extra_plugin_roots: Iterable[str | Path] | None = None,
    include_project_memory: bool = True,
    include_plugin_tools: bool = False,
    skill_registry: SkillRegistry | None = None,
) -> str:
    """v2-sync copy of :func:`openharness.prompts.context.build_runtime_system_prompt`
    (migrate upstream changes here).

    Intentional delta: honors ``settings.bare`` by skipping project
    auto-discovery sections (CLAUDE.md, local rules, issue/PR/repo context).
    """
    if is_coordinator_mode():
        sections = [get_coordinator_system_prompt()]
    else:
        sections = [build_system_prompt(custom_prompt=settings.system_prompt, cwd=str(cwd))]

    if not is_coordinator_mode() and settings.system_prompt is None:
        sections[0] = build_system_prompt(cwd=str(cwd))

    sections.append(_build_permission_mode_section(settings))

    if settings.fast_mode:
        sections.append(
            "# Session Mode\nFast mode is enabled. Prefer concise replies, minimal tool use, and quicker progress over exhaustive exploration."
        )

    sections.append(
        "# Reasoning Settings\n"
        f"- Effort: {settings.effort}\n"
        f"- Passes: {settings.passes}\n"
        "Adjust depth and iteration count to match these settings while still completing the task."
    )

    skills_section = _build_skills_section(
        cwd,
        extra_skill_dirs=extra_skill_dirs,
        extra_plugin_roots=extra_plugin_roots,
        settings=settings,
        include_plugin_tools=include_plugin_tools,
        skill_registry=skill_registry,
    )
    if skills_section and not is_coordinator_mode():
        sections.append(skills_section)

    if not is_coordinator_mode():
        sections.append(_build_delegation_section())

    if not getattr(settings, "bare", False):
        claude_md = load_claude_md_prompt(cwd)
        if claude_md:
            sections.append(claude_md)

        local_rules = load_local_rules()
        if local_rules:
            sections.append(f"# Local Environment Rules\n\n{local_rules}")

        for title, path in (
            ("Issue Context", get_project_issue_file(cwd)),
            ("Pull Request Comments", get_project_pr_comments_file(cwd)),
            ("Active Repo Context", get_project_active_repo_context_path(cwd)),
        ):
            if path.exists():
                content = path.read_text(encoding="utf-8", errors="replace").strip()
                if content:
                    sections.append(f"# {title}\n\n```md\n{content[:12000]}\n```")

    if include_project_memory and settings.memory.enabled:
        memory_section = load_memory_prompt(
            cwd,
            max_entrypoint_lines=settings.memory.max_entrypoint_lines,
            max_entrypoint_bytes=settings.memory.max_entrypoint_bytes,
        )
        if memory_section:
            sections.append(memory_section)

        if latest_user_prompt:
            relevant = select_relevant_memories(
                latest_user_prompt,
                cwd,
                max_results=settings.memory.max_files,
            )
            if relevant:
                try:
                    headers = [item.header for item in relevant]
                    mark_memory_used(cwd, headers, memory_dir=headers[0].path.parent)
                except OSError:
                    pass
                sections.append(format_relevant_memories(relevant))

    return "\n\n".join(section for section in sections if section.strip())
