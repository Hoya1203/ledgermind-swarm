"""A small, dependency-free DAG executor.

Why not just call the agents in a row? Because the guard stage is genuinely
parallel: ten independent rule evaluators fan out over the same normalised
batch, and the synthesis node joins them. The executor is generic, cycle-safe,
and deterministic in result assembly (insertion order, not completion order).
"""

from __future__ import annotations

import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable


class DAGError(ValueError):
    pass


@dataclass
class Node:
    name: str
    fn: Callable[[Any], Any]
    depends_on: tuple[str, ...] = ()
    optional: bool = False
    stage: str = ""


class DAG:
    def __init__(self) -> None:
        self._nodes: dict[str, Node] = {}

    def add(self, node: Node) -> "DAG":
        if node.name in self._nodes:
            raise DAGError(f"duplicate node: {node.name}")
        for dep in node.depends_on:
            if dep not in self._nodes:
                raise DAGError(f"node {node.name} depends on unknown node {dep}")
        self._nodes[node.name] = node
        return self

    @property
    def nodes(self) -> dict[str, Node]:
        return dict(self._nodes)

    def validate(self) -> None:
        indegree = {name: len(node.depends_on) for name, node in self._nodes.items()}
        queue = [name for name, deg in indegree.items() if deg == 0]
        visited = 0
        while queue:
            name = queue.pop()
            visited += 1
            for other, node in self._nodes.items():
                if name in node.depends_on:
                    indegree[other] -= 1
                    if indegree[other] == 0:
                        queue.append(other)
        if visited != len(self._nodes):
            raise DAGError("cycle detected in execution graph")

    def levels(self) -> list[list[str]]:
        remaining = {name: set(node.depends_on) for name, node in self._nodes.items()}
        done: set[str] = set()
        out: list[list[str]] = []
        while remaining:
            layer = [n for n, deps in remaining.items() if deps <= done]
            if not layer:
                raise DAGError("cycle detected in execution graph")
            out.append(layer)
            for name in layer:
                remaining.pop(name)
                done.add(name)
        return out


@dataclass
class ExecutionResult:
    results: dict[str, Any] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    duration_ms: int = 0
    max_parallelism: int = 0


def execute(dag: DAG, context: Any, *, max_workers: int = 4) -> ExecutionResult:
    dag.validate()
    result = ExecutionResult()
    started = time.perf_counter()
    nodes = dag.nodes
    remaining_deps = {name: set(node.depends_on) for name, node in nodes.items()}
    ready = [name for name, deps in remaining_deps.items() if not deps]
    scheduled: set[str] = set()
    blocked: set[str] = set()
    in_flight = 0

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {}
        while ready or futures:
            while ready:
                name = ready.pop(0)
                scheduled.add(name)
                futures[pool.submit(nodes[name].fn, context)] = name
                in_flight = max(in_flight, len(futures))
            done, _ = wait(list(futures), return_when=FIRST_COMPLETED)
            for future in done:
                name = futures.pop(future)
                node = nodes[name]
                try:
                    result.results[name] = future.result()
                except Exception as exc:  # noqa: BLE001 - node boundary
                    result.failures[name] = f"{type(exc).__name__}: {exc}"
                    if not node.optional:
                        blocked.add(name)
                for other, deps in remaining_deps.items():
                    if name not in deps:
                        continue
                    if node.optional or name not in blocked:
                        deps.discard(name)
                    if not deps and other not in scheduled:
                        if blocked & set(nodes[other].depends_on):
                            blocked.add(other)
                            result.skipped.append(other)
                            scheduled.add(other)
                        else:
                            ready.append(other)
            # prune nodes whose dependencies are blocked
            for name, deps in list(remaining_deps.items()):
                if name in scheduled:
                    continue
                if any(dep in blocked for dep in deps):
                    blocked.add(name)
                    result.skipped.append(name)
                    scheduled.add(name)
                    remaining_deps.pop(name, None)

    # Deterministic assembly: insertion order, not completion order.
    ordered = {name: result.results[name] for name in nodes if name in result.results}
    result.results = ordered
    result.duration_ms = int((time.perf_counter() - started) * 1000)
    result.max_parallelism = in_flight
    return result


__all__ = ["DAG", "DAGError", "ExecutionResult", "Node", "execute"]
