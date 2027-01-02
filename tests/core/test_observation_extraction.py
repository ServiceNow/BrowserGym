"""Offline equivalence and edge-case tests for observation extraction helpers."""

import copy
import gc
import logging
import struct

import pytest
from browsergym.core import observation as obs_mod
from browsergym.core.constants import BROWSERGYM_ID_ATTRIBUTE as BID_ATTR
from browsergym.core.constants import BROWSERGYM_SETOFMARKS_ATTRIBUTE as SOM_ATTR
from browsergym.core.constants import BROWSERGYM_VISIBILITY_ATTRIBUTE as VIS_ATTR


def _reference_pop_bids_from_attribute(dom_snapshot, attr: str):
    """Reference implementation matching the original pop_bids_from_attribute semantics."""
    try:
        target_attr_name_id = dom_snapshot["strings"].index(attr)
    except ValueError:
        target_attr_name_id = -1
    if target_attr_name_id > -1:
        processed_string_ids = set()
        for document in dom_snapshot["documents"]:
            for node_attributes in document["nodes"]["attributes"]:
                for i in range(0, len(node_attributes), 2):
                    attr_name_id = node_attributes[i]
                    attr_value_id = node_attributes[i + 1]
                    if attr_name_id == target_attr_name_id:
                        attr_value = dom_snapshot["strings"][attr_value_id]
                        if attr_value_id not in processed_string_ids:
                            _, new_attr_value = obs_mod.extract_data_items_from_aria(attr_value)
                            dom_snapshot["strings"][attr_value_id] = new_attr_value
                            processed_string_ids.add(attr_value_id)
                            attr_value = new_attr_value
                        if attr_value == "":
                            del node_attributes[i : i + 2]
                        break


