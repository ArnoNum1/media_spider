"""步骤执行器 - 配置驱动的采集步骤执行器（还原自原版 MediaSpider）。

The original build executed every platform flow from JSON step documents. This executor keeps
that contract - step actions, defaults, retry/backoff, `on_error` policy, branch conditions and
flag variables - while driving the current project's `SpiderFramework`.
"""

from __future__ import annotations

import random
import time
from typing import Any, Callable

from backend.app.engine.selectors import css_to_xpath

LOOP_SAFETY_LIMIT = 10000


class StepExecutionError(RuntimeError):
    """Raised when a step fails and its on_error policy is abort."""


class StepExecutor:
    """步骤执行器 - 支持 11 种节点类型"""

    def __init__(
        self,
        framework: Any,
        config_loader: Any | None = None,
        log_callback: Callable[[str, str], None] | None = None,
    ) -> None:
        self.framework = framework
        self.config_loader = config_loader
        self.variables: dict[str, Any] = {}
        self.rows: list[dict[str, Any]] = []
        self.current_row: dict[str, Any] = {}
        self._log_callback = log_callback

    # ------------------------------------------------------------------
    # Logging / helpers
    # ------------------------------------------------------------------
    def _log(self, message: str, level: str = "INFO") -> None:
        if self._log_callback is not None:
            self._log_callback(level.upper(), message)

    def _resolve(self, text: str) -> str:
        """Resolve {var} placeholders against the current variable scope."""
        if self.config_loader is not None:
            return self.config_loader.resolve_variables(text, self.variables)
        return text

    def _resolve_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._resolve(value)
        if isinstance(value, dict):
            return {k: self._resolve_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._resolve_value(v) for v in value]
        return value

    def _xpath(self, params: dict[str, Any]) -> str:
        """Return the XPath for a step, accepting xpath or CSS selector params."""
        raw = params.get("xpath") or params.get("selector")
        if not raw:
            raise StepExecutionError("步骤缺少 xpath/selector 参数")
        text = str(self._resolve(raw))
        if text.startswith("//") or text.startswith("("):
            return text
        return css_to_xpath(text)

    def _relative_xpath(self, selector: str) -> str:
        """Return a row-relative XPath (evaluated against a row node)."""
        text = str(self._resolve(selector)).strip()
        if text.startswith(("//", "./", "(", "..")):
            return text
        return css_to_xpath(text, relative=True)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------
    def execute_steps(
        self,
        steps: list[dict[str, Any]] | None,
        variables: dict[str, Any] | None = None,
        edges: list[dict[str, Any]] | None = None,
        nodes: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """执行步骤序列（基于图的遍历）"""
        if variables:
            self.variables.update(variables)
        if nodes:
            self._execute_graph(nodes, edges or [], self.variables)
        else:
            self._execute_sequence(steps or [], self.variables)
        return self.rows

    def _execute_sequence(
        self,
        steps: list[dict[str, Any]],
        variables: dict[str, Any],
    ) -> None:
        """顺序执行步骤"""
        total = len(steps)
        for index, step in enumerate(steps, start=1):
            should_break = self._execute_step(step, variables, index, total)
            if should_break:
                break

    def _execute_graph(
        self,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        variables: dict[str, Any],
    ) -> None:
        """基于图的遍历执行"""
        by_id = {node.get("id"): node for node in nodes}
        outgoing: dict[str, list[str]] = {}
        for edge in edges:
            source = edge.get("source")
            target = edge.get("target")
            if source is None or target is None:
                continue
            outgoing.setdefault(str(source), []).append(str(target))
        current = str(nodes[0].get("id")) if nodes else ""
        visited: set[str] = set()
        while current and current not in visited:
            visited.add(current)
            node = by_id.get(current)
            if node is None:
                break
            if self._execute_step(node, variables, len(visited), len(nodes)):
                break
            targets = outgoing.get(current, [])
            current = targets[0] if targets else ""

    def _execute_step(
        self,
        step: dict[str, Any],
        variables: dict[str, Any],
        step_num: int,
        total_steps: int,
    ) -> bool:
        """执行单个步骤，返回是否应该break"""
        if not isinstance(step, dict):
            return False
        action = step.get("action") or step.get("type")
        name = step.get("name") or step.get("id") or action
        self._log(f"Executing: {name} (action={action}) step {step_num}/{total_steps}")
        raw_params = step.get("params") or {}
        # The save step maps column templates ({var}) per extracted row, so it keeps its raw params.
        params = raw_params if action == "save" else self._resolve_value(raw_params)
        self._apply_pre_delay(step)
        attempts = self._retry_count(step)
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                return self._dispatch(action, params, step, variables)
            except Exception as exc:  # noqa: BLE001 - failure policy decides
                last_error = exc
                if attempt >= attempts:
                    break
                interval = self._retry_interval(step)
                self._log(f"步骤重试 {attempt}/{attempts - 1}: {exc}", "WARNING")
                if interval:
                    time.sleep(interval)
        if last_error is None:
            return False
        policy = str(step.get("on_error") or "skip").lower()
        if policy == "abort":
            raise StepExecutionError(
                f"步骤 '{step.get('id')}' 执行失败: {last_error}"
            ) from last_error
        self._log(f"步骤 '{step.get('id')}' 失败，已跳过: {last_error}", "WARNING")
        self._apply_post_delay(step)
        return False

    def _dispatch(
        self,
        action: str | None,
        params: dict[str, Any],
        step: dict[str, Any],
        variables: dict[str, Any],
    ) -> bool:
        """Route one step to its action handler."""
        handlers = {
            "goto": self._action_goto,
            "click": self._action_click,
            "input": self._action_input,
            "wait": self._action_wait,
            "wait_for": self._action_wait,
            "keyboard": self._action_keyboard,
            "extract": self._action_extract,
            "scroll": self._action_scroll,
            "smart_scroll": self._action_smart_scroll,
            "excel_newline": self._action_excel_newline,
            "save": self._action_save,
            "loop": self._action_loop,
            "break": self._action_break,
            "branch": self._action_branch,
            "flag": self._action_flag,
            "delay": self._action_delay,
        }
        handler = handlers.get(str(action))
        if handler is None:
            self._log(f"未知动作: {action}", "WARNING")
            return False
        return handler(params, step, variables)

    # ------------------------------------------------------------------
    # Action handlers
    # ------------------------------------------------------------------
    def _action_goto(self, params, step, variables) -> bool:
        """访问网站"""
        url = params.get("url")
        if not url:
            raise StepExecutionError("goto 缺少 url 参数")
        timeout = self._timeout_seconds(step, 30.0)
        self.framework.goto(str(url), timeout=timeout)
        self._log(f"Navigated to {url}")
        return False

    def _action_click(self, params, step, variables) -> bool:
        """点击元素"""
        xpath = self._xpath(params)
        timeout = self._timeout_seconds(step, 10.0)
        self.framework.click(xpath, timeout=timeout)
        self._log(f"Clicked: {xpath}")
        return False

    def _action_input(self, params, step, variables) -> bool:
        """输入文本"""
        xpath = self._xpath(params)
        text = str(params.get("text", ""))
        timeout = self._timeout_seconds(step, 10.0)
        self.framework.input(xpath, text, timeout=timeout)
        self._log(f"Input '{text}' to {xpath}")
        return False

    def _action_wait(self, params, step, variables) -> bool:
        """等待时延或等待元素出现"""
        selector = params.get("selector") or params.get("xpath")
        if selector:
            xpath = self._xpath({"selector": selector})
            timeout = self._timeout_seconds(step, 10.0)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self.framework.exists(xpath, timeout=0.0):
                    return False
                time.sleep(0.2)
            raise StepExecutionError(f"等待元素超时: {xpath}")
        duration = params.get("duration", 1)
        unit = str(params.get("unit", "seconds")).lower()
        seconds = float(duration) / 1000 if unit == "ms" else float(duration)
        self.framework.wait(seconds)
        self._log(f"Waiting {seconds:.2f}s")
        return False

    def _action_keyboard(self, params, step, variables) -> bool:
        """键盘输入（支持组合键）"""
        keys = params.get("keys")
        if not keys:
            raise StepExecutionError("keyboard 缺少 keys 参数")
        key_text = str(self._resolve(keys))
        for part in [k.strip() for k in key_text.split("+") if k.strip()]:
            self.framework.keyboard(part)
        self._log(f"Keyboard: {key_text}")
        return False

    def _action_extract(self, params, step, variables) -> bool:
        """提取数据并追加到当前行"""
        fields = params.get("fields") or {}
        list_selector = params.get("list_selector")
        if list_selector:
            row_xpath = self._xpath({"selector": list_selector})
            columns: dict[str, str] = {}
            for name, spec in fields.items():
                if not isinstance(spec, dict):
                    continue
                raw_column = spec.get("selector") or spec.get("xpath")
                if not raw_column:
                    continue
                column_xpath = self._relative_xpath(raw_column)
                if spec.get("type") == "attribute" and spec.get("attr"):
                    column_xpath = f"{column_xpath}/@{spec['attr']}"
                columns[name] = column_xpath
            rows = self.framework.extract_table(row_xpath, columns) if columns else []
            variables["__rows__"] = rows
            if rows:
                variables.update(rows[0])
            self._log(f"Extracted {len(rows)} rows")
            return False
        for name, spec in fields.items():
            if not isinstance(spec, dict):
                continue
            raw_selector = spec.get("selector") or spec.get("xpath")
            if not raw_selector:
                continue
            xpath = self._xpath({"selector": raw_selector})
            if spec.get("type") == "attribute":
                value = self.framework.extract(xpath, attr=spec.get("attr"))
            else:
                value = self.framework.extract(xpath)
            variables[name] = value
            self.current_row[name] = value
        self._log(f"Extracted: {list(fields.keys())}")
        return False

    def _action_scroll(self, params, step, variables) -> bool:
        """滚动页面：像素距离（distance）或 'bottom' / 'top' 边缘"""
        raw = params.get("distance", 500)
        direction = str(params.get("direction", "down"))
        if isinstance(raw, str) and raw.strip().lower() in {"bottom", "top"}:
            target: int | str = raw.strip().lower()
        else:
            try:
                target = int(raw)
            except (TypeError, ValueError):
                target = 500
        self.framework.scroll(target, direction)
        self._log(f"Scrolled: {target} ({direction})")
        return False

    def _action_smart_scroll(self, params, step, variables) -> bool:
        """智能滚动加载：在容器内反复滚动直到触底提示出现"""
        container = params.get("container")
        if not container:
            raise StepExecutionError("smart_scroll 缺少 container 参数")
        try:
            max_attempts = int(params.get("max_attempts") or 20)
        except (TypeError, ValueError):
            max_attempts = 20
        end_indicator = params.get("end_indicator")
        xpath = self._xpath({"selector": container})
        attempts = 0
        while attempts < max_attempts:
            attempts += 1
            if end_indicator:
                try:
                    if self.framework.exists_text(str(end_indicator)):
                        break
                except Exception:  # noqa: BLE001 - indicator is advisory
                    pass
            self.framework.scroll_container(xpath)
        self._log(f"smart_scroll finished after {attempts} attempts")
        return False

    def _action_excel_newline(self, params, step, variables) -> bool:
        """Excel换行"""
        row = dict(self.current_row)
        self.rows.append(row)
        self.current_row = {}
        self._log(f"Excel newline, total rows: {len(self.rows)}")
        return False

    def _action_save(self, params, step, variables) -> bool:
        """保存当前行（导出模板字段映射）"""
        fields = params.get("fields") or {}
        entries = variables.get("__rows__")
        if not isinstance(entries, list) or not entries:
            entries = [{}]
        for entry in entries:
            scope = dict(variables)
            if isinstance(entry, dict):
                scope.update(entry)
            row: dict[str, Any] = {}
            for column, expression in fields.items():
                if isinstance(expression, str):
                    text = expression.strip()
                    if text.startswith("{") and text.endswith("}"):
                        value = scope.get(text[1:-1], "")
                    else:
                        value = expression
                    row[column] = value
                else:
                    row[column] = expression
            self.rows.append(row)
        self.current_row = {}
        self._log(f"Saved {len(entries)} row(s)")
        return False

    def _action_loop(self, params, step, variables) -> bool:
        """循环节点"""
        infinite = bool(params.get("infinite"))
        try:
            max_iterations = int(params.get("max_iterations") or 0)
        except (TypeError, ValueError):
            max_iterations = 0
        body = step.get("steps") or params.get("steps") or []
        self._log(f"Loop started (infinite={infinite}, max={max_iterations})")
        iteration = 0
        while infinite or max_iterations == 0 or iteration < max_iterations:
            iteration += 1
            if iteration > LOOP_SAFETY_LIMIT:
                self._log("Loop: infinite loop safety limit (10000) reached", "WARNING")
                break
            self._log(f"Loop iteration {iteration}")
            if self._execute_sequence(list(body), variables):
                break
        self._log(f"Loop ended after {iteration} iterations")
        return False

    def _action_break(self, params, step, variables) -> bool:
        """跳出当前循环"""
        self._log("Break node: breaking out of loop")
        return True

    def _action_branch(self, params, step, variables) -> bool:
        """分支节点：对变量进行判断"""
        variable = params.get("variable")
        operator = params.get("operator") or "=="
        value = params.get("value")
        var_value = variables.get(variable, "")
        result = self._evaluate_condition(var_value, operator, value)
        variables["__branch_result"] = result
        self._log(f"Branch: {variable} ({operator}) {value} -> {result}")
        branch = step.get("branch") or params.get("branch") or {}
        branch_steps = branch.get("then") if result else branch.get("else")
        if isinstance(branch_steps, dict):
            self._execute_sequence(list(branch_steps.get("steps") or []), variables)
        return False

    def _action_flag(self, params, step, variables) -> bool:
        """变量操作节点"""
        variable = params.get("variable")
        if not variable:
            raise StepExecutionError("flag 缺少 variable 参数")
        operation = str(params.get("operation") or "set").lower()
        if operation == "increment":
            variables[variable] = int(variables.get(variable, 0)) + 1
        elif operation == "decrement":
            variables[variable] = int(variables.get(variable, 0)) - 1
        else:
            variables[variable] = params.get("value")
        self._log(f"Flag: {variable} = {variables[variable]}")
        return False

    def _action_delay(self, params, step, variables) -> bool:
        """应用时延"""
        config = params.get("delay_config") or params.get("delay") or {}
        try:
            minimum = float(config.get("min", 0))
        except (TypeError, ValueError):
            minimum = 0.0
        try:
            maximum = float(config.get("max", minimum))
        except (TypeError, ValueError):
            maximum = minimum
        unit = str(config.get("unit", "seconds")).lower()
        factor = 0.001 if unit == "ms" else 1.0
        seconds = random.uniform(minimum, maximum) * factor if maximum > minimum else minimum * factor
        self.framework.wait(seconds)
        self._log(f"Delay: {seconds:.2f}s")
        return False

    # ------------------------------------------------------------------
    # Conditions & timing helpers
    # ------------------------------------------------------------------
    def _evaluate_condition(self, var_value: Any, operator: str, compare_value: Any) -> bool:
        """评估条件：== != contains > < >= <="""
        operator = operator or "=="
        if operator == "==":
            return str(var_value) == str(compare_value)
        if operator == "!=":
            return str(var_value) != str(compare_value)
        if operator == "contains":
            return str(compare_value) in str(var_value)
        if operator in (">", "<", ">=", "<="):
            try:
                var_num = float(var_value)
                cmp_num = float(compare_value)
            except (TypeError, ValueError):
                return False
            if operator == ">":
                return var_num > cmp_num
            if operator == "<":
                return var_num < cmp_num
            if operator == ">=":
                return var_num >= cmp_num
            return var_num <= cmp_num
        return False

    def _timeout_seconds(self, step: dict[str, Any], fallback: float) -> float:
        timeout = step.get("timeout")
        if timeout is None:
            return fallback
        try:
            return max(0.0, float(timeout) / 1000)
        except (TypeError, ValueError):
            return fallback

    def _retry_count(self, step: dict[str, Any]) -> int:
        retry = step.get("retry")
        if isinstance(retry, dict):
            try:
                return max(1, int(retry.get("count", 1)))
            except (TypeError, ValueError):
                return 1
        if isinstance(retry, int):
            return max(1, retry)
        return 1

    def _retry_interval(self, step: dict[str, Any]) -> float:
        retry = step.get("retry")
        if isinstance(retry, dict):
            try:
                return max(0.0, float(retry.get("interval", 0)))
            except (TypeError, ValueError):
                return 0.0
        return 0.0

    def _apply_pre_delay(self, step: dict[str, Any]) -> None:
        delay = step.get("delay_before")
        if isinstance(delay, (int, float)) and delay > 0:
            self.framework.wait(float(delay))

    def _apply_post_delay(self, step: dict[str, Any]) -> None:
        delay = step.get("delay_after")
        if isinstance(delay, (int, float)) and delay > 0:
            self.framework.wait(float(delay))
