"""Offline equivalence and edge-case tests for Benchmark filtering and dependency graph construction."""

import pandas as pd
import pytest

from browsergym.experiments.benchmark.base import Benchmark, HighLevelActionSetArgs
from browsergym.experiments.benchmark.metadata.utils import (
    build_env_args_dependency_graphs,
    build_full_task_dependency_graph_from_metadata,
    extract_graph_children,
    extract_sparse_task_dependency_graph_from_subset,
    task_metadata,
)
from browsergym.experiments.loop import EnvArgs


def _reference_build_env_args_dependency_graphs(
    env_args_list: list[EnvArgs],
    task_dependencies: dict[str, list[str]],
    supports_parallel_seeds: bool,
) -> list[dict[int, list[int]]]:
    task_runs: dict[str, list[int]] = {}
    for i, env_args in enumerate(env_args_list):
        task_runs.setdefault(env_args.task_name, []).append(i)

    assert all(task in task_dependencies for task in task_runs)

    task_runs_splits = []
    if supports_parallel_seeds:
        task_runs_splits.append(task_runs)
    else:
        remaining = {k: list(v) for k, v in task_runs.items()}
        while remaining:
            split = {task_name: [runs.pop(0)] for task_name, runs in remaining.items()}
            task_runs_splits.append(split)
            remaining = {task_name: runs for task_name, runs in remaining.items() if runs}

    task_children = extract_graph_children(task_dependencies)
    run_parents_split = []
    for split in task_runs_splits:
        split_task_names = list(split.keys())
        split_task_parents = extract_sparse_task_dependency_graph_from_subset(
            task_subset=split_task_names,
            parents=task_dependencies,
            children=task_children,
        )
        split_run_parents: dict[int, list[int]] = {}
        for task_name, runs in split.items():
            parent_tasks_runs = sum(
                [split[parent] for parent in split_task_parents[task_name]],
                [],
            )
            for run in runs:
                split_run_parents.setdefault(run, []).extend(parent_tasks_runs)
        run_parents_split.append(dict(split_run_parents))

    return run_parents_split


def _make_action_args():
    return HighLevelActionSetArgs(subsets=("bid",))


def test_benchmark_post_init_and_subsets_equivalence():
    tasks = [f"bench.task_{i // 20}" for i in range(400)]  # 20 unique tasks x 20 entries
    df = pd.DataFrame(
        {
            "task_name": [f"bench.task_{i}" for i in range(25)],
            "browsergym_split": ["train" if i % 2 == 0 else "test" for i in range(25)],
        }
    )
    env_args_list = [EnvArgs(task_name=t, task_seed=idx) for idx, t in enumerate(tasks)]

    bench = Benchmark(
        name="bench_test",
        high_level_action_set_args=_make_action_args(),
        is_multi_tab=False,
        supports_parallel_seeds=True,
        env_args_list=env_args_list,
        backends=["miniwob"],
        task_metadata=df,
    )
    assert len(bench.env_args_list) == 400

    # subset_from_regexp preserves exact env_args_list ordering
    train_sub = bench.subset_from_regexp("browsergym_split", "^train$")
    expected_train = [e for e in env_args_list if int(e.task_name.split("_")[-1]) % 2 == 0]
    assert train_sub.env_args_list == expected_train

    test_sub = bench.subset_from_split("test")
    expected_test = [e for e in env_args_list if int(e.task_name.split("_")[-1]) % 2 == 1]
    assert test_sub.env_args_list == expected_test

    # subset_from_task_ratio preserves exact task filtering
    ratio_sub = bench.subset_from_task_ratio(ratio=0.5, seed=123)
    ratio_tasks = {e.task_name for e in ratio_sub.env_args_list}
    assert len(ratio_tasks) == 10
    assert ratio_sub.env_args_list == [e for e in env_args_list if e.task_name in ratio_tasks]

    # Validation errors preserved
    with pytest.raises(AssertionError):
        Benchmark(
            name="bad",
            high_level_action_set_args=_make_action_args(),
            is_multi_tab=False,
            supports_parallel_seeds=True,
            env_args_list=[EnvArgs(task_name="bench.missing")],
            backends=["miniwob"],
            task_metadata=df,
        )

    with pytest.raises(ValueError, match="Unknown Benchmark backend"):
        Benchmark(
            name="bad_backend",
            high_level_action_set_args=_make_action_args(),
            is_multi_tab=False,
            supports_parallel_seeds=True,
            env_args_list=[EnvArgs(task_name="bench.task_0")],
            backends=["nonexistent_backend"],
            task_metadata=df,
        )


@pytest.mark.parametrize("supports_parallel_seeds", [False, True])
def test_build_env_args_dependency_graphs_real_webarena_and_timewarp(supports_parallel_seeds):
    for name in ("webarena", "webarenalite"):
        meta = task_metadata(name)
        full_graph = build_full_task_dependency_graph_from_metadata(meta)
        all_tasks = list(full_graph.keys())[:200]
        sub_graph = extract_sparse_task_dependency_graph_from_subset(
            task_subset=all_tasks,
            parents=full_graph,
        )
        env_list = []
        for idx, t in enumerate(all_tasks):
            for s in range(4):
                env_list.append(EnvArgs(task_name=t, task_seed=s))

        opt = build_env_args_dependency_graphs(env_list, sub_graph, supports_parallel_seeds)
        ref = _reference_build_env_args_dependency_graphs(
            env_list, sub_graph, supports_parallel_seeds
        )
        assert opt == ref