def _reference_extract_dom_extra_properties(dom_snapshot, scale_factor):
    """Reference implementation matching the original extract_dom_extra_properties semantics."""

    def to_string(idx):
        if idx == -1:
            return None
        return dom_snapshot["strings"][idx]

    try:
        bid_string_id = dom_snapshot["strings"].index(BID_ATTR)
    except ValueError:
        bid_string_id = -1
    try:
        vis_string_id = dom_snapshot["strings"].index(VIS_ATTR)
    except ValueError:
        vis_string_id = -1
    try:
        som_string_id = dom_snapshot["strings"].index(SOM_ATTR)
    except ValueError:
        som_string_id = -1

    doc_properties = {0: {"parent": None}}
    docs_to_process = [0]
    while docs_to_process:
        doc = docs_to_process.pop(-1)
        children = dom_snapshot["documents"][doc]["nodes"]["contentDocumentIndex"]
        for node, child_doc in zip(children["index"], children["value"]):
            doc_properties[child_doc] = {"parent": {"doc": doc, "node": node}}
            docs_to_process.append(child_doc)

        parent = doc_properties[doc]["parent"]
        if parent:
            parent_doc = parent["doc"]
            parent_node = parent["node"]
            try:
                node_layout_idx = dom_snapshot["documents"][parent_doc]["layout"][
                    "nodeIndex"
                ].index(parent_node)
            except ValueError:
                node_layout_idx = -1
            if node_layout_idx >= 0:
                node_bounds = dom_snapshot["documents"][parent_doc]["layout"]["bounds"][
                    node_layout_idx
                ]
                parent_node_abs_x = doc_properties[parent_doc]["abs_pos"]["x"] + node_bounds[0]
                parent_node_abs_y = doc_properties[parent_doc]["abs_pos"]["y"] + node_bounds[1]
            else:
                parent_node_abs_x = 0
                parent_node_abs_y = 0
        else:
            parent_node_abs_x = 0
            parent_node_abs_y = 0

        doc_properties[doc]["abs_pos"] = {
            "x": parent_node_abs_x - dom_snapshot["documents"][doc]["scrollOffsetX"],
            "y": parent_node_abs_y - dom_snapshot["documents"][doc]["scrollOffsetY"],
        }

        document = dom_snapshot["documents"][doc]
        doc_properties[doc]["nodes"] = [
            {
                "bid": None,
                "visibility": None,
                "bbox": None,
                "clickable": False,
                "set_of_marks": None,
            }
            for _ in enumerate(document["nodes"]["parentIndex"])
        ]

        for node_idx in document["nodes"]["isClickable"]["index"]:
            doc_properties[doc]["nodes"][node_idx]["clickable"] = True

        for node_idx, node_attrs in enumerate(document["nodes"]["attributes"]):
            for i in range(0, len(node_attrs), 2):
                name_string_id = node_attrs[i]
                value_string_id = node_attrs[i + 1]
                if name_string_id == bid_string_id:
                    doc_properties[doc]["nodes"][node_idx]["bid"] = to_string(value_string_id)
                if name_string_id == vis_string_id:
                    doc_properties[doc]["nodes"][node_idx]["visibility"] = float(
                        to_string(value_string_id)
                    )
                if name_string_id == som_string_id:
                    doc_properties[doc]["nodes"][node_idx]["set_of_marks"] = (
                        to_string(value_string_id) == "1"
                    )

        for node_idx, bounds, client_rect in zip(
            document["layout"]["nodeIndex"],
            document["layout"]["bounds"],
            document["layout"]["clientRects"],
        ):
            if not client_rect:
                doc_properties[doc]["nodes"][node_idx]["bbox"] = None
            else:
                doc_properties[doc]["nodes"][node_idx]["bbox"] = bounds.copy()
                doc_properties[doc]["nodes"][node_idx]["bbox"][0] += doc_properties[doc]["abs_pos"][
                    "x"
                ]
                doc_properties[doc]["nodes"][node_idx]["bbox"][1] += doc_properties[doc]["abs_pos"][
                    "y"
                ]

    extra_properties = {}
    for doc in doc_properties.keys():
        for node in doc_properties[doc]["nodes"]:
            bid = node["bid"]
            if bid:
                if bid in extra_properties:
                    obs_mod.logger.warning(f"duplicate {BID_ATTR}={repr(bid)} attribute detected")

                scaled_bbox = None
                if node["bbox"]:
                    scaled_bbox = [coord * scale_factor for coord in node["bbox"]]

                extra_properties[bid] = {
                    "visibility": node["visibility"],
                    "bbox": scaled_bbox,
                    "clickable": node["clickable"],
                    "set_of_marks": node["set_of_marks"],
                }

    return extra_properties


def _assert_float_bits_equal(a, b):
    if a is None and b is None:
        return
    assert a is not None and b is not None
    assert struct.pack("!d", a) == struct.pack("!d", b)


