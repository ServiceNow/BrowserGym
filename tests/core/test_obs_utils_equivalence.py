"""Offline byte-for-byte equivalence tests for flatten_dom_to_str, flatten_axtree_to_str, and prune_html."""

from bs4 import BeautifulSoup

from browsergym.core.constants import (
    BROWSERGYM_ID_ATTRIBUTE as BID_ATTR,
    BROWSERGYM_SETOFMARKS_ATTRIBUTE as SOM_ATTR,
    BROWSERGYM_VISIBILITY_ATTRIBUTE as VIS_ATTR,
)
from browsergym.utils.obs import flatten_axtree_to_str, flatten_dom_to_str, prune_html


def _reference_flatten_dom_to_str(
    dom_snapshot,
    extra_properties=None,
    with_visible=False,
    with_clickable=False,
    with_center_coords=False,
    with_bounding_box_coords=False,
    with_som=False,
    filter_visible_only=False,
    filter_with_bid_only=False,
    filter_som_only=False,
    coord_decimals=0,
    hide_bid_if_invisible=False,
    hide_all_bids=False,
):
    import html as html_lib
    from collections import defaultdict

    from browsergym.utils.obs import _process_bid

    def to_string(idx):
        return None if idx == -1 else dom_snapshot["strings"][idx]

    def parse_document(document_idx):
        nodes = dom_snapshot["documents"][document_idx]["nodes"]
        node_children = defaultdict(list)
        for node_idx, parent_idx in enumerate(nodes["parentIndex"]):
            if parent_idx != -1:
                node_children[parent_idx].append(node_idx)

        cdi_index = nodes["contentDocumentIndex"]["index"]
        cdi_value = nodes["contentDocumentIndex"]["value"]
        cdi_map = dict(zip(cdi_index, cdi_value))

        def dfs(node_idx, parent_node_skipped):
            node_type = nodes["nodeType"][node_idx]
            node_name = to_string(nodes["nodeName"][node_idx])
            node_value = to_string(nodes["nodeValue"][node_idx])
            html_before = ""
            html_after = ""
            skip_node = False

            if node_type in (3, 4):
                if not parent_node_skipped and node_value is not None:
                    html_before += html_lib.escape(node_value, quote=False)
            elif node_type in (7, 8, 9, 10, 11):
                skip_node = True
            else:
                assert node_type == 1
                tag_name = node_name.lower().strip()
                attributes = []
                bid = None
                node_attr_idxs = nodes["attributes"][node_idx]
                for i in range(0, len(node_attr_idxs), 2):
                    attr_name = to_string(node_attr_idxs[i])
                    attr_value = to_string(node_attr_idxs[i + 1])
                    if attr_name == BID_ATTR:
                        bid = attr_value
                    elif attr_name in (VIS_ATTR, SOM_ATTR):
                        pass
                    else:
                        if attr_value is None:
                            attributes.append(f"{attr_name}")
                        else:
                            attributes.append(f'{attr_name}="{html_lib.escape(attr_value)}"')

                skip_node, extra_attributes_to_print = _process_bid(
                    bid,
                    extra_properties=extra_properties,
                    with_visible=with_visible,
                    with_clickable=with_clickable,
                    with_center_coords=with_center_coords,
                    with_bounding_box_coords=with_bounding_box_coords,
                    with_som=with_som,
                    filter_visible_only=filter_visible_only,
                    filter_with_bid_only=filter_with_bid_only,
                    filter_som_only=filter_som_only,
                    coord_decimals=coord_decimals,
                )
                attributes = extra_attributes_to_print + attributes
                if not (
                    hide_all_bids
                    or bid is None
                    or (
                        hide_bid_if_invisible
                        and extra_properties.get(bid, {}).get("visibility", 0) < 0.5
                    )
                ):
                    attributes.insert(0, f'bid="{bid}"')

                if not skip_node:
                    html_before += f"<{tag_name}" + " ".join([""] + attributes) + ">"
                    html_after += f"</{tag_name}>"

            html = html_before
            if node_idx in cdi_map:
                sub_idx = cdi_map[node_idx]
                if sub_idx != -1:
                    html += parse_document(sub_idx)
            for child_idx in node_children[node_idx]:
                html += dfs(child_idx, skip_node)
            html += html_after
            return html

        return BeautifulSoup(dfs(0, False), "lxml").prettify()

    return parse_document(0)


