import csv
import importlib.resources
import io
import json
import os
import pkgutil
from copy import deepcopy
from typing import Any, Optional

import pandas as pd

from browsergym.experiments.loop import EnvArgs


def make_webarena_verified_metadata():
    """
    Creates the webarena_verified.csv metadata file based on the original webarena.csv file and the webarena-verified.json file in the webarena-verified library.
    """
    # Load the json file from the webarena-verified library
    data = json.loads(
        importlib.resources.files("webarena_verified")
        .joinpath("assets/dataset/webarena-verified.json")
        .read_text()
    )
    # Create a mapping from task_id to intent_template_id and revision for efficient lookup. This is used to find the dependency task name.
    task_id_to_template_id = {task["task_id"]: task["intent_template_id"] for task in data}
    task_id_to_revision = {task["task_id"]: task["revision"] for task in data}

    # Read the original webarena.csv and create a mapping from task_id to original task info
    original_csv_path = os.path.join(os.path.dirname(__file__), "webarena.csv")
    original_tasks = {}
    with open(original_csv_path, "r") as f:
        reader = csv.DictReader(f)
        for row in reader:
            task_id = int(row["task_id"])
            original_tasks[task_id] = {
                "requires_reset": row["requires_reset"],
                "sites": row["sites"],
                "eval_types": row["eval_types"],
                "browsergym_split": row["browsergym_split"],
                "depends_on": row["depends_on"],
            }

    # Create CSV data
    csv_data = []
    for task in data:
        intent_template_id = task["intent_template_id"]
        task_id = task["task_id"]
        revision = task["revision"]

        # Extract eval_types
        new_eval_types = []
        for evaluator_config in task.get("eval", []):
            new_eval_types.append(evaluator_config["evaluator"])
        assert len(new_eval_types) > 0, f"Task {task_id} has no evaluators"
        new_eval_types_str = " ".join(new_eval_types)

        # Extract new task sites
        sites = task.get("sites", [])
        sites_str = " ".join(sites) if sites else ""

        # Get original task data for comparison and dependency copying
        original_task = original_tasks.get(task_id, {})

        # Assert that new task sites matches the original task sites
        original_sites_str = original_task.get("sites", "")
        assert (
            sites_str == original_sites_str
        ), f"Task {task_id}: sites mismatch - JSON: {sites_str}, CSV: {original_sites_str}"

        # Construct the dependency task name
        if original_dependency := original_task.get("depends_on"):
            dependency_task_id = int(original_dependency.split(".")[-1])
            dependency_template_id = task_id_to_template_id[dependency_task_id]
            dependency_revision = task_id_to_revision[dependency_task_id]
            dependency_task_name = f"webarena_verified.{dependency_template_id}.{dependency_task_id}.{dependency_revision}"
        else:
            dependency_task_name = ""

        # Create metadata row
        row = {
            "task_name": f"webarena_verified.{intent_template_id}.{task_id}.{revision}",
            "requires_reset": str(
                original_task.get("requires_reset", False)
            ),  # copy original requires_reset
            "sites": sites_str,
            "eval_types": new_eval_types_str,
            "task_id": str(task_id),
            "browsergym_split": original_task.get(
                "browsergym_split", "train"
            ),  # copy original browsergym_split
            "depends_on": dependency_task_name,
        }
        csv_data.append(row)

    # Write CSV file
    output_path = os.path.join(os.path.dirname(__file__), "webarena_verified.csv")
    with open(output_path, "w", newline="") as f:
        fieldnames = [
            "task_name",
            "requires_reset",
            "sites",
            "eval_types",
            "task_id",
            "browsergym_split",
            "depends_on",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(csv_data)

    print(f"Created {output_path} with {len(csv_data)} tasks")


def task_metadata(benchmark_name: str):
    if benchmark_name == "webarena_verified":
        make_webarena_verified_metadata()

    return task_metadata_from_csv(
        io.StringIO(pkgutil.get_data(__name__, f"{benchmark_name}.csv").decode("utf-8"))
    )


def task_metadata_from_csv(filepath):
    return pd.read_csv(filepath).fillna("")


def task_list_from_metadata(metadata: pd.DataFrame, filter: dict[str, str] = {}):
    df = metadata
    # filter the desired columns (AND filter)
    for col_name, regex in filter.items():
        col_filter = df[col_name].astype(str).str.contains(regex, regex=True)
        df = df[col_filter]
    # return only the task names
    return list(df["task_name"])


def build_full_task_dependency_graph_from_metadata(
    task_metadata: pd.DataFrame,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    if "depends_on" not in task_metadata.columns:
        raise ValueError(
            'task metadata column "depends_on" is required to compute task dependencies.'
        )

    graph_parents = {
        task_name: depends_on.split()
        for task_name, depends_on in zip(task_metadata["task_name"], task_metadata["depends_on"])
    }

    return graph_parents


def extract_graph_children(parents: dict[Any, list[Any]]):
    # start with empty children
    children = {task_name: [] for task_name in parents.keys()}
    # build children sets iteratively
    for child, parents in parents.items():
        for parent in parents:
            children[parent].append(child)
    return children


def extract_sparse_task_dependency_graph_from_subset(
    task_subset: list[str],
    parents: dict[str, list[str]],
    children: Optional[dict[str, list[str]]] = None,
    return_children: bool = False,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:

    if children is None:
        children = extract_graph_children(parents)

    # consistency check
    assert all([task in parents for task in task_subset])
    assert all([task in children for task in task_subset])

    # copy the graph
    subgraph_parents = deepcopy(parents)
    subgraph_children = deepcopy(children)

    # prune the graph (node contraction)
    for task_name in parents.keys():
        # if task is not present in the target task subset, drop its node
        if task_name not in task_subset:
            # connect node's children to node's parents
            for child in subgraph_children[task_name]:
                subgraph_parents[child].remove(task_name)
                subgraph_parents[child].extend(subgraph_parents[task_name])
            # connect node's parents to node's children
            for parent in subgraph_parents[task_name]:
                subgraph_children[parent].remove(task_name)
                subgraph_children[parent].extend(subgraph_children[task_name])
            # remove node
            del subgraph_parents[task_name]
            del subgraph_children[task_name]

    # return parent and (optionally) children mappings
    if return_children:
        return subgraph_parents, subgraph_children

    return subgraph_parents


def _contract_task_parents_for_subset(
    task_parents: dict[str, list[str]],
    active_tasks: list[str],
    active_set: set[str],
) -> dict[str, list[str]]:
    """Contract task_parents onto active_set in O(V + E) using iterative post-order DFS."""
    non_active_nearest: dict[str, set[str]] = {}
    visited: set[str] = set()

    def _collect_from(start_node: str) -> set[str]:
        if start_node in active_set:
            return {start_node}
        if start_node in non_active_nearest:
            return non_active_nearest[start_node]
        stack: list[tuple[str, bool]] = [(start_node, False)]
        while stack:
            node, expanded = stack.pop()
            if expanded:
                anc: set[str] = set()
                for parent in task_parents[node]:
                    if parent in active_set:
                        anc.add(parent)
                    else:
                        anc.update(non_active_nearest[parent])
                non_active_nearest[node] = anc
            elif node not in visited:
                visited.add(node)
                stack.append((node, True))
                for parent in task_parents[node]:
                    if parent not in active_set and parent not in visited:
                        stack.append((parent, False))
        return non_active_nearest[start_node]

    contracted: dict[str, list[str]] = {}
    for node in active_tasks:
        parents_out: list[str] = []
        seen: set[str] = set()
        for parent in task_parents[node]:
            for anc in _collect_from(parent):
                if anc not in seen:
                    seen.add(anc)
                    parents_out.append(anc)
        contracted[node] = parents_out
    return contracted


def build_env_args_dependency_graphs(
    env_args_list: list[EnvArgs],
    task_dependencies: dict[str, list[str]],
    supports_parallel_seeds: bool,
) -> list[dict[int, list[int]]]:
    """
    Returns a list of dependency graphs to be executed sequentially, typically with a full instance reset in-between.
    Ideally, a job scheduler should connect these graphs by injecting a reset task in-between each, which depends on all previous tasks being completed.
    """
    # build mapping from tasks to run subsets (task_name -> list of env_args_list indices)
    task_runs: dict[str, list[int]] = {}
    for i, env_args in enumerate(env_args_list):
        runs = task_runs.get(env_args.task_name)
        if runs is None:
            task_runs[env_args.task_name] = [i]
        else:
            runs.append(i)

    # consistency check
    assert all(task in task_dependencies for task in task_runs)

    if not task_runs:
        return []

    # fast path when the task dependency graph has no edges
    has_deps = any(task_dependencies.values())
    if not has_deps:
        if supports_parallel_seeds:
            return [{run: [] for runs in task_runs.values() for run in runs}]
        task_items = list(task_runs.items())
        max_runs = max(len(runs) for _, runs in task_items)
        return [
            {runs[split_idx]: [] for _, runs in task_items if split_idx < len(runs)}
            for split_idx in range(max_runs)
        ]

    # divide same-task runs into distinct splits without O(S^2 * T) list.pop(0) / dict rebuilding
    if supports_parallel_seeds:
        task_items = list(task_runs.items())
        task_names_ordered = list(task_runs.keys())
        active_set = set(task_names_ordered)
        if len(active_set) == len(task_dependencies):
            split_task_parents = task_dependencies
        else:
            split_task_parents = _contract_task_parents_for_subset(
                task_dependencies, task_names_ordered, active_set
            )
        split_run_parents: dict[int, list[int]] = {}
        for task_name, runs in task_items:
            parent_tasks = split_task_parents[task_name]
            if not parent_tasks:
                for run in runs:
                    split_run_parents[run] = []
            elif len(parent_tasks) == 1:
                p_runs = task_runs[parent_tasks[0]]
                for run in runs:
                    split_run_parents[run] = p_runs.copy()
            else:
                parent_tasks_runs: list[int] = []
                for parent in parent_tasks:
                    parent_tasks_runs.extend(task_runs[parent])
                for run in runs:
                    split_run_parents[run] = parent_tasks_runs.copy()
        return [split_run_parents]

    task_items = list(task_runs.items())
    run_counts = [len(runs) for _, runs in task_items]
    min_runs = min(run_counts)
    max_runs = max(run_counts)
    all_task_count = len(task_dependencies)

    if min_runs == max_runs:
        # Uniform seed count: every split has the exact same task set, so contract ONCE
        # and avoid allocating per-split single-element lists and repeated sets.
        task_names_ordered = list(task_runs.keys())
        active_set = set(task_names_ordered)
        if len(active_set) == all_task_count:
            split_task_parents = task_dependencies
        else:
            split_task_parents = _contract_task_parents_for_subset(
                task_dependencies, task_names_ordered, active_set
            )
        run_parents_split = []
        for split_idx in range(max_runs):
            task_to_run = {task_name: runs[split_idx] for task_name, runs in task_items}
            split_run_parents = {}
            for task_name, run in task_to_run.items():
                parent_tasks = split_task_parents[task_name]
                if not parent_tasks:
                    split_run_parents[run] = []
                elif len(parent_tasks) == 1:
                    split_run_parents[run] = [task_to_run[parent_tasks[0]]]
                else:
                    split_run_parents[run] = [task_to_run[p] for p in parent_tasks]
            run_parents_split.append(split_run_parents)
        return run_parents_split

    # Heterogeneous seed counts: O(S * T) index slicing + O(V + E) contraction per distinct task set
    run_parents_split = []
    prev_active_set: set[str] | None = None
    prev_split_task_parents: dict[str, list[str]] | None = None

    for split_idx in range(max_runs):
        task_to_run = {
            task_name: runs[split_idx] for task_name, runs in task_items if split_idx < len(runs)
        }
        split_task_names = list(task_to_run.keys())
        active_set = set(split_task_names)

        if prev_active_set is not None and active_set == prev_active_set:
            split_task_parents = prev_split_task_parents
        elif len(active_set) == all_task_count:
            split_task_parents = task_dependencies
            prev_active_set = active_set
            prev_split_task_parents = split_task_parents
        else:
            split_task_parents = _contract_task_parents_for_subset(
                task_dependencies, split_task_names, active_set
            )
            prev_active_set = active_set
            prev_split_task_parents = split_task_parents

        split_run_parents = {}
        for task_name, run in task_to_run.items():
            parent_tasks = split_task_parents[task_name]
            if not parent_tasks:
                split_run_parents[run] = []
            elif len(parent_tasks) == 1:
                split_run_parents[run] = [task_to_run[parent_tasks[0]]]
            else:
                split_run_parents[run] = [task_to_run[p] for p in parent_tasks]
        run_parents_split.append(split_run_parents)

    return run_parents_split