def _build_complex_snapshot():
    strings = [
        "#document",  # 0
        "html",  # 1
        "iframe",  # 2
        "div",  # 3
        "button",  # 4
        "#text",  # 5
        BID_ATTR,  # 6
        VIS_ATTR,  # 7
        SOM_ATTR,  # 8
        "aria-roledescription",  # 9
        "aria-description",  # 10
        "class",  # 11
        "0",  # 12
        "1",  # 13
        "1.0",  # 14
        "0.25",  # 15
        "browsergym_id_a1 ",  # 16
        "browsergym_id_a2 Primary action",  # 17
        "browsergym_id_b1 ",  # 18
        "browsergym_id_dup ",  # 19
        "Plain ARIA description",  # 20
        "",  # 21
        "browsergym_id_shared Shared desc",  # 22
        "browsergym_id_!invalid",  # 23
    ]

    # Doc 0: root with 2 iframes (node 2 -> doc 1, node 4 -> doc 2)
    doc0 = {
        "scrollOffsetX": 10,
        "scrollOffsetY": 20,
        "nodes": {
            "parentIndex": [-1, 0, 1, 1, 1, 3, 4, 4],
            "attributes": [
                [],
                [6, 12, 7, 14, 8, 12],
                [6, 12, 7, 14, 8, 12],
                [11, 12, 6, 19, 7, 14, 8, 13, 9, 16, 10, 17],
                [6, 12, 7, 15, 8, 13],
                [],  # text node
                [6, 12, 7, 14, 10, 20],  # plain aria-description
                [6, 12, 7, 14, 9, 21],  # empty aria-roledescription
            ],
            "isClickable": {"index": [3, 4]},
            "contentDocumentIndex": {"index": [2, 4], "value": [1, 2]},
        },
        "layout": {
            "nodeIndex": [1, 2, 3, 4, 6, 7],
            "bounds": [
                [0, 0, 1280, 720],
                [100, 200, 400, 300],
                [15.5, 25.25, 80, 30],
                [0, 0, 0, 0],
                [50, 60, 120, 40],
                [50, 110, 120, 40],
            ],
            "clientRects": [
                [0, 0, 1280, 720],
                [100, 200, 400, 300],
                [15.5, 25.25, 80, 30],
                [],  # empty clientRect -> bbox must be None
                [50, 60, 120, 40],
                [],  # empty clientRect
            ],
        },
    }

    # Doc 1: nested iframe inside doc 0 (node 2 -> doc 3), unsorted layout nodeIndex!
    doc1 = {
        "scrollOffsetX": 5,
        "scrollOffsetY": 15,
        "nodes": {
            "parentIndex": [-1, 0, 1, 2],
            "attributes": [
                [],
                [6, 18, 7, 14, 8, 12],
                [6, 12, 7, 14, 8, 13],
                [6, 19, 7, 14, 8, 13, 10, 22],  # duplicate bid "dup" overrides doc0's!
            ],
            "isClickable": {"index": [3, 2]},  # unsorted clickable indices
            "contentDocumentIndex": {"index": [2], "value": [3]},
        },
        "layout": {
            "nodeIndex": [3, 1, 2],  # intentionally unsorted!
            "bounds": [
                [30, 40, 90, 25],
                [0, 0, 500, 500],
                [10, 20, 200, 150],
            ],
            "clientRects": [
                [30, 40, 90, 25],
                [0, 0, 500, 500],
                [10, 20, 200, 150],
            ],
        },
    }

    # Doc 2: leaf iframe (not in layout -> parent abs_pos falls back to 0,0)
    doc2 = {
        "scrollOffsetX": 2,
        "scrollOffsetY": 3,
        "nodes": {
            "parentIndex": [-1, 0, 1],
            "attributes": [
                [],
                [6, 18, 7, 14],
                [10, 22],  # shares attr_value_id 22 with doc1 node 3, has no bid
            ],
            "isClickable": {"index": []},
            "contentDocumentIndex": {"index": [], "value": []},
        },
        "layout": {
            "nodeIndex": [1],
            "bounds": [[11, 13, 50, 50]],
            "clientRects": [[11, 13, 50, 50]],
        },
    }

    # Doc 3: deeply nested iframe (level 3)
    doc3 = {
        "scrollOffsetX": 0,
        "scrollOffsetY": 0,
        "nodes": {
            "parentIndex": [-1, 0],
            "attributes": [
                [],
                [6, 18, 7, 14, 9, 23],  # invalid prefix string -> preserved
            ],
            "isClickable": {"index": [1]},
            "contentDocumentIndex": {"index": [], "value": []},
        },
        "layout": {
            "nodeIndex": [1],
            "bounds": [[5, 6, 7, 8]],
            "clientRects": [[5, 6, 7, 8]],
        },
    }

    # Doc 4: unreachable document (must be ignored)
    doc4 = copy.deepcopy(doc3)

    return {
        "strings": strings,
        "documents": [doc0, doc1, doc2, doc3, doc4],
    }


