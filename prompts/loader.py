"""Load Alfred's prompts and skills (see prompts/README.md) and fill their placeholders.

Used by the skills test (bench/llm/skills_test.py) and by prompts/validate.py; later also by the
orchestrator. Standard library only.
"""
import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")
PROMPT_BLOCK_RE = re.compile(r"```text\n(.*?)\n```", re.S)


def _parse_value(raw):
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        return [item.strip().strip("\"'") for item in inner.split(",")] if inner else []
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def parse_front_matter(text):
    """Split text that starts with a '---' block into (fields, body).

    Supports a simple YAML subset: 'key: value' lines, one nested mapping level ('metadata:'
    followed by indented lines) and inline lists '[a, b]'. Raises ValueError otherwise."""
    if not text.startswith("---\n"):
        raise ValueError("missing front matter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("unterminated front matter")
    fields, current = {}, None
    for line in text[4:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("  ") and current is not None:
            key, sep, value = line.strip().partition(":")
            if not sep:
                raise ValueError(f"bad metadata line: {line!r}")
            fields[current][key.strip()] = _parse_value(value)
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"bad front matter line: {line!r}")
        key = key.strip()
        if value.strip():
            fields[key] = _parse_value(value)
            current = None
        else:
            fields[key] = {}
            current = key
    return fields, text[end + 5:]


def section(body, header):
    """Text of a '## ...' section of a Markdown body, up to the next '## ' header."""
    start = body.find(header + "\n")
    if start < 0:
        return ""
    rest = body[start + len(header) + 1:]
    nxt = re.search(r"^## ", rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def placeholders(template):
    return set(PLACEHOLDER_RE.findall(template))


def render(template, values):
    """Fill {{name}} placeholders. Values that are not strings are written as JSON; an empty value
    leaves no extra blank line (three or more line breaks become two).
    Raises KeyError for a placeholder without a value and ValueError for unused values."""
    unused = set(values) - placeholders(template)
    if unused:
        raise ValueError(f"values without a placeholder: {sorted(unused)}")

    def fill(match):
        key = match.group(1)
        if key not in values:
            raise KeyError(f"missing value for {{{{{key}}}}}")
        value = values[key]
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    return re.sub(r"\n{3,}", "\n\n", PLACEHOLDER_RE.sub(fill, template))


@dataclass
class Skill:
    name: str
    description: str
    meta: dict
    prompt: str
    schema: dict | None
    grammar: str | None
    path: Path
    agent: str = ""


def load_text(kind, name):
    """(metadata, text) of a system prompt (kind 'system') or a fragment (kind 'fragments')."""
    fields, body = parse_front_matter((ROOT / kind / f"{name}.md").read_text(encoding="utf-8"))
    return fields.get("metadata", {}), body.strip()


def _discover_skill_dirs() -> dict[str, tuple[str, Path]]:
    """Map skill name -> (agent_name, skill_dir) across nested per-agent dirs and flat fallback."""
    skills_root = ROOT / "skills"
    found: dict[str, tuple[str, Path]] = {}
    if not skills_root.exists():
        return found
    for entry in sorted(skills_root.iterdir()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name == "__pycache__":
            continue
        if (entry / "SKILL.md").exists():
            if entry.name in found:
                raise ValueError(f"duplicate skill name: {entry.name}")
            found[entry.name] = ("", entry)
            continue
        for child in sorted(entry.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            if (child / "SKILL.md").exists():
                if child.name in found:
                    raise ValueError(f"duplicate skill name: {child.name}")
                found[child.name] = (entry.name, child)
    return found


def load_skill(name):
    """Load a skill by short name ('house-control') or agent-qualified name ('home_ops/house-control')."""
    if "/" in name:
        agent_name, skill_name = name.split("/", 1)
        skill_dir = ROOT / "skills" / agent_name / skill_name
        if not (skill_dir / "SKILL.md").exists():
            raise FileNotFoundError(f"skill not found: {name}")
    else:
        discovered = _discover_skill_dirs()
        if name not in discovered:
            raise FileNotFoundError(f"skill not found: {name}")
        agent_name, skill_dir = discovered[name]
        skill_name = name
    fields, body = parse_front_matter((skill_dir / "SKILL.md").read_text(encoding="utf-8"))
    meta = fields.get("metadata", {})
    blocks = PROMPT_BLOCK_RE.findall(section(body, "## Prompt"))
    if len(blocks) != 1:
        raise ValueError(f"{skill_name}: the '## Prompt' section needs exactly one ```text block")
    schema = json.loads((skill_dir / meta["schema"]).read_text(encoding="utf-8")) if meta.get("schema") else None
    if isinstance(schema, dict) and skill_name in ("l3-facts", "knowledge-consolidation", "weekly-dreaming"):
        try:
            from orchestrator.household import get_household_config  # noqa: PLC0415

            dyn_scopes = list(get_household_config().valid_scopes)
            props = schema.get("properties") or {}
            for list_key in ("new_facts", "facts"):
                arr = props.get(list_key)
                if isinstance(arr, dict):
                    sc_prop = ((arr.get("items") or {}).get("properties") or {}).get("scope")
                    if isinstance(sc_prop, dict) and "enum" in sc_prop:
                        sc_prop["enum"] = dyn_scopes
        except Exception:
            pass
    grammar = (skill_dir / meta["grammar"]).read_text(encoding="utf-8") if meta.get("grammar") else None
    return Skill(skill_name, fields.get("description", ""), meta, blocks[0], schema, grammar, skill_dir, agent=agent_name)


def list_skills(agent=None):
    """Return sorted skill names (optionally filtered to a single agent directory)."""
    discovered = _discover_skill_dirs()
    if agent is None:
        return sorted(discovered)
    return sorted(name for name, (ag, _) in discovered.items() if ag == agent)


def list_skills_by_agent() -> dict[str, list[str]]:
    """Return {agent_dir: [sorted skill names]} across prompts/skills/<agent>/<skill>/."""
    grouped: dict[str, list[str]] = {}
    for name, (ag, _) in _discover_skill_dirs().items():
        grouped.setdefault(ag or "_shared", []).append(name)
    return {ag: sorted(names) for ag, names in sorted(grouped.items())}