def _reference_flatten_axtree_to_str(
    AX_tree,
    extra_properties=None,
    with_visible=False,
    with_clickable=False,
    with_center_coords=False,
    with_bounding_box_coords=False,
    with_som=False,
    skip_generic=True,
    filter_visible_only=False,
    filter_with_bid_only=False,
    filter_som_only=False,
    coord_decimals=0,
    ignored_roles=("LineBreak",),
    ignored_properties=(
        "editable",
        "readonly",
        "level",
        "settable",
        "multiline",
        "invalid",
        "focusable",
    ),
    remove_redundant_static_text=True,
    hide_bid_if_invisible=False,
    hide_all_children=False,
    hide_all_bids=False,
):
    from browsergym.utils.obs import _process_bid

    node_id_to_idx = {n["nodeId"]: idx for idx, n in enumerate(AX_tree["nodes"])}

    def dfs(node_idx, depth, parent_node_filtered, parent_node_name):
        tree_str = ""
        node = AX_tree["nodes"][node_idx]
        indent = "\t" * depth
        skip_node = False
        filter_node = False
        node_role = node["role"]["value"]
        node_name = ""

        if node_role in ignored_roles or "name" not in node:
            skip_node = True
        else:
            node_name = node["name"]["value"]
            node_value = (
                node["value"]["value"] if ("value" in node and "value" in node["value"]) else None
            )
            bid = node.get("browsergym_id", None)
            attributes = []
            for prop in node.get("properties", []):
                if "value" not in prop or "value" not in prop["value"]:
                    continue
                prop_name = prop["name"]
                prop_value = prop["value"]["value"]
                if prop_name in ignored_properties:
                    continue
                elif prop_name in ("required", "focused", "atomic"):
                    if prop_value:
                        attributes.append(prop_name)
                else:
                    attributes.append(f"{prop_name}={repr(prop_value)}")

            if skip_generic and node_role == "generic" and not attributes:
                skip_node = True
            if hide_all_children and parent_node_filtered:
                skip_node = True
            if node_role == "StaticText":
                if parent_node_filtered:
                    skip_node = True
                elif remove_redundant_static_text and node_name in parent_node_name:
                    skip_node = True
            else:
                filter_node, extra_attrs = _process_bid(
                    bid,
                    extra_properties=extra_properties,
                    with_visible=with_visible,
                    with_clickable=with_clickable,
                    with_center_coords=with_center_coords,
                    with_bounding_box_coords=with_bounding_box_coords,
                    with_som=with_som,
                    filter_visible_only=filter_visible_only,
                    filter_with_bid_only=filter_with_bid_only,
                    filter_som_only=filter_som_only,
                    coord_decimals=coord_decimals,
                )
                skip_node = skip_node or filter_node
                attributes = extra_attrs + attributes

            if not skip_node:
                if node_role == "generic" and not node_name:
                    node_str = f"{node_role}"
                else:
                    node_str = f"{node_role} {repr(node_name.strip())}"
                if not (
                    hide_all_bids
                    or bid is None
                    or (
                        hide_bid_if_invisible
                        and extra_properties.get(bid, {}).get("visibility", 0) < 0.5
                    )
                ):
                    node_str = f"[{bid}] " + node_str
                if node_value is not None:
                    node_str += f' value={repr(node["value"]["value"])}'
                if attributes:
                    node_str += ", ".join([""] + attributes)
                tree_str += f"{indent}{node_str}"

        for child_node_id in node["childIds"]:
            if child_node_id not in node_id_to_idx or child_node_id == node["nodeId"]:
                continue
            child_depth = depth if skip_node else (depth + 1)
            child_str = dfs(
                node_id_to_idx[child_node_id],
                child_depth,
                parent_node_filtered=filter_node,
                parent_node_name=node_name,
            )
            if child_str:
                if tree_str:
                    tree_str += "\n"
                tree_str += child_str
        return tree_str

    return dfs(0, 0, False, "")