@pytest.mark.parametrize("scale_factor", [1.0, 1.5, 2.25])
def test_extract_dom_extra_properties_exact_equivalence(scale_factor, caplog):
    snap_ref = _build_complex_snapshot()
    snap_opt = copy.deepcopy(snap_ref)

    with caplog.at_level(logging.WARNING, logger=obs_mod.logger.name):
        caplog.clear()
        ref = _reference_extract_dom_extra_properties(snap_ref, scale_factor)
        ref_warnings = [r.getMessage() for r in caplog.records]

        caplog.clear()
        opt = obs_mod.extract_dom_extra_properties(snap_opt, scale_factor)
        opt_warnings = [r.getMessage() for r in caplog.records]

    assert opt == ref
    assert list(opt.keys()) == list(ref.keys())
    assert opt_warnings == ref_warnings
    assert len(opt_warnings) == 8

    for bid in ref:
        _assert_float_bits_equal(opt[bid]["visibility"], ref[bid]["visibility"])
        if ref[bid]["bbox"] is None:
            assert opt[bid]["bbox"] is None
        else:
            for a, b in zip(opt[bid]["bbox"], ref[bid]["bbox"]):
                _assert_float_bits_equal(a, b)
            assert type(opt[bid]["bbox"][0]) is type(ref[bid]["bbox"][0])


def test_extract_dom_extra_properties_missing_attributes():
    # Missing BID_ATTR -> empty dict
    snap_no_bid = {
        "strings": ["#document", "html"],
        "documents": [
            {
                "scrollOffsetX": 0,
                "scrollOffsetY": 0,
                "nodes": {
                    "parentIndex": [-1, 0],
                    "attributes": [[], []],
                    "isClickable": {"index": []},
                    "contentDocumentIndex": {"index": [], "value": []},
                },
                "layout": {"nodeIndex": [], "bounds": [], "clientRects": []},
            }
        ],
    }
    assert obs_mod.extract_dom_extra_properties(snap_no_bid, 1.0) == {}

    # Present BID_ATTR, missing VIS_ATTR and SOM_ATTR -> None values
    snap_only_bid = {
        "strings": ["#document", "html", BID_ATTR, "a1"],
        "documents": [
            {
                "scrollOffsetX": 0,
                "scrollOffsetY": 0,
                "nodes": {
                    "parentIndex": [-1, 0],
                    "attributes": [[], [2, 3]],
                    "isClickable": {"index": []},
                    "contentDocumentIndex": {"index": [], "value": []},
                },
                "layout": {"nodeIndex": [], "bounds": [], "clientRects": []},
            }
        ],
    }
    assert obs_mod.extract_dom_extra_properties(
        snap_only_bid, 1.0
    ) == _reference_extract_dom_extra_properties(snap_only_bid, 1.0)


def test_pop_bids_from_attribute_exact_equivalence():
    snap_ref = _build_complex_snapshot()
    snap_opt = copy.deepcopy(snap_ref)

    for attr in ("aria-roledescription", "aria-description", "nonexistent-attr"):
        _reference_pop_bids_from_attribute(snap_ref, attr)
        obs_mod.pop_bids_from_attribute(snap_opt, attr)

    assert snap_opt == snap_ref


def test_extract_data_items_from_aria_logging_equivalence(caplog):
    # Matching string
    assert obs_mod.extract_data_items_from_aria("browsergym_id_a12 Hello") == (("a12",), "Hello")
    assert obs_mod.extract_data_items_from_aria("browsergym_id_a12 ") == (("a12",), "")

    # Non-matching string should not emit log when logger threshold is higher
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=obs_mod.logger.name):
        res = obs_mod.extract_data_items_from_aria("plain text", log_level=logging.DEBUG)
        assert res == ([], "plain text")
        assert caplog.records == []

    # Non-matching string emits log when level is enabled
    with caplog.at_level(logging.DEBUG, logger=obs_mod.logger.name):
        res = obs_mod.extract_data_items_from_aria("plain text", log_level=logging.DEBUG)
        assert res == ([], "plain text")
        assert len(caplog.records) == 1


