"""Offline unit tests for multiline ARIA extraction and iframe AXTree merging."""

import importlib.util
import pathlib
import sys
import types


def _load_observation_module():
    obs_path = (
        pathlib.Path(__file__).resolve().parents[2]
        / "browsergym"
        / "core"
        / "src"
        / "browsergym"
        / "core"
        / "observation.py"
    )
    stubs = {}
    for mod_name in (
        "PIL",
        "PIL.Image",
        "playwright",
        "playwright.sync_api",
        "browsergym",
        "browsergym.core",
        "browsergym.core.constants",
    ):
        if mod_name not in sys.modules:
            m = types.ModuleType(mod_name)
            stubs[mod_name] = m
            sys.modules[mod_name] = m
    if "playwright.sync_api" in stubs:
        stubs["playwright.sync_api"].Page = object
    if "browsergym.core.constants" in stubs:
        stubs["browsergym.core.constants"].BROWSERGYM_ID_ATTRIBUTE = "bid"
        stubs["browsergym.core.constants"].BROWSERGYM_SETOFMARKS_ATTRIBUTE = "browsergym_set_of_marks"
        stubs["browsergym.core.constants"].BROWSERGYM_VISIBILITY_ATTRIBUTE = "browsergym_visibility_ratio"

    try:
        spec = importlib.util.spec_from_file_location("browsergym.core.observation", obs_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for mod_name in stubs:
            sys.modules.pop(mod_name, None)


def test_extract_data_items_from_aria_multiline():
    mod = _load_observation_module()
    data_items, original = mod.extract_data_items_from_aria("browsergym_id_a12 Line 1\nLine 2")
    assert data_items == ("a12",)
    assert original == "Line 1\nLine 2"


def test_extract_merged_axtree_handles_missing_child_ids(monkeypatch):
    mod = _load_observation_module()

    class _FakeCDP:
        def send(self, method, params=None):
            if method == "DOM.describeNode":
                return {"node": {"frameId": "child_frame"}}
            return {}

        def detach(self):
            pass

    class _FakeContext:
        def new_cdp_session(self, page):
            return _FakeCDP()

    class _FakePage:
        context = _FakeContext()

    fake_frame_axtrees = {
        "root_frame": {
            "nodes": [
                {
                    "nodeId": "1",
                    "frameId": "root_frame",
                    "role": {"value": "RootWebArea"},
                    "childIds": ["2"],
                },
                {
                    "nodeId": "2",
                    "role": {"value": "Iframe"},
                    "backendDOMNodeId": 99,
                    # Intentionally omit "childIds" as CDP can for empty/iframe nodes
                },
            ]
        },
        "child_frame": {
            "nodes": [
                {
                    "nodeId": "10",
                    "frameId": "child_frame",
                    "role": {"value": "RootWebArea"},
                }
            ]
        },
    }

    monkeypatch.setattr(mod, "extract_all_frame_axtrees", lambda page: fake_frame_axtrees)
    merged = mod.extract_merged_axtree(_FakePage())
    iframe_node = next(n for n in merged["nodes"] if n["nodeId"] == "2")
    assert iframe_node["childIds"] == ["10"]
