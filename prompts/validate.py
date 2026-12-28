#!/usr/bin/env python3
"""Validate the format of Alfred's prompts and skills (see prompts/README.md).

Checks every system prompt, fragment and skill: front matter, required metadata,
placeholders against metadata.inputs, sections of SKILL.md and output schemas/grammars.
Standard library only. Exit code 0 = everything valid.

Usage: python3 prompts/validate.py
"""
import json
import re
import sys

import loader

ROOT = loader.ROOT
MODELS = {"continuous", "night", "gemini", "any"}
SKILL_MODELS = MODELS - {"any"}
STATUSES = {"tested", "draft"}
OUTPUTS = {"json", "text", "tool_calls"}
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
AGENT_DIR_RE = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)*$")
SKILL_SECTIONS = ["## Kiedy", "## Wejście", "## Prompt", "## Wynik"]

errors = []


def error(path, message):
    errors.append(f"{path.relative_to(ROOT)}: {message}")


def front_matter(path):
    """(fields, body) of a file with a front matter block (format: loader.parse_front_matter)."""
    text = path.read_text(encoding="utf-8")
    try:
        return loader.parse_front_matter(text)
    except ValueError as exc:
        error(path, str(exc))
        return {}, text


def check_common(path, fields, id_key, expected_id, models):
    if fields.get(id_key) != expected_id:
        error(path, f"{id_key} must be {expected_id!r}")
    description = fields.get("description")
    if not isinstance(description, str) or not description:
        error(path, "missing description")
    elif len(description) > 1024:
        error(path, "description longer than 1024 characters")
    meta = fields.get("metadata")
    if not isinstance(meta, dict):
        error(path, "missing metadata")
        return {}
    if meta.get("model") not in models:
        error(path, f"metadata.model must be one of {sorted(models)}")
    if meta.get("status") not in STATUSES:
        error(path, f"metadata.status must be one of {sorted(STATUSES)}")
    inputs = meta.get("inputs", [])
    if not isinstance(inputs, list):
        error(path, "metadata.inputs must be a list")
    if "max_tokens" in meta and not str(meta["max_tokens"]).isdigit():
        error(path, "metadata.max_tokens must be an integer")
    if "temperature" in meta:
        try:
            float(meta["temperature"])
        except ValueError:
            error(path, "metadata.temperature must be a number")
    return meta


def check_placeholders(path, text, meta):
    used = loader.placeholders(text)
    declared = set(meta.get("inputs") or [])
    if used != declared:
        error(path, f"placeholders {sorted(used)} differ from metadata.inputs {sorted(declared)}")
    for candidate in re.findall(r"\{\{.*?\}\}", text):
        if not loader.PLACEHOLDER_RE.fullmatch(candidate):
            error(path, f"malformed placeholder {candidate}")


def check_schema(path):
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        error(path, f"invalid JSON: {exc}")
        return
    if schema.get("type") != "object" or not isinstance(schema.get("properties"), dict):
        error(path, "schema must be an object with properties")
        return
    missing = set(schema.get("required", [])) - set(schema["properties"])
    if missing:
        error(path, f"required fields without properties: {sorted(missing)}")


def check_text_file(path):
    fields, body = front_matter(path)
    meta = check_common(path, fields, "id", path.stem, MODELS)
    if not body.strip():
        error(path, "empty prompt text")
    check_placeholders(path, body, meta)


def check_skill(skill_dir):
    path = skill_dir / "SKILL.md"
    if not path.exists():
        errors.append(f"{skill_dir.relative_to(ROOT)}: missing SKILL.md")
        return
    if not NAME_RE.match(skill_dir.name):
        error(path, "skill directory name must be lowercase words joined by hyphens")
    fields, body = front_matter(path)
    meta = check_common(path, fields, "name", skill_dir.name, SKILL_MODELS)
    output = meta.get("output")
    if output not in OUTPUTS:
        error(path, f"metadata.output must be one of {sorted(OUTPUTS)}")
    system = meta.get("system")
    if system and not (ROOT / "system" / f"{system}.md").exists():
        error(path, f"metadata.system points to a missing system prompt: {system}")
    for header in SKILL_SECTIONS:
        if header + "\n" not in body:
            error(path, f"missing section '{header}'")
    blocks = loader.PROMPT_BLOCK_RE.findall(loader.section(body, "## Prompt"))
    if len(blocks) != 1:
        error(path, "the '## Prompt' section needs exactly one ```text block")
    else:
        check_placeholders(path, blocks[0], meta)
    if output == "json":
        schema = skill_dir / meta.get("schema", "schema.json")
        if not schema.exists():
            error(path, f"missing output schema {schema.name}")
        else:
            check_schema(schema)
    grammar = meta.get("grammar")
    if grammar:
        grammar_path = skill_dir / grammar
        if not grammar_path.exists():
            error(path, f"missing grammar {grammar}")
        elif "root ::=" not in grammar_path.read_text(encoding="utf-8"):
            error(grammar_path, "grammar has no root rule")


def main():
    texts = sorted((ROOT / "system").glob("*.md")) + sorted((ROOT / "fragments").glob("*.md"))
    for path in texts:
        check_text_file(path)

    skills_root = ROOT / "skills"
    skill_entries = []
    agent_groups = set()
    seen_names = {}
    for entry in sorted(p for p in skills_root.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name != "__pycache__"):
        if (entry / "SKILL.md").exists():
            skill_entries.append(("", entry))
            continue
        if not AGENT_DIR_RE.match(entry.name):
            errors.append(f"{entry.relative_to(ROOT)}: agent directory name must be lowercase snake_case")
        children = sorted(c for c in entry.iterdir() if c.is_dir() and not c.name.startswith("."))
        if not children:
            errors.append(f"{entry.relative_to(ROOT)}: empty agent skills directory")
            continue
        agent_groups.add(entry.name)
        for child in children:
            skill_entries.append((entry.name, child))

    for _agent_name, skill_dir in skill_entries:
        if skill_dir.name in seen_names:
            errors.append(
                f"{skill_dir.relative_to(ROOT)}: duplicate skill name {skill_dir.name!r} "
                f"(already defined in {seen_names[skill_dir.name].relative_to(ROOT)})"
            )
        else:
            seen_names[skill_dir.name] = skill_dir
        check_skill(skill_dir)

    if errors:
        print("\n".join(errors))
        print(f"{len(errors)} problem(s)")
        return 1
    print(f"OK: {len(texts)} prompts and fragments, {len(skill_entries)} skills ({len(agent_groups)} agents)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
