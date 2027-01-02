import ast
import html as html_lib
import logging
import math
import re
from collections import defaultdict

import numpy as np
import PIL.Image
import PIL.ImageDraw
import PIL.ImageFont
from bs4 import BeautifulSoup

from browsergym.core.constants import BROWSERGYM_ID_ATTRIBUTE as BID_ATTR
from browsergym.core.constants import BROWSERGYM_SETOFMARKS_ATTRIBUTE as SOM_ATTR
from browsergym.core.constants import BROWSERGYM_VISIBILITY_ATTRIBUTE as VIS_ATTR

logger = logging.getLogger(__name__)

IGNORED_AXTREE_ROLES = ["LineBreak"]

IGNORED_AXTREE_PROPERTIES = (
    "editable",
    "readonly",
    "level",
    "settable",
    "multiline",
    "invalid",
    "focusable",
)

_HTML_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_HTML_PRESERVE_WS_TAGS = frozenset(("pre", "textarea"))
_HTML_RAW_TEXT_TAGS = frozenset(("script", "style"))
_HTML_HEAD_ONLY_TAGS = frozenset(
    ("base", "basefont", "bgsound", "link", "meta", "noframes", "script", "style", "title")
)
_HTML_P_CLOSING_TAGS = frozenset(
    (
        "address",
        "article",
        "aside",
        "blockquote",
        "details",
        "dialog",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hgroup",
        "hr",
        "main",
        "menu",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "ul",
    )
)
_HTML_SPECIAL_NODE_TYPES = frozenset((7, 8, 9, 10, 11))
_PRUNE_DROP_TAGS = frozenset(("style", "link", "script", "br"))
_PRUNE_UNWRAP_TAGS = frozenset(("div", "span", "i", "p"))
_SPACE_INDENTS = tuple(" " * i for i in range(128))
_TAB_INDENTS = tuple("\t" * i for i in range(128))
_BOOL_AXTREE_PROPS = frozenset(("required", "focused", "atomic"))
_HTML_COMMENT_RE = re.compile(r"<!--(.*?)-->", flags=re.MULTILINE)
_PRUNE_TOK_RE = re.compile(
    r"<!--[\s\S]*?-->|(?i:<!DOCTYPE[^>]*>)|<(/?)([a-zA-Z][^\s/>]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>|([^<]+|<)"
)
_ATTR_RE = re.compile(r'([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'=<>`]+)))?')


def _fast_prune_html(html: str) -> str | None:
    """Single-pass BS4-compatible HTML pruner & prettifier.

    Returns None on malformed HTML or HTML4 reparenting edge cases so the caller
    can fall back to BeautifulSoup(html, "lxml") for 100% byte-for-byte parity.
    """
    if not html:
        return None
    first_non_ws = html.lstrip()
    if not first_non_ws or first_non_ws[0] != "<":
        return None

    out: list[str] = []
    out_append = out.append
    indents = _SPACE_INDENTS
    n_ind = len(indents)
    void_tags = _HTML_VOID_TAGS
    drop_tags = _PRUNE_DROP_TAGS
    unwrap_tags = _PRUNE_UNWRAP_TAGS
    preserve_ws = _HTML_PRESERVE_WS_TAGS
    raw_tags = _HTML_RAW_TEXT_TAGS
    head_only = _HTML_HEAD_ONLY_TAGS
    p_closing = _HTML_P_CLOSING_TAGS

    # Stack of kept open elements: tag names
    # Parallel unwrap_stack entries: [has_kept_content, len(stack)_when_pushed]
    stack: list[str] = []
    unwrap_stack: list[list] = []
    saw_html = False
    pos = 0
    n = len(html)
    tok_match = _PRUNE_TOK_RE.match
    attr_findall = _ATTR_RE.findall

    while pos < n:
        m = tok_match(html, pos)
        if m is None:
            return None
        pos = m.end()
        tok = m.group(0)
        if tok[:9].lower() == "<!doctype":
            out_append(f"<!DOCTYPE{tok[9:]}\n")
            continue
        is_close, name, attrs_str, raw_text = m.groups()

        if raw_text is not None:
            if unwrap_stack:
                unwrap_stack[-1][0] = True
            if raw_text[0] != " " and raw_text[0] != "\t" and raw_text[0] != "\n":
                s = raw_text.rstrip()
                if s:
                    d = len(stack)
                    ind = indents[d] if d < n_ind else " " * d
                    out_append(f"{ind}{s}\n")
            else:
                s = raw_text.lstrip()
                if s:
                    d = len(stack)
                    ind = indents[d] if d < n_ind else " " * d
                    out_append(f"{ind}{s.rstrip()}\n")
            continue

        tag = name.lower()

        if not is_close:
            if tag == "html":
                saw_html = True
                continue
            if tag == "body" or tag in drop_tags:
                if tag in raw_tags:
                    if not saw_html:
                        return None
                    close_pat = f"</{tag}"
                    end_idx = html.find(close_pat, pos)
                    if end_idx == -1:
                        return None
                    gt_idx = html.find(">", end_idx)
                    if gt_idx == -1:
                        return None
                    pos = gt_idx + 1
                continue

            if stack:
                top = stack[-1]
                if top == "p" and tag in p_closing:
                    return None
                if tag == "a" and "a" in stack:
                    return None
                if top == "head" and len(stack) == 1 and tag not in head_only:
                    return None
                if tag == "head":
                    return None

            d = len(stack)
            if tag in unwrap_tags and attrs_str and (attrs_str[0] == " " or attrs_str[0] == "\t"):
                # Fast check for single-attribute bid-only unwrap tag without full attr_findall
                stripped = attrs_str.lstrip()
                if stripped.startswith(BID_ATTR) and "=" in stripped:
                    eq_pos = len(BID_ATTR)
                    if stripped[eq_pos] == "=":
                        rest = stripped[eq_pos + 1 :]
                        if rest and rest[0] in ('"', "'") and rest[-1] == rest[0]:
                            q = rest[0]
                            if q not in rest[1:-1] and (q == '"' or '"' not in rest[1:-1]):
                                unwrap_stack.append([False, d])
                                continue

            attrs: list[tuple[str, str]] = []
            if attrs_str:
                if "<" in attrs_str or attrs_str.count('"') % 2 or attrs_str.count("'") % 2:
                    return None
                for k, v1, v2, v3 in attr_findall(attrs_str):
                    val = v1 or v2 or v3
                    if (
                        (v2 and ('"' in v2 or ">" in v2))
                        or (v1 and ">" in v1)
                        or "'" in k
                        or "'" in v3
                    ):
                        return None
                    attrs.append((k.lower(), val))

            if tag in unwrap_tags and len(attrs) == 1 and attrs[0][0] == BID_ATTR:
                unwrap_stack.append([False, d])
                continue

            if unwrap_stack:
                unwrap_stack[-1][0] = True

            if len(attrs) > 1:
                attrs.sort()

            ind = indents[d] if d < n_ind else " " * d
            if attrs:
                parts = [ind, "<", tag]
                for k, v in attrs:
                    parts.append(f' {k}="{v}"')
                if tag in void_tags:
                    parts.append("/>\n")
                elif tag in preserve_ws:
                    parts.append(">")
                else:
                    parts.append(">\n")
                out_append("".join(parts))
            else:
                if tag in void_tags:
                    out_append(f"{ind}<{tag}/>\n")
                elif tag in preserve_ws:
                    out_append(f"{ind}<{tag}>")
                else:
                    out_append(f"{ind}<{tag}>\n")

            if tag in preserve_ws:
                close_pat = f"</{tag}"
                end_idx = html.find(close_pat, pos)
                if end_idx == -1 or "\n" in html[pos:end_idx]:
                    return None
                gt_idx = html.find(">", end_idx)
                if gt_idx == -1:
                    return None
                out_append(f"{html[pos:end_idx]}</{tag}>\n")
                pos = gt_idx + 1
            elif tag in raw_tags:
                close_pat = f"</{tag}"
                end_idx = html.find(close_pat, pos)
                if end_idx == -1:
                    return None
                gt_idx = html.find(">", end_idx)
                if gt_idx == -1:
                    return None
                body_text = html[pos:end_idx]
                s = body_text.lstrip()
                if s:
                    cd = d + 1
                    cind = indents[cd] if cd < n_ind else " " * cd
                    out_append(f"{cind}{s.rstrip()}\n")
                out_append(f"{ind}</{tag}>\n")
                pos = gt_idx + 1
            elif tag not in void_tags:
                stack.append(tag)
        else:
            if tag in ("html", "body") or tag in drop_tags:
                continue
            if unwrap_stack and unwrap_stack[-1][1] == len(stack):
                unwrap_stack.pop()
                continue
            if tag in void_tags or not stack or stack[-1] != tag:
                return None
            stack.pop()
            d = len(stack)
            ind = indents[d] if d < n_ind else " " * d
            out_append(f"{ind}</{tag}>\n")

    if stack or unwrap_stack:
        return None
    return "".join(out)


def flatten_dom_to_str(
    dom_snapshot,
    extra_properties: dict = None,
    with_visible: bool = False,
    with_clickable: bool = False,
    with_center_coords: bool = False,
    with_bounding_box_coords: bool = False,
    with_som: bool = False,
    filter_visible_only: bool = False,
    filter_with_bid_only: bool = False,
    filter_som_only: bool = False,
    coord_decimals: int = 0,
    hide_bid_if_invisible: int = False,
    hide_all_bids: bool = False,
) -> str:
    """Formats a DOM snapshot into a string text"""

    def to_string(idx):
        if idx == -1:
            return None
        else:
            return dom_snapshot["strings"][idx]

    need_extra_props = (
        with_visible
        or with_clickable
        or with_center_coords
        or with_bounding_box_coords
        or with_som
        or filter_visible_only
        or filter_with_bid_only
        or filter_som_only
    )

    if extra_properties is None and need_extra_props:
        raise ValueError("extra_properties argument required")

    subdoc_depths: dict[int, int] = {}

    def parse_document(document_idx, _depth: int = 0, _is_subdoc: bool = False) -> str:
        # adapted from [natbot](https://github.com/nat/natbot)
        if _is_subdoc and _depth == 0:
            _depth = subdoc_depths.get(document_idx, 0) + 1

        strings = dom_snapshot["strings"]
        doc_nodes = dom_snapshot["documents"][document_idx]["nodes"]
        cdi_index = doc_nodes["contentDocumentIndex"]["index"]
        if cdi_index:
            cdi_value = doc_nodes["contentDocumentIndex"]["value"]
            iframe_doc_map = dict(zip(cdi_index, cdi_value))
            # Pre-compute each iframe node's depth so sub-document formatting matches BS4 indentation
            parent_idx_arr = doc_nodes["parentIndex"]
            for iframe_node_idx, child_doc_idx in iframe_doc_map.items():
                d_iframe = 0
                cur = iframe_node_idx
                while cur != -1:
                    cur = parent_idx_arr[cur]
                    if cur != -1:
                        d_iframe += 1
                subdoc_depths[child_doc_idx] = _depth + d_iframe
        else:
            iframe_doc_map = None

        nodes = doc_nodes
        node_types = nodes["nodeType"]
        node_names = nodes["nodeName"]
        node_values = nodes["nodeValue"]
        node_attrs_list = nodes["attributes"]
        node_children = defaultdict(list)

        for node_idx, parent_idx in enumerate(nodes["parentIndex"]):
            if parent_idx != -1:
                node_children[parent_idx].append(node_idx)

        void_tags = _HTML_VOID_TAGS
        preserve_ws = _HTML_PRESERVE_WS_TAGS
        raw_tags = _HTML_RAW_TEXT_TAGS
        head_only = _HTML_HEAD_ONLY_TAGS
        p_closing = _HTML_P_CLOSING_TAGS
        special_types = _HTML_SPECIAL_NODE_TYPES
        indents = _SPACE_INDENTS
        n_ind = len(indents)
        escape = html_lib.escape
        coord_fmt = (
            f".{coord_decimals}f" if (with_center_coords or with_bounding_box_coords) else ""
        )
        fallback_state = [False]
        open_tag_stack: list[str] = []
        escaped_val_cache: dict[int, str] = {}
        escaped_text_cache: dict[int, str] = {}
        raw_mode = [False]

        def dfs_raw_fb(node_idx: int, parent_node_skipped: bool) -> str:
            node_type = node_types[node_idx]
            html_before = ""
            html_after = ""
            skip_node = False
            if node_type == 3 or node_type == 4:
                nv_idx = node_values[node_idx]
                if not parent_node_skipped and nv_idx != -1:
                    html_before += escape(strings[nv_idx], quote=False)
            elif node_type in special_types:
                skip_node = True
            else:
                assert node_type == 1
                tag_name = strings[node_names[node_idx]].lower().strip()
                attributes_fb = []
                bid = None
                node_attr_idxs = node_attrs_list[node_idx]
                if node_attr_idxs:
                    for i in range(0, len(node_attr_idxs), 2):
                        an_idx = node_attr_idxs[i]
                        av_idx = node_attr_idxs[i + 1]
                        attr_name = None if an_idx == -1 else strings[an_idx]
                        attr_value = None if av_idx == -1 else strings[av_idx]
                        if attr_name == BID_ATTR:
                            bid = attr_value
                        elif attr_name in (VIS_ATTR, SOM_ATTR):
                            pass
                        else:
                            if attr_value is None:
                                attributes_fb.append(f"{attr_name}")
                            else:
                                attributes_fb.append(f'{attr_name}="{escape(attr_value)}"')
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
                attributes_fb = extra_attributes_to_print + attributes_fb
                if not (
                    hide_all_bids
                    or bid is None
                    or (
                        hide_bid_if_invisible
                        and extra_properties.get(bid, {}).get("visibility", 0) < 0.5
                    )
                ):
                    attributes_fb.insert(0, f'bid="{bid}"')
                if not skip_node:
                    html_before += f"<{tag_name}" + " ".join([""] + attributes_fb) + ">"
                    html_after += f"</{tag_name}>"

            html = html_before
            if node_idx in nodes["contentDocumentIndex"]["index"]:
                sub_document_idx = nodes["contentDocumentIndex"]["value"][
                    nodes["contentDocumentIndex"]["index"].index(node_idx)
                ]
                html += parse_document(document_idx=sub_document_idx)
            for child_idx in node_children[node_idx]:
                html += dfs_raw_fb(node_idx=child_idx, parent_node_skipped=skip_node)
            html += html_after
            return html

        def dfs(node_idx: int, parent_node_skipped: bool, depth: int = 0) -> str:
            if raw_mode[0] or fallback_state[0]:
                return dfs_raw_fb(node_idx, parent_node_skipped)

            node_type = node_types[node_idx]
            html_before = ""
            html_after = ""
            skip_node = False
            tag_name = ""
            suppress_wrapper = False
            pushed_tag = False
            indent = indents[depth] if depth < n_ind else " " * depth

            # text nodes: print text content only if parent was not skipped
            # (escaped, so that text which looks like markup is not parsed as markup)
            if node_type == 3 or node_type == 4:  # "#text" or "#cdata-section"
                if not parent_node_skipped:
                    nv_idx = node_values[node_idx]
                    if nv_idx != -1:
                        esc = escaped_text_cache.get(nv_idx)
                        if esc is None:
                            s = strings[nv_idx].lstrip()
                            esc = escape(s.rstrip(), quote=False) if s else ""
                            escaped_text_cache[nv_idx] = esc
                        if esc:
                            html_before = f"{indent}{esc}\n"

            # processing instructions, comments, documents, doctypes, document fragments: don't print
            elif node_type in special_types:
                skip_node = True

            # now we should have an element node
            else:
                assert node_type == 1
                nn_idx = node_names[node_idx]
                tag_name = "" if nn_idx == -1 else strings[nn_idx].lower().strip()

                if open_tag_stack:
                    top = open_tag_stack[-1]
                    if (
                        (top == "p" and tag_name in p_closing)
                        or (top == "body" and len(open_tag_stack) >= 2 and tag_name in head_only)
                        or (tag_name in ("head", "body") and top != "html")
                        or (tag_name in preserve_ws and node_children[node_idx])
                        or (tag_name in raw_tags)
                    ):
                        fallback_state[0] = True
                        return dfs_raw_fb(node_idx, parent_node_skipped)
                elif tag_name != "html":
                    fallback_state[0] = True
                    return dfs_raw_fb(node_idx, parent_node_skipped)

                if _is_subdoc:
                    stk_len = len(open_tag_stack)
                    if (stk_len == 0 and tag_name == "html") or (
                        stk_len == 1 and (tag_name == "head" or tag_name == "body")
                    ):
                        suppress_wrapper = True

                attributes = []
                bid = None

                # parse node attributes
                node_attr_idxs = node_attrs_list[node_idx]
                if node_attr_idxs:
                    for i in range(0, len(node_attr_idxs), 2):
                        an_idx = node_attr_idxs[i]
                        av_idx = node_attr_idxs[i + 1]
                        attr_name = None if an_idx == -1 else strings[an_idx]
                        if attr_name == BID_ATTR:
                            bid = None if av_idx == -1 else strings[av_idx]
                        elif attr_name in (VIS_ATTR, SOM_ATTR):
                            pass
                        else:
                            if av_idx == -1:
                                attributes.append((attr_name, None))
                            else:
                                esc = escaped_val_cache.get(av_idx)
                                if esc is None:
                                    esc = escape(strings[av_idx])
                                    escaped_val_cache[av_idx] = esc
                                attributes.append((attr_name, esc))

                if need_extra_props or bid is not None:
                    if bid is None:
                        if filter_with_bid_only or filter_som_only:
                            skip_node = True
                    elif (
                        need_extra_props
                        and extra_properties is not None
                        and bid in extra_properties
                    ):
                        ep = extra_properties[bid]
                        node_vis = ep["visibility"]
                        node_bbox = ep["bbox"]
                        node_is_clickable = ep["clickable"]
                        node_in_som = ep["set_of_marks"]
                        node_is_visible = node_vis >= 0.5
                        if filter_visible_only and not node_is_visible:
                            skip_node = True
                        if filter_som_only and not node_in_som:
                            skip_node = True
                        if (
                            (with_som and node_in_som)
                            or (with_visible and node_is_visible)
                            or (with_clickable and node_is_clickable)
                            or (with_center_coords and node_bbox is not None)
                            or (with_bounding_box_coords and node_bbox is not None)
                        ):
                            extra_attrs = []
                            if with_bounding_box_coords and node_bbox is not None:
                                x, y, width, height = node_bbox
                                extra_attrs.append(
                                    (
                                        "box",
                                        f"({x:{coord_fmt}},{y:{coord_fmt}},{x + width:{coord_fmt}},{y + height:{coord_fmt}})",
                                    )
                                )
                            if with_center_coords and node_bbox is not None:
                                x, y, width, height = node_bbox
                                extra_attrs.append(
                                    (
                                        "center",
                                        f"({x + width / 2:{coord_fmt}},{y + height / 2:{coord_fmt}})",
                                    )
                                )
                            if with_clickable and node_is_clickable:
                                extra_attrs.append(("clickable", None))
                            if with_visible and node_is_visible:
                                extra_attrs.append(("visible", None))
                            if with_som and node_in_som:
                                extra_attrs.append(("som", None))
                            if extra_attrs:
                                extra_attrs.extend(attributes)
                                attributes = extra_attrs

                # insert bid as first attribute
                if not (
                    hide_all_bids
                    or bid is None
                    or (
                        hide_bid_if_invisible
                        and extra_properties.get(bid, {}).get("visibility", 0) < 0.5
                    )
                ):
                    attributes.insert(0, f'bid="{bid}"')

                if not skip_node and not suppress_wrapper:
                    if attributes:
                        bid_prefix_str = attributes[0] if isinstance(attributes[0], str) else None
                        attr_pairs = attributes[1:] if bid_prefix_str is not None else attributes
                        if len(attr_pairs) > 1:
                            attr_pairs.sort()
                        parts = [indent, "<", tag_name]
                        if bid_prefix_str is not None:
                            inserted = False
                            for k, v in attr_pairs:
                                if not inserted and k > BID_ATTR:
                                    parts.append(" ")
                                    parts.append(bid_prefix_str)
                                    inserted = True
                                if v is None:
                                    parts.append(f' {k}=""')
                                else:
                                    parts.append(f' {k}="{v}"')
                            if not inserted:
                                parts.append(" ")
                                parts.append(bid_prefix_str)
                        else:
                            for k, v in attr_pairs:
                                if v is None:
                                    parts.append(f' {k}=""')
                                else:
                                    parts.append(f' {k}="{v}"')
                    else:
                        parts = [indent, "<", tag_name]

                    if tag_name in void_tags:
                        parts.append("/>\n")
                        html_before = "".join(parts)
                    elif tag_name in preserve_ws:
                        parts.append(">")
                        html_before = "".join(parts)
                        html_after = f"</{tag_name}>\n"
                    else:
                        parts.append(">\n")
                        html_before = "".join(parts)
                        html_after = f"{indent}</{tag_name}>\n"

                    if tag_name not in void_tags:
                        open_tag_stack.append(tag_name)
                        pushed_tag = True

            html = ""
            html += html_before

            # recursively print iframe nodes if any
            if node_idx in nodes["contentDocumentIndex"]["index"]:
                sub_document_idx = nodes["contentDocumentIndex"]["value"][
                    nodes["contentDocumentIndex"]["index"].index(node_idx)
                ]
                html += parse_document(document_idx=sub_document_idx)

            # recursively print children nodes if any
            if tag_name in preserve_ws:
                child_depth = depth
            elif node_type != 1 or suppress_wrapper or skip_node:
                child_depth = depth
            else:
                child_depth = depth + 1
            for child_idx in node_children[node_idx]:
                html += dfs(
                    node_idx=child_idx,
                    parent_node_skipped=skip_node or suppress_wrapper,
                    depth=child_depth,
                )

            if pushed_tag:
                open_tag_stack.pop()

            html += html_after

            return html

        html = dfs(node_idx=0, parent_node_skipped=False, depth=_depth)

        if fallback_state[0]:
            dfs_raw = dfs_raw_fb(node_idx=0, parent_node_skipped=False)
            soup = BeautifulSoup(dfs_raw, "lxml")
            html = soup.prettify()
        elif html and not html.endswith("\n"):
            html += "\n"

        return html

    html = parse_document(document_idx=0, _depth=0, _is_subdoc=False)

    return html


def _get_coord_str(coord, decimals):
    if isinstance(coord, str):
        coord = list(map(float, ast.literal_eval(coord)))

    coord_format = f".{decimals}f"
    coord_str = ",".join([f"{c:{coord_format}}" for c in coord])
    return f"({coord_str})"


def _process_bid(
    bid,
    extra_properties: dict = None,
    with_visible: bool = False,
    with_clickable: bool = False,
    with_center_coords: bool = False,
    with_bounding_box_coords: bool = False,
    with_som: bool = False,
    filter_visible_only: bool = False,
    filter_with_bid_only: bool = False,
    filter_som_only: bool = False,
    coord_decimals: int = 0,
):
    """
    Process extra attributes and attribute-based filters, for the element with the given bid.

    Returns:
        A flag indicating if the element should be skipped or not (due to filters).
        Attributes to be printed, as a list of "x=y" strings.
    """

    if extra_properties is None:
        if any(
            (
                with_visible,
                with_clickable,
                with_center_coords,
                with_bounding_box_coords,
                with_som,
                filter_visible_only,
                filter_with_bid_only,
                filter_som_only,
            )
        ):
            raise ValueError("extra_properties argument required")
        else:
            extra_properties = {}

    skip_element = False
    attributes_to_print = []

    if bid is None:
        # skip nodes without a bid (if requested)
        if filter_with_bid_only:
            skip_element = True
        if filter_som_only:
            skip_element = True
        if filter_visible_only:
            # element without bid have no visibility mark, they could be visible or non-visible
            # TODO we consider them as visible. Is this what we want? Now that duplicate bids are handled, should we mark all non-html elements?
            pass  # keep elements without visible property
            # skip_element = True  # filter elements without visible property

    # parse extra browsergym properties, if node has a bid
    else:
        if bid in extra_properties:
            node_vis = extra_properties[bid]["visibility"]
            node_bbox = extra_properties[bid]["bbox"]
            node_is_clickable = extra_properties[bid]["clickable"]
            node_in_som = extra_properties[bid]["set_of_marks"]
            node_is_visible = node_vis >= 0.5
            # skip non-visible nodes (if requested)
            if filter_visible_only and not node_is_visible:
                skip_element = True
            if filter_som_only and not node_in_som:
                skip_element = True
            # print extra attributes if requested (with new names)
            if with_som and node_in_som:
                attributes_to_print.insert(0, f"som")
            if with_visible and node_is_visible:
                attributes_to_print.insert(0, f"visible")
            if with_clickable and node_is_clickable:
                attributes_to_print.insert(0, f"clickable")
            if with_center_coords and node_bbox is not None:
                x, y, width, height = node_bbox
                center = (x + width / 2, y + height / 2)
                attributes_to_print.insert(0, f'center="{_get_coord_str(center, coord_decimals)}"')
            if with_bounding_box_coords and node_bbox is not None:
                x, y, width, height = node_bbox
                box = (x, y, x + width, y + height)
                attributes_to_print.insert(0, f'box="{_get_coord_str(box, coord_decimals)}"')

    return skip_element, attributes_to_print


def flatten_axtree_to_str(
    AX_tree,
    extra_properties: dict = None,
    with_visible: bool = False,
    with_clickable: bool = False,
    with_center_coords: bool = False,
    with_bounding_box_coords: bool = False,
    with_som: bool = False,
    skip_generic: bool = True,
    filter_visible_only: bool = False,
    filter_with_bid_only: bool = False,
    filter_som_only: bool = False,
    coord_decimals: int = 0,
    ignored_roles=IGNORED_AXTREE_ROLES,
    ignored_properties=IGNORED_AXTREE_PROPERTIES,
    remove_redundant_static_text: bool = True,
    hide_bid_if_invisible: bool = False,
    hide_all_children: bool = False,
    hide_all_bids: bool = False,
) -> str:
    """Formats the accessibility tree into a string text"""
    node_id_to_idx = {}
    for idx, node in enumerate(AX_tree["nodes"]):
        node_id_to_idx[node["nodeId"]] = idx
    nodes = AX_tree["nodes"]

    ignored_roles_set = (
        ignored_roles if isinstance(ignored_roles, (set, frozenset)) else frozenset(ignored_roles)
    )
    ignored_props_set = (
        ignored_properties
        if isinstance(ignored_properties, (set, frozenset))
        else frozenset(ignored_properties)
    )
    need_extra_props = (
        with_visible
        or with_clickable
        or with_center_coords
        or with_bounding_box_coords
        or with_som
        or filter_visible_only
        or filter_with_bid_only
        or filter_som_only
    )
    if extra_properties is None and need_extra_props:
        raise ValueError("extra_properties argument required")
    coord_fmt = f".{coord_decimals}f" if (with_center_coords or with_bounding_box_coords) else ""
    has_bid_vis_filter = need_extra_props
    indents = _TAB_INDENTS
    n_ind = len(indents)
    bool_props = _BOOL_AXTREE_PROPS
    out: list[str] = []
    out_append = out.append

    def dfs(node_idx: int, depth: int, parent_node_filtered: bool, parent_node_name: str) -> None:
        node = nodes[node_idx]
        indent = indents[depth] if depth < n_ind else "\t" * depth
        skip_node = False  # node will not be printed, with no effect on children nodes
        filter_node = False  # node will not be printed, possibly along with its children nodes
        node_role = node["role"]["value"]
        node_name = ""
        node_value = None
        bid = None
        attributes = None

        if node_role in ignored_roles_set or "name" not in node:
            skip_node = True
        else:
            node_name = node["name"]["value"]
            if "value" in node:
                val_field = node["value"]
                if "value" in val_field:
                    node_value = val_field["value"]

            # extract bid
            bid = node["browsergym_id"] if "browsergym_id" in node else None

            # extract node attributes
            props = node["properties"] if "properties" in node else None
            if props:
                for prop in props:
                    if "value" not in prop:
                        continue
                    prop_val = prop["value"]
                    if "value" not in prop_val:
                        continue
                    prop_name = prop["name"]
                    if prop_name in ignored_props_set:
                        continue
                    prop_value = prop_val["value"]
                    if attributes is None:
                        attributes = []
                    if prop_name in bool_props:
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
                if bid is None:
                    if filter_with_bid_only or filter_som_only:
                        filter_node = True
                elif (
                    has_bid_vis_filter and extra_properties is not None and bid in extra_properties
                ):
                    ep = extra_properties[bid]
                    node_vis = ep["visibility"]
                    node_bbox = ep["bbox"]
                    node_is_clickable = ep["clickable"]
                    node_in_som = ep["set_of_marks"]
                    node_is_visible = node_vis >= 0.5
                    if filter_visible_only and not node_is_visible:
                        filter_node = True
                    if filter_som_only and not node_in_som:
                        filter_node = True
                    if (
                        (with_som and node_in_som)
                        or (with_visible and node_is_visible)
                        or (with_clickable and node_is_clickable)
                        or (with_center_coords and node_bbox is not None)
                        or (with_bounding_box_coords and node_bbox is not None)
                    ):
                        extra_attrs = []
                        if with_bounding_box_coords and node_bbox is not None:
                            x, y, width, height = node_bbox
                            extra_attrs.append(
                                f'box="({x:{coord_fmt}},{y:{coord_fmt}},{x + width:{coord_fmt}},{y + height:{coord_fmt}})"'
                            )
                        if with_center_coords and node_bbox is not None:
                            x, y, width, height = node_bbox
                            extra_attrs.append(
                                f'center="({x + width / 2:{coord_fmt}},{y + height / 2:{coord_fmt}})"'
                            )
                        if with_clickable and node_is_clickable:
                            extra_attrs.append("clickable")
                        if with_visible and node_is_visible:
                            extra_attrs.append("visible")
                        if with_som and node_in_som:
                            extra_attrs.append("som")
                        if attributes is not None:
                            extra_attrs.extend(attributes)
                        attributes = extra_attrs

                # if either is True, skip the node
                skip_node = skip_node or filter_node

            # actually print the node string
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
                    node_str += f" value={repr(node_value)}"

                if attributes:
                    node_str += ", " + ", ".join(attributes)

                out_append(f"{indent}{node_str}")

        child_depth = depth if skip_node else (depth + 1)
        for child_node_id in node["childIds"]:
            child_idx = node_id_to_idx.get(child_node_id)
            if child_idx is None or child_idx == node_idx:
                continue
            # mark this to save some tokens
            dfs(
                child_idx,
                child_depth,
                parent_node_filtered=filter_node,
                parent_node_name=node_name,
            )

    dfs(0, 0, False, "")
    return "\n".join(out)


def overlay_som(
    screenshot: np.typing.ArrayLike,
    extra_properties: dict,
    fontsize: int = 12,
    linewidth: int = 2,
    tag_margin: int = 2,
):
    img = PIL.Image.fromarray(screenshot).copy()  # make a copy
    img = img.convert(mode="RGBA")
    draw = PIL.ImageDraw.Draw(img)

    font = PIL.ImageFont.load_default(size=fontsize)

    # Adapted from https://stackoverflow.com/questions/51908563/dotted-or-dashed-line-with-python-pillow/58885306#58885306
    def linedashed(
        draw: PIL.ImageDraw.Draw, x0, y0, x1, y1, fill, width, dash_length=4, nodash_length=8
    ):
        line_dx = x1 - x0  # delta x (can be negative)
        line_dy = y1 - y0  # delta y (can be negative)
        line_length = math.hypot(line_dx, line_dy)  # line length (positive)
        if line_length == 0:
            return  # Avoid division by zero in case the line length is 0
        pixel_dx = line_dx / line_length  # x add for 1px line length
        pixel_dy = line_dy / line_length  # y add for 1px line length
        dash_start = 0
        while dash_start < line_length:
            dash_end = dash_start + dash_length
            if dash_end > line_length:
                dash_end = line_length
            draw.line(
                (
                    round(x0 + pixel_dx * dash_start),
                    round(y0 + pixel_dy * dash_start),
                    round(x0 + pixel_dx * dash_end),
                    round(y0 + pixel_dy * dash_end),
                ),
                fill=fill,
                width=width,
            )
            dash_start += dash_length + nodash_length

    for bid, properties in extra_properties.items():
        if properties["set_of_marks"] and properties["bbox"]:
            x, y, width, height = properties["bbox"]
            x0, y0 = x, y
            x1, y1 = x + width, y + height

            # skip small boxes
            area = (x1 - x0) * (y1 - y0)
            if area < 20:
                logger.warning(
                    f'som overlay: skipping bid "{bid}" due to bbox too small (area={area})'
                )
                continue

            # draw bounding box with dashed lines
            linedashed(draw, x0, y0, x1, y0, fill=(0, 0, 0, 255), width=linewidth)
            linedashed(draw, x1, y0, x1, y1, fill=(0, 0, 0, 255), width=linewidth)
            linedashed(draw, x1, y1, x0, y1, fill=(0, 0, 0, 255), width=linewidth)
            linedashed(draw, x0, y1, x0, y0, fill=(0, 0, 0, 255), width=linewidth)

            # get text box size (left, top, right, bottom)
            tag_box = font.getbbox(
                bid,
            )

            # set tag size, including margins
            tag_size = (
                (tag_box[2] - tag_box[0] + 2 * (tag_margin + 1)),
                (tag_box[3] - tag_box[1] + 2 * (tag_margin + 1)),
            )

            # create tag image with correct size and black background
            tag_img = PIL.Image.new("RGBA", tag_size, "black")
            tag_draw = PIL.ImageDraw.Draw(tag_img)
            # write text with 1px horizontal margin
            tag_draw.text(
                (-tag_box[0] + tag_margin + 1, -tag_box[1] + tag_margin + 1),
                bid,
                font=font,
                fill=(255, 255, 255, 255),
                spacing=0,
            )
            tag_draw.rectangle(
                (0, 0, tag_size[0] - 1, tag_size[1] - 1),
                fill=None,
                outline=(255, 255, 255, 255),
                width=1,
            )

            # draw tag in the source image, upper left of the bounding box
            tag_pos = (x + 0, y - tag_size[1] / 2 + 4)
            tag_pos = list(map(round, tag_pos))
            img.paste(tag_img, tag_pos)

    # convert to RGB (3 channels)
    img = img.convert(mode="RGB")
    # convert to a numpy array
    img = np.array(img)

    return img


def prune_html(html):
    html = html.replace("\n", " ")
    # remove html comments
    if "<!--" in html:
        html = _HTML_COMMENT_RE.sub("", html)

    pruned = _fast_prune_html(html)
    if pruned is not None:
        return pruned

    soup = BeautifulSoup(html, "lxml")
    for tag in reversed(soup.find_all()):
        # remove body and html tags (not their content)
        if tag.name in ("html", "body"):
            tag.unwrap()
        # remove useless tags
        elif tag.name in ("style", "link", "script", "br"):
            tag.decompose()
        # remove / unwrap structural tags
        elif tag.name in ("div", "span", "i", "p") and len(tag.attrs) == 1 and tag.has_attr("bid"):
            if not tag.contents:
                tag.decompose()
            else:
                tag.unwrap()

    html = soup.prettify()

    return html
