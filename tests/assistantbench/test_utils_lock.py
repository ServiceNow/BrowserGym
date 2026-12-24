"""Offline unit tests ensuring add_prediction_to_jsonl always releases its lock file."""

import importlib.util
import json
import pathlib
import pytest


def _load_utils_module():
    utils_path = (
        pathlib.Path(__file__).resolve().parents[2]
        / "browsergym"
        / "assistantbench"
        / "src"
        / "browsergym"
        / "assistantbench"
        / "utils.py"
    )
    spec = importlib.util.spec_from_file_location("_test_assistantbench_utils", utils_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_lock_released_on_duplicate_task_error(tmp_path):
    mod = _load_utils_module()
    jsonl_path = tmp_path / "preds.jsonl"
    lock_path = jsonl_path.with_suffix(".lock")

    mod.add_prediction_to_jsonl(str(jsonl_path), "task_1", "ans_1", override_if_exists=False)
    assert not lock_path.exists()

    with pytest.raises(ValueError):
        mod.add_prediction_to_jsonl(str(jsonl_path), "task_1", "ans_dup", override_if_exists=False)

    assert not lock_path.exists()

    # Subsequent write must succeed immediately without hanging on a stale lock
    mod.add_prediction_to_jsonl(str(jsonl_path), "task_2", "ans_2", override_if_exists=False)
    assert not lock_path.exists()
    records = [json.loads(line) for line in jsonl_path.read_text().splitlines() if line.strip()]
    assert records == [{"id": "task_1", "answer": "ans_1"}, {"id": "task_2", "answer": "ans_2"}]


def test_lock_released_on_corrupt_jsonl(tmp_path):
    mod = _load_utils_module()
    jsonl_path = tmp_path / "corrupt.jsonl"
    lock_path = jsonl_path.with_suffix(".lock")
    jsonl_path.write_text("{not valid json\n")

    with pytest.raises(json.JSONDecodeError):
        mod.add_prediction_to_jsonl(str(jsonl_path), "task_1", "ans_1", override_if_exists=True)

    assert not lock_path.exists()