def _reference_prune_html(html: str) -> str:
    import re

    h = re.sub(r"\n", " ", html)
    h = re.sub(r"<!--(.*?)-->", "", h, flags=re.MULTILINE)
    soup = BeautifulSoup(h, "lxml")
    for tag in reversed(soup.find_all()):
        if tag.name in ("html", "body"):
            tag.unwrap()
        elif tag.name in ("style", "link", "script", "br"):
            tag.decompose()
        elif tag.name in ("div", "span", "i", "p") and len(tag.attrs) == 1 and tag.has_attr("bid"):
            if not tag.contents:
                tag.decompose()
            else:
                tag.unwrap()
    return soup.prettify()


def _build_rich_dom_snapshot():
    """Build a multi-iframe DOM covering void tags, special chars, CDATA, scripts, pre, hidden nodes, and nested iframes."""
    strings = [
        "#document",  # 0
        "html",  # 1
        "head",  # 2
        "title",  # 3
        "body",  # 4
        "main",  # 5
        "div",  # 6
        "span",  # 7
        "p",  # 8
        "a",  # 9
        "button",  # 10
        "input",  # 11
        "br",  # 12
        "img",  # 13
        "iframe",  # 14
        "pre",  # 15
        "#text",  # 16
        "#cdata-section",  # 17
        "#comment",  # 18
        BID_ATTR,  # 19
        VIS_ATTR,  # 20
        SOM_ATTR,  # 21
        "class",  # 22
        "href",  # 23
        "type",  # 24
        "checked",  # 25
        "title",  # 26
        "disabled",  # 27
        "0",  # 28
        "1",  # 29
        "1.0",  # 30
        "0.2",  # 31
        "card row",  # 32
        "/search?a=1&b=2",  # 33
        "checkbox",  # 34
        "",  # 35
        'Say "hi" & <wave>',  # 36
        "Test Page",  # 37
        "  code < 1 && b > 2  ",  # 38
        "Hidden text",  # 39
        "Hidden item",  # 40
        "ignored comment",  # 41
        "b0",  # 42
        "b1",  # 43
        "b2",  # 44
        "b3",  # 45
        "b4",  # 46
        "b5",  # 47
        "b6",  # 48
        "b7",  # 49
        "a1",  # 50
        "a2",  # 51
        "a3",  # 52
        "a4",  # 53
        "a5",  # 54
        "a6",  # 55
        "a7",  # 56
        "a8",  # 57
        "a9",  # 58
        "a10",  # 59
        "a11",  # 60
        "a12",  # 61
        "a13",  # 62
        "a14",  # 63
        "a15",  # 64
        "a16",  # 65
    ]

    doc0 = {
        "nodes": {
            "parentIndex": [-1, 0, 1, 2, 1, 4, 5, 5, 6, 7, 7, 7, 5, 5, 5, 5, 14, 16, 16, 16],
            "nodeType": [9, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
            "nodeName": [
                0,
                1,
                2,
                3,
                4,
                5,
                6,
                6,
                9,
                10,
                11,
                12,
                13,
                8,
                15,
                14,
                0,
                1,
                2,
                4,
            ],
            "nodeValue": [
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
                -1,
            ],
            "attributes": [
                [],
                [19, 28, 20, 30, 21, 28],
                [19, 43, 20, 31, 21, 28],
                [19, 44, 20, 31, 21, 28],
                [19, 45, 20, 30, 21, 28],
                [19, 46, 20, 30, 21, 28, 22, 32],
                [19, 50, 20, 30, 21, 28],  # div with ONLY bid -> unwrap in prune_html
                [
                    19,
                    51,
                    20,
                    31,
                    21,
                    28,
                ],  # hidden div with ONLY bid -> skip under filter_visible_only
                [19, 52, 20, 30, 21, 29, 23, 33, 26, 36],  # link with special chars in title & href
                [19, 53, 20, 30, 21, 29, 22, 32, 27, 35],  # button with valueless disabled
                [19, 54, 20, 30, 21, 29, 24, 34, 25, 35],  # void input with boolean checked
                [19, 55, 20, 30, 21, 28],  # void br
                [19, 56, 20, 30, 21, 28, 26, 36],  # void img with quotes in alt/title
                [19, 57, 20, 30, 21, 28, 22, 32],
                [19, 58, 20, 30, 21, 28],  # pre tag
                [19, 59, 20, 30, 21, 29, 22, 32],  # iframe (node 15 -> doc 1)
                # doc 1 (iframe subdocument)
                [],
                [19, 60, 20, 30, 21, 28],  # inner html
                [19, 61, 20, 30, 21, 28],  # inner head
                [19, 62, 20, 30, 21, 28],  # inner body
            ],
            "contentDocumentIndex": {"index": [15], "value": [1]},
        }
    }
    doc1 = {
        "nodes": {
            "parentIndex": [-1, 0, 1, 1, 3, 3],
            "nodeType": [9, 1, 1, 1, 1, 1],
            "nodeName": [0, 1, 2, 4, 8, 6],
            "nodeValue": [-1, -1, -1, -1, -1, -1],
            "attributes": [
                [],
                [19, 60, 20, 30, 21, 28],
                [19, 61, 20, 30, 21, 28],
                [19, 62, 20, 30, 21, 28],
                [19, 63, 20, 30, 21, 28],
                [19, 64, 20, 30, 21, 28],
            ],
            "contentDocumentIndex": {"index": [], "value": []},
        }
    }
    return {"strings": strings, "documents": [doc0, doc1]}


def _build_extra_properties():
    return {
        "0": {
            "visibility": 1.0,
            "bbox": [0.0, 0.0, 800.0, 600.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "b0": {
            "visibility": 1.0,
            "bbox": [0.0, 0.0, 800.0, 600.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "b1": {
            "visibility": 0.2,
            "bbox": [0.0, 0.0, 0.0, 0.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "b2": {"visibility": 0.2, "bbox": None, "clickable": False, "set_of_marks": False},
        "b3": {
            "visibility": 1.0,
            "bbox": [0.0, 0.0, 800.0, 600.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "b4": {
            "visibility": 1.0,
            "bbox": [10.0, 20.0, 780.0, 500.0],
            "clickable": True,
            "set_of_marks": True,
        },
        "b5": {
            "visibility": 0.2,
            "bbox": [10.0, 20.0, 100.0, 20.0],
            "clickable": True,
            "set_of_marks": False,
        },
        "a1": {
            "visibility": 1.0,
            "bbox": [12.0, 22.0, 96.0, 18.0],
            "clickable": True,
            "set_of_marks": True,
        },
        "a2": {
            "visibility": 0.2,
            "bbox": [12.0, 42.0, 96.0, 18.0],
            "clickable": True,
            "set_of_marks": False,
        },
        "a3": {
            "visibility": 1.0,
            "bbox": [12.0, 62.0, 80.0, 16.0],
            "clickable": True,
            "set_of_marks": True,
        },
        "a4": {
            "visibility": 1.0,
            "bbox": [100.0, 62.0, 60.0, 20.0],
            "clickable": True,
            "set_of_marks": True,
        },
        "a5": {
            "visibility": 1.0,
            "bbox": [170.0, 62.0, 16.0, 16.0],
            "clickable": True,
            "set_of_marks": True,
        },
        "a6": {
            "visibility": 1.0,
            "bbox": [170.0, 62.0, 0.0, 0.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a7": {
            "visibility": 1.0,
            "bbox": [190.0, 62.0, 32.0, 32.0],
            "clickable": True,
            "set_of_marks": True,
        },
        "a8": {
            "visibility": 1.0,
            "bbox": [10.0, 90.0, 200.0, 20.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a9": {
            "visibility": 1.0,
            "bbox": [10.0, 115.0, 100.0, 30.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a10": {
            "visibility": 1.0,
            "bbox": [10.0, 150.0, 300.0, 200.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a11": {
            "visibility": 1.0,
            "bbox": [20.0, 160.0, 280.0, 180.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a12": {
            "visibility": 1.0,
            "bbox": [20.0, 160.0, 280.0, 180.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a13": {
            "visibility": 1.0,
            "bbox": [20.0, 160.0, 280.0, 180.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a14": {
            "visibility": 1.0,
            "bbox": [20.0, 160.0, 280.0, 180.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a15": {
            "visibility": 1.0,
            "bbox": [25.0, 165.0, 0.0, 0.0],
            "clickable": False,
            "set_of_marks": False,
        },
        "a16": {
            "visibility": 1.0,
            "bbox": [25.0, 165.0, 0.0, 0.0],
            "clickable": False,
            "set_of_marks": False,
        },
    }


def test_flatten_dom_to_str_byte_for_byte_equivalence():
    snap = _build_rich_dom_snapshot()
    extra = _build_extra_properties()

    configs = [
        dict(),
        dict(extra_properties=extra),
        dict(
            extra_properties=extra,
            with_visible=True,
            with_clickable=True,
            with_center_coords=True,
            with_bounding_box_coords=True,
            with_som=True,
            coord_decimals=2,
        ),
        dict(extra_properties=extra, filter_visible_only=True, hide_bid_if_invisible=True),
        dict(extra_properties=extra, filter_som_only=True),
        dict(extra_properties=extra, filter_with_bid_only=True, hide_all_bids=True),
    ]

    for cfg in configs:
        expected = _reference_flatten_dom_to_str(snap, **cfg)
        actual = flatten_dom_to_str(snap, **cfg)
        assert actual == expected, f"Mismatch for config={cfg}"


def test_flatten_dom_to_str_reparenting_fallback_equivalence():
    # DOM with <p> containing <div> and <script> in <body> triggers BS4 HTML4 reparenting fallback
    strings = [
        "#document",
        "html",
        "body",
        "p",
        "div",
        "script",
        "#text",
        BID_ATTR,
        VIS_ATTR,
        SOM_ATTR,
        "0",
        "1",
        "1.0",
        "hello",
        "world",
        "var x = 1 < 2;",
    ]
    snap = {
        "strings": strings,
        "documents": [
            {
                "nodes": {
                    "parentIndex": [-1, 0, 1, 2, 3, 2, 3, 4, 5],
                    "nodeType": [9, 1, 1, 1, 1, 1, 3, 3, 3],
                    "nodeName": [0, 1, 2, 3, 4, 5, 6, 6, 6],
                    "nodeValue": [-1, -1, -1, -1, -1, -1, 13, 14, 15],
                    "attributes": [
                        [],
                        [7, 10, 8, 12, 9, 10],
                        [7, 10, 8, 12, 9, 10],
                        [7, 10, 8, 12, 9, 10],
                        [7, 10, 8, 12, 9, 10],
                        [7, 10, 8, 12, 9, 10],
                        [],
                        [],
                        [],
                    ],
                    "contentDocumentIndex": {"index": [], "value": []},
                }
            }
        ],
    }
    expected = _reference_flatten_dom_to_str(snap)
    actual = flatten_dom_to_str(snap)
    assert actual == expected


def test_flatten_axtree_to_str_byte_for_byte_equivalence():
    ax_tree = {
        "nodes": [
            {
                "nodeId": "1",
                "role": {"value": "RootWebArea"},
                "name": {"value": "Page"},
                "childIds": ["2", "missing", "1"],
            },
            {
                "nodeId": "2",
                "role": {"value": "navigation"},
                "name": {"value": "Main Nav"},
                "browsergym_id": "n1",
                "value": {"value": "nav-val"},
                "properties": [
                    {"name": "focusable", "value": {"value": True}},  # ignored
                    {"name": "required", "value": {"value": True}},
                    {"name": "focused", "value": {"value": False}},
                    {"name": "atomic", "value": {"value": True}},
                    {"name": "custom", "value": {"value": "abc"}},
                ],
                "childIds": ["3", "4", "5", "6", "7"],
            },
            {
                "nodeId": "3",
                "role": {"value": "LineBreak"},
                "name": {"value": "\n"},
                "childIds": [],
            },
            {"nodeId": "4", "role": {"value": "generic"}, "name": {"value": ""}, "childIds": ["8"]},
            {
                "nodeId": "5",
                "role": {"value": "StaticText"},
                "name": {"value": "Main Nav"},
                "childIds": [],
            },
            {
                "nodeId": "6",
                "role": {"value": "StaticText"},
                "name": {"value": "Extra label"},
                "childIds": [],
            },
            {
                "nodeId": "7",
                "role": {"value": "button"},
                "name": {"value": "  Submit  "},
                "browsergym_id": "b1",
                "childIds": [],
            },
            {
                "nodeId": "8",
                "role": {"value": "link"},
                "name": {"value": "Home"},
                "browsergym_id": "b2",
                "childIds": [],
            },
        ]
    }
    extra = {
        "n1": {
            "visibility": 1.0,
            "bbox": [0.0, 0.0, 400.0, 50.0],
            "clickable": True,
            "set_of_marks": False,
        },
        "b1": {
            "visibility": 1.0,
            "bbox": [10.0, 20.0, 80.0, 30.0],
            "clickable": True,
            "set_of_marks": True,
        },
        "b2": {
            "visibility": 0.2,
            "bbox": [100.0, 20.0, 60.0, 20.0],
            "clickable": False,
            "set_of_marks": False,
        },
    }

    configs = [
        dict(),
        dict(extra_properties=extra),
        dict(
            extra_properties=extra,
            with_visible=True,
            with_clickable=True,
            with_center_coords=True,
            with_bounding_box_coords=True,
            with_som=True,
            coord_decimals=1,
        ),
        dict(extra_properties=extra, filter_visible_only=True, hide_bid_if_invisible=True),
        dict(extra_properties=extra, filter_som_only=True),
        dict(extra_properties=extra, filter_with_bid_only=True, hide_all_bids=True),
        dict(extra_properties=extra, filter_visible_only=True, hide_all_children=True),
        dict(skip_generic=False, remove_redundant_static_text=False),
    ]

    for cfg in configs:
        expected = _reference_flatten_axtree_to_str(ax_tree, **cfg)
        actual = flatten_axtree_to_str(ax_tree, **cfg)
        assert actual == expected, f"Mismatch for config={cfg}"


def test_prune_html_byte_for_byte_equivalence_edge_cases():
    cases = [
        # Standard DOM with unwrapping & nested bottom-up decomposition
        '<html bid="0">\n <body bid="1">\n  <div bid="2">\n   <div bid="3">\n   </div>\n  </div>\n  <div bid="4">\n   <br bid="5"/>\n  </div>\n  <div bid="6">\n   <script>\n    var a = 1 < 2;\n   </script>\n  </div>\n  <div bid="7">\n   <span bid="8">\n    Hello <b>World</b>\n   </span>\n  </div>\n  <div bid="9">\n   <span bid="10">\n   </span>\n  </div>\n  <p bid="11">\n   <input bid="12" checked="" type="checkbox"/>\n   <a bid="13" href="/x?a=1&amp;b=2">\n    Link\n   </a>\n  </p>\n </body>\n</html>\n',
        # HTML comments
        '<div bid="1"><!-- keep\naway -->hello<!-- c2 --></div>',
        # p containing div (HTML4 reparenting -> triggers fallback cleanly)
        '<p>hello<div bid="1">world</div></p>',
        # Unclosed / malformed HTML (triggers fallback cleanly)
        '<div bid="1"><span>unclosed',
        # Empty div with only whitespace
        '<div bid="1">   \n   </div>',
        # Pre tag
        "<pre>  line1\n  line2  </pre>",
        # Fragment without html/body
        '<div bid="1">hello</div>',
    ]
    for html_in in cases:
        expected = _reference_prune_html(html_in)
        actual = prune_html(html_in)
        assert actual == expected, f"Mismatch for input={html_in!r}"
