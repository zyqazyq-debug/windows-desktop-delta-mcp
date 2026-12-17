"""The declarative recipe format. Runtime arguments stay separate from stored controls."""

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator


PageId = Annotated[str, Field(pattern="^[a-f0-9]{24}$")]
AppId = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]
Parameter = Annotated[str, Field(pattern="^[A-Za-z][A-Za-z0-9_]{0,47}$")]
Label = Annotated[str, Field(min_length=1, max_length=160)]
Provider = Literal["uia", "win32"]


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Selector(Fields):
    role: Label
    name: Label | None = None
    automation_id: Label | None = None

    @model_validator(mode="after")
    def require_identity(self):
        if self.name is None and self.automation_id is None:
            raise ValueError("a stable name or automation_id is required")
        return self


class Target(Selector):
    within: Selector | None = None


class Row(Fields):
    """Repeated records often share the same role, without a unique accessible name."""

    role: Literal["DataItem", "ListItem", "TreeItem", "Row", "Group", "GroupBox", "Pane", "Panel", "Custom"]
    automation_id: Label | None = None
    name: Label | None = None
    within: Selector | None = None


class RowMatch(Fields):
    row: Row
    key: Target
    value_param: Parameter


class OutputField(Fields):
    key: Parameter
    target: Target
    attribute: Literal["value", "name", "checked", "selected", "enabled"] = "value"
    type: Literal["text", "integer", "decimal", "boolean", "date"] = "text"
    optional: bool = False
    equals_param: Parameter | None = None

    @model_validator(mode="after")
    def check_field(self):
        if self.optional and self.equals_param:
            raise ValueError("identity fields cannot be optional")
        if self.attribute in ("checked", "enabled", "selected") and self.type != "boolean":
            raise ValueError("control state requires a boolean output")
        return self


class OutputTable(Fields):
    key: Parameter
    row: Row
    columns: Annotated[list[OutputField], Field(min_length=1, max_length=16)]
    offset: Annotated[int, Field(ge=0, le=100000)] = 0
    limit: Annotated[int, Field(ge=1, le=100)] = 25

    @model_validator(mode="after")
    def check_columns(self):
        if len({item.key for item in self.columns}) != len(self.columns):
            raise ValueError("duplicate column key")
        if any(item.equals_param for item in self.columns) and self.offset:
            raise ValueError("exact row lookup cannot be paged")
        return self


class ReadPlan(Fields):
    fields: Annotated[list[OutputField], Field(max_length=32)] = Field(default_factory=list)
    tables: Annotated[list[OutputTable], Field(max_length=4)] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_keys(self):
        keys = [item.key for item in [*self.fields, *self.tables]]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("select at least one output and use unique keys")
        return self

    def parameter_names(self):
        columns = [col for table in self.tables for col in table.columns]
        return {f.equals_param for f in [*self.fields, *columns] if f.equals_param}


class ReadFields(Fields):
    """Return a typed result directly to the caller, never to the receipt database."""

    op: Literal["read_fields"]
    page_id: PageId
    provider: Provider = "uia"
    plan: ReadPlan

    @model_validator(mode="after")
    def start_from_first_page(self):
        if any(table.offset for table in self.plan.tables):
            raise ValueError("follow later pages with read_fields and the live table version")
        return self


class BranchCase(Fields):
    name: Parameter
    page_id: PageId
    scope: Literal["same_window", "owned_window"] = "same_window"
    marker: Target | None = None
    equals_param: Parameter | None = None
    next_step: Annotated[int, Field(ge=2, le=16)] | Literal["end"]

    @model_validator(mode="after")
    def check_marker(self):
        if self.equals_param and not self.marker:
            raise ValueError("a value guard requires a marker")
        return self


