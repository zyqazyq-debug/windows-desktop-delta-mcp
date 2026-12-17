"""Verify and replay local, application-bound desktop recipes without a model."""

import asyncio
from contextlib import nullcontext
import re
from time import monotonic, time_ns
from typing import Any

from .models import digest
from .recipe_desktop import (
    Review,
    application_lock,
    confirmed_value,
    native_session,
    page_changed,
    resolve,
)
from .recipe_outcome import with_next_action
from .recipe_activity import notify_recording
from .recipe_routes import choose_route
from .recipe_branch import before_branch, continuation_guard, wait_branch
from .recipe_spec import BranchResult, ChangedPage, ControlValue, FileResult, Invoke, OwnedPage, Parameter, Provider, ReadFields, Recipe, SetText
from .recipe_store import RecipeStore, request_key, validate_task_key
from .structured import read_fields, stable_read


class Recipes:
    def __init__(self, store=None, *, activity=None):
        self.store = store or RecipeStore()
        self.activity = activity

    def _check_active(self):
        if self.activity and self.activity.stop_event.is_set():
            raise Review("service_stopped")

    def read_recipe_output(
        self, request_id: str, hwnd: int, pid: int, parameters: dict[str, str], timeout_ms: int = 3000,
    ) -> dict[str, Any]:
        """Fresh read of the active record after a lost response. No actions, no replay of old values.

        Pass the original UUID, parameters and the current result window. Requires a verified output with
        an exact identity field, the same app and page, and two matching reads of the live values.
        """
        request_id = request_key(request_id)
        receipt = self.store.read_recipes(request_id=request_id)
        if receipt.get("status") != "verified" or not receipt.get("output_ephemeral"):
            return {"status": "unavailable", "reason": "no_verified_output"}
        if not self.store.matches_request(receipt, parameters):
            return {"status": "request_conflict", "request_id": request_id}
        recipe = self.store.load(receipt["recipe_id"])
        index = receipt.get("output_step", 0)
        if not recipe or not 1 <= index <= len(recipe.steps):
            return {"status": "unavailable", "reason": "recipe_missing"}
        step = recipe.steps[index - 1]
        if not isinstance(step, ReadFields) or not step.plan.parameter_names():
            return {"status": "unavailable", "reason": "identity_guard_required"}
        required = {name: parameters[name] for name in step.plan.parameter_names()}
        result = read_fields(hwnd, pid, recipe.app_id, step.page_id, step.plan, step.provider, required, timeout_ms)
        return {**result, "request_id": request_id, "fresh_read": True}

    async def select_recipe_variant(
        self, task_key: str, hwnd: int, pid: int, provider: Provider = "uia"
    ) -> dict[str, Any]:
        """Read a stable entry layout and find its registered recipe. Proceed only on status=matched.
        Pass the returned task_key and page_id as variant_task_key and variant_page_id to run_recipe.
        Selection sends no action. Follow next_action on the execution receipt.
        """
        return await self._select_variant(task_key, hwnd, pid, provider)

    async def _select_variant(self, task_key, hwnd, pid, provider, registered_apps=None):
        validate_task_key(task_key)

        def select():
            import pywintypes

            try:
                with native_session(pid) as desktop:
                    app_id = desktop.app_id
                    if registered_apps is not None and app_id not in registered_apps:
                        return {"status": "no_match"}
                    _, _, page_id = desktop.stable_snapshot(hwnd, provider)
            except (OSError, pywintypes.error, Review, OverflowError) as exc:
                return {"status": "unavailable", "reason": getattr(exc, "reason", "target_window_unavailable")}
            binding = self.store.lookup_variant(app_id, task_key, provider, page_id)
            if binding:
                return {"status": "matched", **binding}
            if registered_apps is not None:
                return {"status": "no_match"}
            return {
                "status": "no_match", "app_id": app_id, "task_key": task_key,
                "provider": provider, "page_id": page_id,
            }

        return await asyncio.to_thread(select)

    async def verify_recipe(
        self,
        request_id: str,
        hwnd: int,
        pid: int,
        recipe: Recipe,
        parameters: dict[str, str],
        timeout_ms: int = 3000,
        verify_path: list[Parameter] | None = None,
    ) -> dict[str, Any]:
        """Execute a candidate and save the observed path after all its checks pass.

        For a branching recipe, supply the intended case names in verify_path, in order.
        A mismatch stops before any continuation. Each other path needs its own verification.
        For a file recheck, repeat this call with the original request UUID, recipe and parameters.
        """
        result = await asyncio.to_thread(
            self._run, "verify", request_id, hwnd, pid, recipe, parameters, timeout_ms,
            verify_path=verify_path,
        )
        return with_next_action(result)

    async def run_recipe(
        self,
        request_id: str,
        hwnd: int,
        pid: int,
        recipe_id: str,
        parameters: dict[str, str],
        timeout_ms: int = 3000,
        variant_task_key: str | None = None,
        variant_page_id: str | None = None,
    ) -> dict[str, Any]:
        """Replay a verified recipe against current controls and return a receipt with next_action.

        For a selected variant pass its task_key and page_id together. Repeat the original request UUID,
        recipe ID, parameters and variant selection on retries, including after an application restart.
        """
        recipe = self.store.load(recipe_id)
        if recipe is None:
            return with_next_action({"status": "recipe_missing"})
        result = await asyncio.to_thread(
            self._run, "run", request_id, hwnd, pid, recipe, parameters, timeout_ms,
            variant_task_key, variant_page_id,
        )
        return with_next_action(result)

    def _finish(self, receipt, status, reason=None, *, definition=None, **result):
        receipt.update(status=status, **result)
        if "started_ms" in receipt:
            receipt["finished_ms"] = time_ns() // 1_000_000
            receipt["elapsed_ms"] = max(0, receipt["finished_ms"] - receipt["started_ms"])
        if reason:
            receipt["reason"] = reason
        else:
            receipt.pop("reason", None)
        self.store.save(receipt, definition)
        return receipt

    def _success(self, receipt, recipe, mode, *, reconciled=False):
        definition = recipe.model_dump(exclude_none=True)
        return self._finish(
            receipt,
            "verified",
            steps_verified=len(receipt.get("verified_steps", recipe.steps)),
            can_recheck_file=False,
            reconciled=reconciled,
            phase="verified",
            definition=definition if mode == "verify" else None,
        )

    @staticmethod
    def _file(check, parameters, timeout_ms):
        from .mcp_server import wait_for_output_file

        return wait_for_output_file(
            parameters[check.path_param], parameters[check.sha256_param], timeout_ms
        )

    def _repeat(self, previous, recipe, parameters, mode):
        if previous.get("can_recheck_file"):
            try:
                matched = (
                    self._file(recipe.file_result(), parameters, 0)["status"]
                    == "matched"
                )
            except (OSError, ValueError):
                matched = False
            if matched:
                if previous.get("last_dispatch_returned"):
                    self._success(previous, recipe, mode, reconciled=True)
                else:
                    # A crash between the write-ahead receipt and the native call cannot prove dispatch.
                    self._finish(
                        previous,
                        "result_observed",
                        "dispatch_not_confirmed",
                        can_recheck_file=False,
                        reconciled=True,
                    )
            elif previous["status"] == "running":
                self._finish(
                    previous, "needs_review", "interrupted_after_dispatch_intent"
                )
        elif previous["status"] == "running":
            self._finish(previous, "needs_review", "interrupted_run")
        return {**previous, "existing_request": True}

    def _run(self, mode, request_id, hwnd, pid, recipe, parameters, timeout_ms,
             variant_task_key=None, variant_page_id=None, verify_path=None):
        request_id = request_key(request_id)
        check = recipe.file_result()
        optional = (
            {check.collision.policy_param} if check and check.collision else set()
        )
        if (
            not 0 <= timeout_ms <= 10000
            or set(parameters) - optional != recipe.parameter_names()
        ):
            raise ValueError("invalid_recipe_parameters_or_timeout")
        if optional and parameters.get(check.collision.policy_param, "stop") not in {
            "stop",
            "overwrite",
        }:
            raise ValueError("invalid_file_collision_policy")
        if any(len(value) > 16384 or "\x00" in value for value in parameters.values()):
            raise ValueError("invalid_parameter_value")
        if any(not parameters[name].strip() for name in recipe.identity_parameters()):
            raise ValueError("empty_identity_value")
        if check and not re.fullmatch(
            "[a-fA-F0-9]{64}", parameters[check.sha256_param]
        ):
            raise ValueError("invalid_expected_sha256")
        recipe_id = digest(recipe.model_dump(exclude_none=True))
        receipt = {
            "request_id": request_id,
            "started_ms": time_ns() // 1_000_000,
            "recipe_id": recipe_id,
            "operation": mode,
            "status": "running",
            "steps_verified": 0,
            "step": 0,
            "can_recheck_file": False,
            "last_dispatch_returned": False,
            "phase": "not_dispatched",
        }
        branched = recipe.has_branches()
        if mode == "verify":
            recipe.trace(verify_path or [])
            if branched:
                receipt["verify_path"] = verify_path
        if branched:
            receipt.update(branch_choices=[], verified_steps=[])
        output = None
        if variant_task_key is not None or variant_page_id is not None:
            validate_task_key(variant_task_key)
            if mode != "run" or not isinstance(variant_page_id, str) or not re.fullmatch("[0-9a-f]{24}", variant_page_id):
                raise ValueError("invalid_variant_page_id")
            receipt.update(variant_task_key=variant_task_key, variant_page_id=variant_page_id)
        with application_lock(recipe.app_id) as acquired:
            if not acquired:
                return {
                    "status": "busy",
                    "reason": "application_in_use",
                    "request_id": request_id,
                }
            previous = self.store.claim(
                request_id, mode, recipe_id, parameters, receipt
            )
            if previous is not None:
                return self._repeat(previous, recipe, parameters, mode)
            try:
                self._check_active()
                progress = self.activity.track() if self.activity else nullcontext()
                notify_recording(recipe.app_id)
                with progress as update, native_session(pid) as desktop:
                    if self.activity:
                        desktop.stop_event = self.activity.stop_event
                    if desktop.app_id != recipe.app_id:
                        raise Review("application_mismatch")
                    first = recipe.steps[0]
                    sources = (
                        first.routes.source_pages
                        if isinstance(first, Invoke) and first.routes
                        else [first.page_id]
                    )
                    if variant_task_key is not None:
                        binding = self.store.lookup_variant(recipe.app_id, variant_task_key, first.provider, variant_page_id)
                        if not binding or binding["recipe_id"] != recipe_id or variant_page_id not in sources:
                            raise Review("variant_binding_mismatch")
                        sources = [variant_page_id]
                    _, observation, current_page = desktop.snapshot(
                        hwnd, first.provider
                    )
                    if current_page not in sources:
                        raise page_changed(
                            observation,
                            getattr(first, "target", None),
                            first.provider,
                            variant_page_id or first.page_id,
                            current_page,
                            sources=sources,
                        )
                    initial = None
                    if check:
                        from .mcp_server import inspect_output_file

                        initial = inspect_output_file(
                            parameters[check.path_param], include_sha256=True
                        )
                        if (
                            initial.get("sha256")
                            == parameters[check.sha256_param].lower()
                        ):
                            return self._finish(
                                receipt, "already_satisfied", "file_matched_before_run"
                            )
                        if initial["status"] != "missing" and not initial.get("sha256"):
                            raise Review("file_cannot_be_verified")
                        if initial["status"] == "observed" and check.collision:
                            policy = parameters.get(check.collision.policy_param)
                            if policy != "overwrite":
                                raise Review(
                                    "file_exists_policy_required"
                                    if policy is None
                                    else "file_exists_stop"
                                )
                    number = 1
                    while number <= len(recipe.steps):
                        step = recipe.steps[number - 1]
                        receipt.update(
                            step=number,
                            last_dispatch_returned=False,
                            can_recheck_file=False,
                            phase="not_dispatched",
                        )
                        if update:
                            update(number)
                        self._check_active()
                        guard = continuation_guard(recipe, receipt, parameters)
                        if isinstance(step, ReadFields):
                            if branched and desktop.owned(hwnd):
                                raise Review("unexpected_owned_window")
                            output = stable_read(
                                desktop, hwnd, step.page_id, step.provider, step.plan, parameters,
                                timeout_ms / 1000, guard
                            )
                            receipt.update(output_ephemeral=True, output_step=number,
                                           can_read_output=bool(step.plan.parameter_names()))
                        elif isinstance(step, Invoke) and step.routes:
                            hwnd = self._mapped_step(
                                desktop, hwnd, step, receipt, timeout_ms / 1000, guard
                            )
                        else:
                            hwnd = self._step(
                                desktop,
                                hwnd,
                                step,
                                parameters,
                                timeout_ms,
                                receipt,
                                initial,
                                recipe,
                                guard,
                            )
                        receipt["steps_verified"] += 1
                        if branched:
                            receipt["verified_steps"].append(number)
                        receipt["phase"] = "step_verified"
                        self.store.save(receipt)
                        if isinstance(step, ReadFields):
                            break
                        if isinstance(step, Invoke) and isinstance(step.expect, BranchResult):
                            choices = receipt["branch_choices"]
                            choice = choices[-1]
                            if mode == "verify":
                                if choice["case"] != verify_path[len(choices) - 1]:
                                    raise Review("verification_path_mismatch")
                            elif not self.store.path_was_verified(receipt):
                                raise Review("branch_not_verified")
                            if choice["next_step"] == "end":
                                break
                            number = choice["next_step"]
                        else:
                            number += 1
            except Review as exc:
                extra = {"matching_count": exc.count} if exc.count is not None else {}
                failed = recipe.steps[max(1, receipt["step"]) - 1]
                if exc.evidence is None and (
                    exc.reason in {"verification_path_mismatch", "branch_not_verified", "unexpected_owned_window",
                                   "ambiguous_owned_window", "table_container_missing", "row_missing",
                                   "ambiguous_row", "row_key_unavailable", "field_identity_mismatch",
                                   "page_changed", "value_unconfirmed", "field_missing", "field_type_mismatch",
                                   "fields_not_settled", "control_state_unavailable", "field_value_unavailable"}
                ):
                    exc.evidence = {
                        "provider": failed.provider, "expected_page_id": failed.page_id,
                        "candidates": [], "truncated": False, "content_trust": "untrusted_observed_data",
                    }
                    if exc.count is not None:
                        exc.evidence["matching_count"] = exc.count
                    if isinstance(failed, ReadFields):
                        exc.evidence["output_keys"] = [f.key for f in [*failed.plan.fields, *failed.plan.tables]]
                    else:
                        exc.evidence["selector"] = failed.target.model_dump(exclude_none=True)
                if exc.evidence is not None:
                    last = (receipt.get("verified_steps") or [receipt["steps_verified"]])[-1]
                    evidence = exc.evidence
                    if isinstance(failed, Invoke) and failed.row_match:
                        evidence["row_match"] = failed.row_match.model_dump(exclude_none=True)
                    evidence["failed_step"] = max(1, receipt["step"])
                    evidence["last_verified_step"] = (
                        {"step": last, "op": recipe.steps[last - 1].op}
                        if last
                        else None
                    )
                    # An app may echo an input value in a group label or a generated automation ID.
                    values = [
                        value.casefold() for value in parameters.values() if value
                    ]
                    for candidate in evidence["candidates"]:
                        for descriptor in (candidate, candidate["parent"] or {}):
                            for key in ("name", "automation_id"):
                                if key in descriptor and any(
                                    value in descriptor[key].casefold()
                                    for value in values
                                ):
                                    del descriptor[key]
                    extra["evidence"] = evidence
                return self._finish(receipt, "needs_review", exc.reason, **extra)
            except Exception as exc:
                return self._finish(
                    receipt,
                    "needs_review",
                    "provider_or_evidence_unavailable",
                    error_type=type(exc).__name__,
                )
            saved = self._success(receipt, recipe, mode)
            return {**saved, "output": output} if output is not None else saved

    def _mapped_step(self, desktop, hwnd, step, receipt, timeout, guard=None):
        allowed = None
        if receipt["operation"] == "run":

            def allowed(page_id, kind):
                if receipt["step"] == 1 and receipt.get("variant_page_id", page_id) != page_id:
                    raise Review("variant_layout_changed")
                if "branch_choices" in receipt:
                    return self.store.path_was_verified(
                        receipt, {"step": receipt["step"], "page_id": page_id, "kind": kind}
                    )
                return self.store.route_was_verified(
                    receipt["recipe_id"], receipt["step"], page_id, kind
                )

        excluded = []
        while True:
            route = choose_route(
                desktop,
                hwnd,
                step,
                desktop.app_id,
                timeout,
                allowed=allowed,
                exclude=excluded,
                **({"guard": guard} if guard else {}),
            )
            previous = desktop.owned(hwnd)
            choice = {
                "step": receipt["step"],
                "page_id": route.page_id,
                "kind": route.kind,
            }
            receipt["phase"] = "dispatch_intent"
            receipt["pending_route"] = choice
            self.store.save(receipt)
            try:
                self._check_active()
                ticket = route.dispatch()
                break
            except Review as exc:
                # Dispatch only raises Review while its input gate is still closed.
                receipt.pop("pending_route")
                receipt["phase"] = "not_dispatched"
                receipt.setdefault("unsent_routes", []).append(
                    {**choice, "reason": exc.reason}
                )
                self.store.save(receipt)
                excluded.append(route.kind)
                if len(excluded) == len(step.routes.order) or exc.reason not in {
                    "route_changed_before_action",
                    "target_changed_before_action",
                    "route_unavailable",
                }:
                    raise
        receipt.setdefault("route_choices", []).append(receipt.pop("pending_route"))
        receipt["phase"] = "awaiting_result"
        receipt["last_dispatch_returned"] = ticket.returned
        self.store.save(receipt)
        deadline = monotonic() + timeout
        child = desktop.wait_owned(
            hwnd, previous, step.expect.page_id, timeout, step.expect.provider
        )
        if step.expect.provider != "uia":
            confirmed = desktop.wait_owned(
                hwnd,
                previous,
                step.routes.dest_page_id,
                max(0, deadline - monotonic()),
                "uia",
            )
            if confirmed != child:
                raise Review("mapped_destination_changed")
        if ticket.error is not None:
            raise Review("dispatch_outcome_unknown")
        receipt["last_dispatch_returned"] = ticket.returned
        return child

    def _step(
        self, desktop, hwnd, step, parameters, timeout_ms, receipt, initial, recipe, guard=None
    ):
        timeout = timeout_ms / 1000
        expect = None if isinstance(step, SetText) else step.expect
        collision = isinstance(expect, FileResult) and expect.collision is not None
        overwrite = collision and initial["status"] == "observed"
        value = parameters[step.value_param] if isinstance(step, SetText) else ""
        target_options = {}
        if isinstance(step, Invoke) and step.row_match:
            target_options["row_lookup"] = (step.row_match, parameters[step.row_match.value_param])
        for attempt in range(2):
            window, observation, node = desktop.target(
                hwnd,
                step.page_id,
                step.target,
                timeout,
                action=step.op,
                provider=step.provider,
                **target_options,
            )
            if guard:
                guard(observation, step.page_id)
            owned_before = (
                desktop.owned(hwnd)
                if isinstance(expect, (OwnedPage, BranchResult, ChangedPage)) or overwrite or recipe.has_branches()
                else None
            )
            if isinstance(expect, BranchResult):
                before_branch(expect, observation, owned_before, step.page_id, parameters, step.provider)
            elif (recipe.has_branches() or isinstance(expect, ChangedPage)) and owned_before:
                raise Review("unexpected_owned_window", len(owned_before))
            if isinstance(expect, ControlValue) and (
                expect.page_id,
                expect.provider,
            ) == (
                step.page_id,
                step.provider,
            ):
                existing = resolve(
                    observation.elements,
                    expect.target,
                    provider=expect.provider,
                    expected_page_id=expect.page_id,
                    current_page_id=step.page_id,
                )
                if existing and confirmed_value(existing) == parameters[expect.value_param]:
                    raise Review("effect_already_present_before_invoke")
            if (
                isinstance(expect, FileResult)
                and self._file(expect, parameters, 0)["status"] == "matched"
            ):
                raise Review("file_matched_before_final_invoke")
            dispatch_options = {}
            if recipe.has_branches() or isinstance(expect, ChangedPage):
                def check_dialogs():
                    if desktop.owned(hwnd):
                        raise Review("unexpected_owned_window")

                dispatch_options["before_send"] = check_dialogs
            if collision:

                def check_destination():
                    self._check_save_target(
                        observation,
                        recipe.steps[-2],
                        parameters[expect.path_param],
                        initial,
                    )

                check_destination()
                dispatch_options["before_send"] = check_destination
            receipt["can_recheck_file"] = isinstance(expect, FileResult)
            receipt["phase"] = "dispatch_intent"
            self.store.save(receipt)  # Commit intent before calling the application.
            try:
                self._check_active()
                method = None if isinstance(step, SetText) else step.method
                ticket = desktop.dispatch(
                    window,
                    observation,
                    node,
                    step.op,
                    value,
                    timeout,
                    step.provider,
                    method,
                    **dispatch_options,
                )
                break
            except Review as exc:
                # The native worker confirms that the dispatch gate was never crossed.
                receipt["can_recheck_file"] = False
                receipt["phase"] = "not_dispatched"
                self.store.save(receipt)
                if attempt or exc.reason not in {
                    "target_changed_before_action",
                    "provider_preparation_timeout",
                }:
                    raise
            except Exception:
                raise Review("dispatch_outcome_unknown") from None
        receipt["phase"] = "awaiting_result"
        receipt["last_dispatch_returned"] = ticket.returned and not overwrite
        self.store.save(receipt)
        final_ticket = None if overwrite else ticket
        try:
            if isinstance(step, SetText):
                _, _, observed = desktop.target(
                    hwnd,
                    step.page_id,
                    step.target,
                    timeout,
                    expected_value=value,
                    provider=step.provider,
                )
                if observed.id != node.id:
                    raise Review("readback_target_changed")
            elif isinstance(expect, OwnedPage):
                hwnd = desktop.wait_owned(
                    hwnd, owned_before, expect.page_id, timeout, expect.provider
                )
            elif isinstance(expect, ChangedPage):
                desktop.wait_page_change(hwnd, expect.page_id, timeout, expect.provider)
            elif isinstance(expect, BranchResult):
                hwnd, case = wait_branch(desktop, hwnd, step, parameters, timeout)
                receipt["branch_choices"].append({
                    "step": receipt["step"], "case": case.name, "scope": case.scope,
                    "page_id": case.page_id, "next_step": case.next_step,
                })
            elif isinstance(expect, ControlValue):
                desktop.target(
                    hwnd,
                    expect.page_id,
                    expect.target,
                    timeout,
                    expected_value=parameters[expect.value_param],
                    wait_page=True,
                    provider=expect.provider,
                )
            else:
                deadline = monotonic() + timeout
                if overwrite:
                    from .recipe_collision import resolve_collision

                    def persist():
                        self._check_active()
                        receipt.update(
                            phase="confirmation_intent", last_dispatch_returned=False
                        )
                        self.store.save(receipt)

                    final_ticket = resolve_collision(
                        desktop,
                        hwnd,
                        owned_before,
                        expect,
                        parameters,
                        timeout,
                        persist,
                        initial=initial,
                    )
                    if final_ticket is None:
                        raise Review("confirmation_unconfirmed")
                    receipt.update(
                        phase="awaiting_file",
                        last_dispatch_returned=final_ticket.returned,
                    )
                    self.store.save(receipt)
                remaining_ms = (
                    max(0, int((deadline - monotonic()) * 1000))
                    if overwrite
                    else timeout_ms
                )
                if self._file(expect, parameters, remaining_ms)["status"] != "matched":
                    raise Review("file_result_unconfirmed")
                if final_ticket.error is not None:
                    raise Review("dispatch_outcome_unknown")
            if ticket.error is not None:
                raise Review("dispatch_outcome_unknown")
        finally:
            receipt["last_dispatch_returned"] = (
                final_ticket is not None and final_ticket.returned
            )
        return hwnd

    @staticmethod
    def _check_save_target(observation, previous_step, path, initial):
        from .mcp_server import inspect_output_file

        if observation.metadata.get("window_class") != "#32770":
            raise Review("save_dialog_unrecognized")
        field = resolve(
            observation.elements,
            previous_step.target,
            provider=previous_step.provider,
            expected_page_id=previous_step.page_id,
            current_page_id=previous_step.page_id,
        )
        if field is None or confirmed_value(field) != path:
            raise Review("output_path_changed")
        current = inspect_output_file(path, include_sha256=True)
        keys = ("status", "file_id", "size_bytes", "last_write_unix_ns", "sha256")
        if any(current.get(key) != initial.get(key) for key in keys):
            raise Review("output_changed_before_save")
