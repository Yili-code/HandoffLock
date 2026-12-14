"""Load a scenario config and turn it into registry entries, capabilities and role grants.

Nothing here is agent-controlled: configs are trusted files, checked into the
repository and validated as strictly as the hand-written salary demo.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import ConfigDict, Field, TypeAdapter, create_model

from handofflock.core.delegation import Capability
from handofflock.core.evaluator import DataParameters
from handofflock.core.models import PolicyRule, StableId
from handofflock.core.registries import Recipient, Registry, Resource, Tool

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"

# Parameter types a config may declare for a tool. Every tool model forbids extra keys.
PARAMETER_TYPES = {
    "integer": lambda spec: (int, Field(ge=spec.get("minimum", 0), le=spec.get("maximum"), strict=True)),
    "string": lambda spec: (str, Field(min_length=spec.get("min_length", 1), max_length=spec.get("max_length", 120))),
    "id": lambda spec: (StableId, ...),
    "id_set": lambda spec: (frozenset[StableId], Field(min_length=spec.get("min_items", 0))),
}


@dataclass(frozen=True)
class Scenario:
    name: str
    task_id: str
    policy_id: str
    roles: tuple[str, ...]
    catalog: dict
    config: dict
    rules: tuple[dict, ...]

    @property
    def root_role(self):
        return self.config["root"]["role"]

    @property
    def root_instance(self):
        return self.config["root"]["instance"]


def load(name, *, examples=EXAMPLES) -> Scenario:
    config = json.loads((examples / "scenarios" / f"{name}.json").read_text(encoding="utf-8"))
    catalog = json.loads((examples / "catalogs" / f"{config['catalog']}.json").read_text(encoding="utf-8"))
    rules = json.loads((examples / "policies" / f"{config['policy']}.json").read_text(encoding="utf-8"))["rules"]
    scenario = Scenario(name, catalog["task_id"], config["policy_id"], tuple(catalog["roles"]),
                        catalog, config, tuple(rules))
    validate(scenario)
    return scenario


def validate(scenario):
    """Fail early on anything the catalog does not name (IDs are frozen by the catalog)."""
    catalog, config = scenario.catalog, scenario.config
    resources = {r["resource_id"] for r in catalog["resources"]}
    tools = {t["tool_id"]: t for t in catalog["tools"]}
    recipients = {r["recipient_id"] for r in catalog["recipients"]}
    roles = set(catalog["roles"])
    for tool_id, spec in config.get("tool_parameters", {}).items():
        names = set(DataParameters.model_fields) if spec == "data" else set(spec)
        if tool_id not in tools or names != set(tools[tool_id]["parameters"]):
            raise ValueError(f"tool parameters for {tool_id} do not match the catalog")
    for cap_id, cap in capabilities(scenario).items():
        if cap.resource_id not in resources | {None} or cap.tool_id not in set(tools) | {None} \
                or cap.recipient_id not in recipients | {None}:
            raise ValueError(f"{cap_id} names an ID outside the catalog")
    if set(config["role_capabilities"]) != roles or config["root"]["role"] not in roles:
        raise ValueError("role capability sets must cover exactly the catalog roles")
    for rule in scenario.rules:
        TypeAdapter(PolicyRule).validate_python(rule)
        if not set(rule["subject_roles"]) <= roles:
            raise ValueError(f"rule {rule['rule_id']} names a role outside the catalog")


def _parameters_model(tool_id, spec):
    if spec == "data":
        return DataParameters
    fields = {name: PARAMETER_TYPES[item["type"]](item) for name, item in spec.items()}
    return create_model(f"{tool_id}_parameters", __config__=ConfigDict(extra="forbid", frozen=True), **fields)


def make_registry(scenario, *, state_path=None) -> Registry:
    facts = scenario.config.get("resource_facts", {})
    recipient_facts = scenario.config.get("recipient_facts", {})
    parameters = scenario.config.get("tool_parameters", {})
    return Registry(
        resources=[Resource(resource_id=r["resource_id"], kind=r["kind"], classification=r["classification"],
                            fields=set(r["fields"]), **facts.get(r["resource_id"], {}))
                   for r in scenario.catalog["resources"]],
        recipients=[Recipient(recipient_id=r["recipient_id"], channels=set(r["channels"]),
                              classifications=set(recipient_facts[r["recipient_id"]]["classifications"]))
                    for r in scenario.catalog["recipients"]],
        tools=[Tool(tool_id=t["tool_id"], actions=set(t["actions"]), side_effect=t["side_effect"],
                    parameters=_parameters_model(t["tool_id"], parameters[t["tool_id"]]))
               for t in scenario.catalog["tools"]],
        state_path=state_path,
    )


def capabilities(scenario) -> dict[str, Capability]:
    return {cap_id: Capability.model_validate(spec) for cap_id, spec in scenario.config["capabilities"].items()}


def role_grants(scenario) -> dict[str, tuple[Capability, ...]]:
    caps = capabilities(scenario)
    return {role: tuple(caps[cap_id] for cap_id in ids) for role, ids in scenario.config["role_capabilities"].items()}


def root_grants(scenario):
    caps = capabilities(scenario)
    return tuple(caps[cap_id] for cap_id in scenario.config["root"]["capabilities"])


def root_denies(scenario):
    caps = capabilities(scenario)
    return frozenset(caps[cap_id] for cap_id in scenario.config["root"].get("denies", []))