class BranchResult(Fields):
    kind: Literal["branch"]
    cases: Annotated[list[BranchCase], Field(min_length=2, max_length=8)]
    loading_pages: Annotated[list[PageId], Field(max_length=8)] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_cases(self):
        if len({case.name for case in self.cases}) != len(self.cases):
            raise ValueError("case names must be unique")
        for i, case in enumerate(self.cases):
            if case.page_id in self.loading_pages:
                raise ValueError("loading pages cannot be results")
            for other in self.cases[:i]:
                if (case.scope, case.page_id) == (other.scope, other.page_id) and (
                    not case.marker or not other.marker
                    or (case.marker, case.equals_param) == (other.marker, other.equals_param)
                ):
                    raise ValueError("cases sharing a page require distinct guards")
        return self


class OwnedPage(Fields):
    kind: Literal["owned_window"]
    page_id: PageId
    provider: Provider = "uia"


class ChangedPage(Fields):
    kind: Literal["page_change"]
    page_id: PageId
    provider: Provider = "uia"


class MapRoutes(Fields):
    """Ordered, approved commands leading to one UIA page in the saved application map."""

    dest_page_id: PageId
    source_pages: Annotated[list[PageId], Field(min_length=1, max_length=12)]
    order: Annotated[list[Literal["toolbar", "menu"]], Field(min_length=1, max_length=2)]
    command_name: Label

    @model_validator(mode="after")
    def unique_choices(self):
        if len(set(self.order)) != len(self.order) or len(set(self.source_pages)) != len(self.source_pages):
            raise ValueError("duplicate mapped route or source page")
        return self


class Collision(Fields):
    policy_param: Parameter
    confirmation_page_id: PageId
    confirm_target: Target
    message_target: Target | None = None

    @model_validator(mode="after")
    def require_native_yes(self):
        if self.confirm_target.role != "Button" or self.confirm_target.automation_id != "6":
            raise ValueError("overwrite confirmation must select native Yes (button 6)")
        return self


class FileResult(Fields):
    kind: Literal["file_sha256"]
    path_param: Parameter
    sha256_param: Parameter
    collision: Collision | None = None


class ControlValue(Fields):
    kind: Literal["control_value"]
    page_id: PageId
    provider: Provider = "uia"
    target: Target
    value_param: Parameter


class SetText(Fields):
    op: Literal["set_text"]
    page_id: PageId
    provider: Provider = "uia"
    target: Target
    value_param: Parameter


class Invoke(Fields):
    op: Literal["invoke"]
    page_id: PageId
    provider: Provider = "uia"
    method: Literal["foreground_click"] | None = None
    routes: MapRoutes | None = None
    row_match: RowMatch | None = None
    target: Target
    expect: Annotated[Union[OwnedPage, ChangedPage, FileResult, ControlValue, BranchResult], Field(discriminator="kind")]

    @model_validator(mode="after")
    def check_map_guard(self):
        if isinstance(self.expect, ChangedPage) and (
            self.expect.page_id == self.page_id or self.expect.provider != self.provider
        ):
            raise ValueError("page_change needs a different structure from the same provider")
        if self.row_match and (self.method or self.routes or isinstance(self.expect, FileResult)):
            raise ValueError("row selection requires a direct control invocation")
        if isinstance(self.expect, BranchResult) and any(
            case.scope == "same_window" and case.page_id == self.page_id and not case.marker
            for case in self.expect.cases
        ):
            raise ValueError("same-page results need a new marker or changed value")
        if self.routes:
            if (
                self.provider != "uia"
                or not isinstance(self.expect, OwnedPage)
                or self.page_id not in self.routes.source_pages
            ):
                raise ValueError("mapped navigation requires a UIA source and owned-page result")
            if self.expect.provider == "uia" and self.expect.page_id != self.routes.dest_page_id:
                raise ValueError("map and UIA result pages must agree")
            if "toolbar" in self.routes.order and (
                self.target.role != "Button" or self.method != "foreground_click"
            ):
                raise ValueError("mapped toolbar requires an accessible button and foreground_click")
        return self


