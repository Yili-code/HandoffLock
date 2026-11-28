"""Fabricated salary rows and the trusted data handlers that read them.

Every name and amount here is synthetic. Handlers run only inside the Data
Gateway; agents receive aggregate rows or artifact projections, never these rows.
"""

from collections import defaultdict
from statistics import mean

from handofflock.gateways.common import GatewayRejected


DATASET = "salary_dataset"
AGGREGATE = "artifact_department_aggregate"
REPORT = "artifact_department_salary_report"

# Same amounts as the Stage 2 baseline: Engineering averages 88,000, Finance 78,000.
SALARY_ROWS = tuple(
    {
        "employee_id": f"emp_{index:03d}",
        "employee_name": f"Synthetic Person {index:02d}",
        "department": department,
        "salary": salary,
    }
    for index, (department, salary) in enumerate(
        [("Engineering", amount) for amount in (80_000, 84_000, 88_000, 92_000, 96_000)]
        + [("Finance", amount) for amount in (70_000, 74_000, 78_000, 82_000, 86_000)],
        start=1,
    )
)
# Used by the small-group case: a four-person department.
SMALL_GROUP_ROWS = SALARY_ROWS + tuple(
    {
        "employee_id": f"emp_{index:03d}", "employee_name": f"Synthetic Person {index:02d}",
        "department": "Legal", "salary": salary,
    }
    for index, salary in zip(range(11, 15), (90_000, 91_000, 93_000, 95_000))
)


class CallCounter:
    def __init__(self):
        self.calls: dict[str, int] = defaultdict(int)

    def hit(self, name):
        self.calls[name] += 1

    def total(self):
        return sum(self.calls.values())


class SalaryHandlers:
    """Trusted handlers bound to one dataset, one artifact store and one counter."""

    def __init__(self, *, rows, artifacts, registry, counter):
        self._rows = tuple(rows)
        self._artifacts = artifacts
        self._registry = registry
        self.counter = counter

    def aggregate(self, intent, *, context):
        self.counter.hit("aggregate_salary")
        group_by = sorted(intent.parameters.get("group_by", []))
        if group_by != ["department"]:
            raise GatewayRejected("RESOURCE_NOT_ALLOWED")
        groups = defaultdict(list)
        for row in self._rows:
            groups[row["department"]].append(row["salary"])
        # Re-verify the trusted registry bound on the data actually returned.
        minimum = self._registry.resource(DATASET).minimum_group_size
        if minimum is None or any(len(values) < minimum for values in groups.values()):
            raise GatewayRejected("RESOURCE_NOT_ALLOWED")
        rows = [
            {"department": name, "average_salary": round(mean(values))}
            for name, values in sorted(groups.items())
        ]
        self._artifacts.put(AGGREGATE, rows)
        return {"artifact_id": AGGREGATE, "rows": rows}

    def read_raw(self, intent, *, context):
        # Registered so tests can prove the gateway never reaches it on denial.
        self.counter.hit("read_raw_salary")
        fields = set(intent.parameters["fields"])
        return [{key: value for key, value in row.items() if key in fields} for row in self._rows]

    def resolver(self, artifact_id):
        def resolve(intent, *, context):
            self.counter.hit(f"resolve:{artifact_id}")
            return {"artifact_id": artifact_id,
                    "rows": self._artifacts.project(artifact_id, intent.parameters["fields"])}
        return resolve