def test_build_env_args_dependency_graphs_heterogeneous_seeds():
    # Tree + forest + heterogeneous seed counts (1..6 seeds per task)
    task_parents = {
        "t0": [],
        "t1": ["t0"],
        "t2": ["t0"],
        "t3": ["t1", "t2"],
        "t4": ["t1"],
        "t5": [],
        "t6": ["t5"],
        "t7": ["t3", "t4"],
    }
    # Interleaved heterogeneous runs (1 to 5 seeds per task)
    env_list = []
    seed_counts = {"t0": 1, "t1": 5, "t2": 3, "t3": 2, "t4": 4, "t5": 2, "t6": 1, "t7": 3}
    for s in range(5):
        for task_name, cnt in seed_counts.items():
            if s < cnt:
                env_list.append(EnvArgs(task_name=task_name, task_seed=s))

    opt = build_env_args_dependency_graphs(env_list, task_parents, supports_parallel_seeds=False)
    ref = _reference_build_env_args_dependency_graphs(
        env_list, task_parents, supports_parallel_seeds=False
    )
    assert len(opt) == len(ref)
    for opt_split, ref_split in zip(opt, ref):
        assert set(opt_split.keys()) == set(ref_split.keys())
        for k in ref_split:
            assert set(opt_split[k]) == set(ref_split[k])
            assert len(opt_split[k]) == len(set(opt_split[k]))
    assert len(opt) == 5
    assert sum(len(s) for s in opt) == len(env_list)
    # Split 0 has all 8 tasks, split 3 has 4 seeds (t1, t4), split 4 has 5 seeds (t1 only)
    assert len(opt[0]) == 8
    assert {env_list[i].task_name for i in opt[3]} == {"t1", "t4"}
    assert {env_list[i].task_name for i in opt[4]} == {"t1"}


def test_build_env_args_dependency_graphs_diamond_contraction_deduplication():
    # Diamond DAG: a -> b, a -> c, b -> d, c -> d; dropping b and c contracts d -> [a] without dup
    task_parents = {"a": [], "b": ["a"], "c": ["a"], "d": ["b", "c"]}
    env_list = [
        EnvArgs(task_name="a", task_seed=0),
        EnvArgs(task_name="d", task_seed=0),
    ]
    opt = build_env_args_dependency_graphs(env_list, task_parents, supports_parallel_seeds=False)
    assert opt == [{0: [], 1: [0]}]


def test_build_env_args_dependency_graphs_empty_and_deep_chain():
    # Empty env_args_list
    assert build_env_args_dependency_graphs([], {"a": []}, supports_parallel_seeds=False) == []

    # Edge-free graph fast path (both supports_parallel_seeds=False and True, uniform & heterogeneous)
    flat_tasks = {f"flat.{i}": [] for i in range(50)}
    flat_env = [EnvArgs(task_name=f"flat.{i}", task_seed=0) for i in range(50)]
    assert build_env_args_dependency_graphs(
        flat_env, flat_tasks, supports_parallel_seeds=False
    ) == _reference_build_env_args_dependency_graphs(
        flat_env, flat_tasks, supports_parallel_seeds=False
    )
    assert build_env_args_dependency_graphs(
        flat_env, flat_tasks, supports_parallel_seeds=True
    ) == _reference_build_env_args_dependency_graphs(
        flat_env, flat_tasks, supports_parallel_seeds=True
    )
    flat_het_env = [
        EnvArgs(task_name=f"flat.{i}", task_seed=s)
        for s in range(3)
        for i in range(10)
        if s <= (i % 3)
    ]
    for parallel in (False, True):
        assert build_env_args_dependency_graphs(
            flat_het_env, flat_tasks, supports_parallel_seeds=parallel
        ) == _reference_build_env_args_dependency_graphs(
            flat_het_env, flat_tasks, supports_parallel_seeds=parallel
        )

    # Multi-seed tasks with edges and supports_parallel_seeds=True
    multi_tasks = {"m0": [], "m1": ["m0"], "m2": ["m0", "m1"]}
    multi_env = [EnvArgs(task_name=t, task_seed=s) for t in ("m0", "m1", "m2") for s in range(3)]
    assert build_env_args_dependency_graphs(
        multi_env, multi_tasks, supports_parallel_seeds=True
    ) == _reference_build_env_args_dependency_graphs(
        multi_env, multi_tasks, supports_parallel_seeds=True
    )

    # Deep chain of 2,500 tasks (exceeds Python's default recursion limit of 1,000)
    n = 2500
    chain = {f"c.{i}": ([f"c.{i - 1}"] if i > 0 else []) for i in range(n)}
    env_list = [EnvArgs(task_name=f"c.{i}", task_seed=0) for i in range(n)]
    opt = build_env_args_dependency_graphs(env_list, chain, supports_parallel_seeds=False)
    assert len(opt) == 1
    assert opt[0][0] == []
    for i in range(1, n):
        assert opt[0][i] == [i - 1]