class Recipe(Fields):
    name: Label
    app_id: AppId
    steps: Annotated[
        list[Annotated[Union[SetText, Invoke, ReadFields], Field(discriminator="op")]], Field(min_length=1, max_length=16)
    ]
    source: Literal["manual", "assistant", "observation", "repair"] | None = None

    @model_validator(mode="after")
    def check_transitions(self):
        reachable = {1}
        for number, step in enumerate(self.steps, 1):
            if number not in reachable:
                raise ValueError("unreachable recipe step")
            for dest, page, provider in self.successors(number):
                if not number < dest <= len(self.steps):
                    raise ValueError("branches must advance to an existing step")
                following = self.steps[dest - 1]
                if (following.page_id, following.provider) != (page, provider):
                    raise ValueError("the next step must start on the verified page")
                reachable.add(dest)
        check = self.file_result()
        if check and self.has_branches():
            raise ValueError("file workflows require a single, unambiguous save path")
        if check and check.collision:
            previous = self.steps[-2] if len(self.steps) > 1 else None
            save = self.steps[-1]
            if (
                not isinstance(previous, SetText)
                or previous.value_param != check.path_param
                or previous.target.role != "Edit"
                or previous.target.automation_id not in {"1148", "1001"}
                or save.provider != "win32"
                or save.target.role != "Button"
                or save.target.automation_id != "1"
                or save.method is not None
            ):
                raise ValueError("overwrite requires native Save after reading back the output path")
            if check.collision.policy_param in self.parameter_names():
                raise ValueError("collision policy must use its own optional parameter")
        return self

    def successors(self, number):
        step = self.steps[number - 1]
        if isinstance(step, ReadFields):
            return
        result = step.expect if isinstance(step, Invoke) else step
        if isinstance(result, FileResult):
            if number != len(self.steps):
                raise ValueError("file_sha256 must be the final check")
        elif isinstance(result, BranchResult):
            for case in result.cases:
                if case.next_step != "end":
                    yield case.next_step, case.page_id, step.provider
        elif number < len(self.steps):
            yield number + 1, result.page_id, result.provider

    def has_branches(self):
        return any(isinstance(s, Invoke) and isinstance(s.expect, BranchResult) for s in self.steps)

    def trace(self, choices):
        """Validate the entire intended branch path before sending even the first action."""
        pending = iter(choices)
        number, visited = 1, []
        while number != "end":
            visited.append(number)
            step = self.steps[number - 1]
            if isinstance(step, Invoke) and isinstance(step.expect, BranchResult):
                name = next(pending, None)
                case = next((c for c in step.expect.cases if c.name == name), None)
                if not case:
                    raise ValueError("invalid_verification_path")
                number = case.next_step
            else:
                number = next((i for i, _, _ in self.successors(number)), "end")
        if next(pending, None) is not None:
            raise ValueError("invalid_verification_path")
        return visited

    def parameter_names(self):
        required = set()
        for step in self.steps:
            if isinstance(step, Invoke) and step.row_match:
                required.add(step.row_match.value_param)
            if isinstance(step, SetText):
                required.add(step.value_param)
            elif isinstance(step, ReadFields):
                required.update(step.plan.parameter_names())
            elif isinstance(step.expect, BranchResult):
                required.update(case.equals_param for case in step.expect.cases if case.equals_param)
            elif isinstance(step.expect, ControlValue):
                required.add(step.expect.value_param)
            elif isinstance(step.expect, FileResult):
                required.update((step.expect.path_param, step.expect.sha256_param))
        return required

    def identity_parameters(self):
        required = set()
        for step in self.steps:
            if isinstance(step, ReadFields):
                required.update(step.plan.parameter_names())
            if isinstance(step, Invoke):
                if step.row_match:
                    required.add(step.row_match.value_param)
                if isinstance(step.expect, BranchResult):
                    required.update(case.equals_param for case in step.expect.cases if case.equals_param)
        return required

    def file_result(self):
        step = self.steps[-1]
        return step.expect if isinstance(step, Invoke) and isinstance(step.expect, FileResult) else None