def test_extract_all_frame_axtrees_aria_cleanup_equivalence():
    base_axtree = {
        "nodes": [
            {
                "nodeId": "1",
                "role": {"value": "button"},
                "properties": [
                    {"name": "roledescription", "value": {"value": "browsergym_id_a1 "}},
                    {"name": "focused", "value": {"value": False}},
                ],
                "description": {"value": "browsergym_id_fallback ShouldNotOverride"},
            },
            {
                "nodeId": "2",
                "role": {"value": "link"},
                "properties": [
                    {"name": "roledescription", "value": {"value": "browsergym_id_a2 Role label"}},
                ],
                "description": {"value": "browsergym_id_a2 "},
            },
            {
                "nodeId": "3",
                "role": {"value": "StaticText"},
                "description": {"value": "browsergym_id_a3 Fallback label"},
            },
            {
                "nodeId": "4",
                "role": {"value": "StaticText"},
                "description": {"value": "Plain ARIA description"},
            },
            {
                "nodeId": "5",
                "role": {"value": "generic"},
                "description": {"value": "browsergym_id_a4 "},
            },
            {
                "nodeId": "6",
                "role": {"value": "generic"},
            },
        ]
    }

    class _FakeCDP:
        def send(self, method, params=None):
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"id": "f0"}}}
            if method == "Accessibility.getFullAXTree":
                return copy.deepcopy(base_axtree)
            return {}

        def detach(self):
            pass

    class _FakeContext:
        def new_cdp_session(self, page):
            return _FakeCDP()

    class _FakePage:
        context = _FakeContext()

    result = obs_mod.extract_all_frame_axtrees(_FakePage())["f0"]["nodes"]
    assert result[0]["browsergym_id"] == "a1"
    assert len(result[0]["properties"]) == 1
    assert result[0]["description"]["value"] == "ShouldNotOverride"

    assert result[1]["browsergym_id"] == "a2"
    assert result[1]["properties"][0]["value"]["value"] == "Role label"
    assert "description" not in result[1]

    assert result[2]["browsergym_id"] == "a3"
    assert result[2]["description"]["value"] == "Fallback label"

    assert "browsergym_id" not in result[3]
    assert result[3]["description"]["value"] == "Plain ARIA description"

    assert result[4]["browsergym_id"] == "a4"
    assert "description" not in result[4]

    assert "browsergym_id" not in result[5]


def test_post_extract_reuses_frame_element_handle():
    calls = {"frame_element": 0, "evaluate": 0}

    class _FakeElem:
        def content_frame(self):
            return self._frame

        def get_attribute(self, name):
            if name == "sandbox":
                return None
            if name == BID_ATTR:
                return "a"
            return None

    class _FakeFrame:
        def __init__(self, name, is_main=False):
            self.name = name
            self._is_main = is_main
            self._elem = _FakeElem()
            self._elem._frame = self

        def frame_element(self):
            calls["frame_element"] += 1
            return self._elem

        def evaluate(self, script):
            calls["evaluate"] += 1

    main_frame = _FakeFrame("main", is_main=True)
    child_frame = _FakeFrame("child")
    main_frame.child_frames = [child_frame]

    class _FakePage:
        def __init__(self):
            self.main_frame = main_frame
            self.frames = [main_frame, child_frame]

    obs_mod._post_extract(_FakePage())
    assert calls["frame_element"] == 1
    assert calls["evaluate"] == 2


def test_extract_dom_extra_properties_preserves_gc_state():
    snap = _build_complex_snapshot()
    assert gc.isenabled()
    obs_mod.extract_dom_extra_properties(snap, 1.0)
    assert gc.isenabled()
