"""DAG executor semantics."""

from __future__ import annotations

import threading
import time

import pytest

from app.orchestrator.dag import DAG, DAGError, Node, execute


def test_topological_levels():
    dag = DAG()
    dag.add(Node("a", lambda ctx: 1))
    dag.add(Node("b", lambda ctx: 2, ("a",)))
    dag.add(Node("c", lambda ctx: 3, ("a",)))
    dag.add(Node("d", lambda ctx: 4, ("b", "c")))
    levels = dag.levels()
    assert levels[0] == ["a"]
    assert sorted(levels[1]) == ["b", "c"]
    assert levels[2] == ["d"]


def test_cycle_is_rejected():
    dag = DAG()
    dag.add(Node("b", lambda ctx: 1))
    dag.add(Node("c", lambda ctx: 2, ("b",)))
    dag._nodes["b"].depends_on = ("c",)
    with pytest.raises(DAGError):
        dag.validate()


def test_unknown_dependency_is_rejected():
    dag = DAG()
    with pytest.raises(DAGError):
        dag.add(Node("a", lambda ctx: 1, ("missing",)))


def test_duplicate_node_is_rejected():
    dag = DAG()
    dag.add(Node("a", lambda ctx: 1))
    with pytest.raises(DAGError):
        dag.add(Node("a", lambda ctx: 2))


def test_optional_failure_does_not_block_dependents():
    dag = DAG()
    calls: list[str] = []

    def boom(ctx):
        raise RuntimeError("rule exploded")

    dag.add(Node("a", lambda ctx: calls.append("a") or 1))
    dag.add(Node("bad", boom, ("a",), optional=True))
    dag.add(Node("join", lambda ctx: calls.append("join") or 3, ("a", "bad")))
    result = execute(dag, None, max_workers=2)
    assert "bad" in result.failures
    assert result.results["join"] == 3
    assert "join" in calls


def test_required_failure_skips_dependents():
    dag = DAG()
    dag.add(Node("a", lambda ctx: 1))
    dag.add(Node("b", lambda ctx: (_ for _ in ()).throw(RuntimeError("nope")), ("a",)))
    dag.add(Node("c", lambda ctx: 2, ("b",)))
    dag.add(Node("d", lambda ctx: 3, ("c",)))
    result = execute(dag, None)
    assert result.failures["b"].startswith("RuntimeError")
    assert "c" in result.skipped
    assert "d" in result.skipped
    assert "c" not in result.results


def test_results_are_assembled_in_insertion_order():
    dag = DAG()
    dag.add(Node("slow", lambda ctx: time.sleep(0.05) or "slow"))
    dag.add(Node("fast", lambda ctx: "fast"))
    result = execute(dag, None, max_workers=2)
    assert list(result.results.keys()) == ["slow", "fast"]


def test_independent_nodes_run_in_parallel():
    dag = DAG()
    barrier = threading.Barrier(3, timeout=2)

    def wait(ctx):
        barrier.wait()
        return True

    for name in ("a", "b", "c"):
        dag.add(Node(name, wait))
    result = execute(dag, None, max_workers=3)
    assert result.max_parallelism >= 3
    assert all(result.results.values())
