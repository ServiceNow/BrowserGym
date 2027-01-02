import base64
import gc
import io
import logging
import pkgutil
import re
from typing import Literal

import numpy as np
import PIL.Image
import playwright.sync_api

from .constants import BROWSERGYM_ID_ATTRIBUTE as BID_ATTR
from .constants import BROWSERGYM_SETOFMARKS_ATTRIBUTE as SOM_ATTR
from .constants import BROWSERGYM_VISIBILITY_ATTRIBUTE as VIS_ATTR

MARK_FRAMES_MAX_TRIES = 3


logger = logging.getLogger(__name__)

_FRAME_BID_REGEXP = re.compile(r"^[a-z][a-zA-Z]*$")
_JS_RESOURCE_CACHE: dict[str, str] = {}


def _get_js_resource(filename: str) -> str:
    js = _JS_RESOURCE_CACHE.get(filename)
    if js is None:
        js = pkgutil.get_data(__name__, f"javascript/{filename}").decode("utf-8")
        _JS_RESOURCE_CACHE[filename] = js
    return js


class MarkingError(Exception):
    pass


def _pre_extract(
    page: playwright.sync_api.Page,
    tags_to_mark: Literal["all", "standard_html"] = "standard_html",
    lenient: bool = False,
):
    """
    pre-extraction routine, marks dom elements (set bid and dynamic attributes like value and checked)
    """
    js_frame_mark_elements = _get_js_resource("frame_mark_elements.js")

    # we can't run this loop in JS due to Same-Origin Policy
    # (can't access the content of an iframe from a another one)
    def mark_frames_recursive(frame, frame_bid: str):
        assert frame_bid == "" or _FRAME_BID_REGEXP.match(frame_bid)
        logger.debug(f"Marking frame {repr(frame_bid)}")

        # mark all DOM elements in the frame (it will use the parent frame element's bid as a prefix)
        warning_msgs = frame.evaluate(
            js_frame_mark_elements,
            [frame_bid, BID_ATTR, tags_to_mark],
        )
        # print warning messages if any
        for msg in warning_msgs:
            logger.warning(msg)

        # recursively mark all descendant frames
        for child_frame in frame.child_frames:
            # deal with detached frames
            if child_frame.is_detached():
                continue
            # deal with weird frames (pdf viewer in <embed>)
            child_frame_elem = child_frame.frame_element()
            if not child_frame_elem.content_frame() == child_frame:
                logger.warning(
                    f"Skipping frame '{child_frame.name}' for marking, seems problematic."
                )
                continue
            # deal with sandboxed frames with blocked script execution
            sandbox_attr = child_frame_elem.get_attribute("sandbox")
            if sandbox_attr is not None and "allow-scripts" not in sandbox_attr.split():
                continue
            child_frame_bid = child_frame_elem.get_attribute(BID_ATTR)
            if child_frame_bid is None:
                if lenient:
                    logger.warning("Cannot mark a child frame without a bid. Skipping frame.")
                    continue
                else:
                    raise MarkingError("Cannot mark a child frame without a bid.")
            mark_frames_recursive(child_frame, frame_bid=child_frame_bid)

    # mark all frames recursively
    mark_frames_recursive(page.main_frame, frame_bid="")


def _post_extract(page: playwright.sync_api.Page):
    js_frame_unmark_elements = _get_js_resource("frame_unmark_elements.js")

    # we can't run this loop in JS due to Same-Origin Policy
    # (can't access the content of an iframe from a another one)
    for frame in page.frames:
        try:
            if frame != page.main_frame:
                # deal with weird frames (pdf viewer in <embed>)
                frame_elem = frame.frame_element()
                if frame_elem.content_frame() != frame:
                    logger.warning(
                        f"Skipping frame '{frame.name}' for unmarking, seems problematic."
                    )
                    continue
                # deal with sandboxed frames with blocked script execution
                sandbox_attr = frame_elem.get_attribute("sandbox")
                if sandbox_attr is not None and "allow-scripts" not in sandbox_attr.split():
                    continue
                # deal with frames without a BID
                bid = frame_elem.get_attribute(BID_ATTR)
                if bid is None:
                    continue

            frame.evaluate(js_frame_unmark_elements)
        except playwright.sync_api.Error as e:
            if any(msg in str(e) for msg in ("Frame was detached", "Frame has been detached")):
                pass
            else:
                raise e


def extract_screenshot(page: playwright.sync_api.Page):
    """
    Extracts the screenshot image of a Playwright page using Chrome DevTools Protocol.
    Uses the bgym_scale_factor to capture higher resolution screenshots for better VLM understanding.

    Args:
        page: the playwright page of which to extract the screenshot.

    Returns:
        A screenshot of the page, in the form of a 3D array (height, width, rgb).

    """

    scale_factor = getattr(page, "_bgym_scale_factor", 1.0)
    cdp = page.context.new_cdp_session(page)
    viewport = page.viewport_size

    if viewport is None:
        dimensions = page.evaluate("""() => ({
            width: window.innerWidth,
            height: window.innerHeight,
            devicePixelRatio: window.devicePixelRatio
        })""")
    else:
        dimensions = {
            "width": viewport["width"],
            "height": viewport["height"],
            "devicePixelRatio": 1.0,  # Override system DPR
        }

    # CAPTURE ORIGINAL METRICS BEFORE CHANGING
    original_metrics = {
        "width": dimensions["width"],
        "height": dimensions["height"],
        "deviceScaleFactor": 1.0,  # The original scale factor
        "mobile": False,
    }

    # Apply scale factor to device metrics for higher resolution capture
    cdp.send(
        "Emulation.setDeviceMetricsOverride",
        {
            "width": dimensions["width"],
            "height": dimensions["height"],
            "deviceScaleFactor": scale_factor,  # Use bgym_scale_factor here
            "mobile": False,
        },
    )

    cdp_answer = cdp.send(
        "Page.captureScreenshot",
        {
            "format": "png",
        },
    )

    # RESTORE ORIGINAL METRICS (don't just clear)
    cdp.send("Emulation.setDeviceMetricsOverride", original_metrics)

    cdp.detach()

    # bytes of a png file
    png_base64 = cdp_answer["data"]
    png_bytes = base64.b64decode(png_base64)
    with io.BytesIO(png_bytes) as f:
        # load png as a PIL image
        img = PIL.Image.open(f)
        # convert to RGB (3 channels)
        img = img.convert(mode="RGB")
        # convert to a numpy array
        img = np.array(img)

    return img


# we could handle more data items here if needed
__BID_EXPR = r"([a-zA-Z0-9]+)"
__DATA_REGEXP = re.compile(r"^browsergym_id_" + __BID_EXPR + r"\s?" + r"(.*)")


_DATA_PREFIX = "browsergym_id_"


def extract_data_items_from_aria(string: str, log_level: int = logging.NOTSET):
    """
    Utility function to extract temporary data stored in the ARIA attributes of a node
    """
    match = __DATA_REGEXP.fullmatch(string)
    if not match:
        if logger.isEnabledFor(log_level):
            logger.log(
                level=log_level,
                msg=f"Failed to extract BrowserGym data from ARIA string: {repr(string)}",
            )
        return [], string

    groups = match.groups()
    return groups[:-1], groups[-1]


def extract_dom_snapshot(
    page: playwright.sync_api.Page,
    computed_styles=[],
    include_dom_rects: bool = True,
    include_paint_order: bool = True,
    temp_data_cleanup: bool = True,
):
    """
    Extracts the DOM snapshot of a Playwright page using Chrome DevTools Protocol.

    Args:
        page: the playwright page of which to extract the screenshot.
        computed_styles: whitelist of computed styles to return.
        include_dom_rects: whether to include DOM rectangles (offsetRects, clientRects, scrollRects) in the snapshot.
        include_paint_order: whether to include paint orders in the snapshot.
        temp_data_cleanup: whether to clean up the temporary data stored in the ARIA attributes.

    Returns:
        A document snapshot, including the full DOM tree of the root node (including iframes,
        template contents, and imported documents) in a flattened array, as well as layout
        and white-listed computed style information for the nodes. Shadow DOM in the returned
        DOM tree is flattened.

    """
    cdp = page.context.new_cdp_session(page)
    dom_snapshot = cdp.send(
        "DOMSnapshot.captureSnapshot",
        {
            "computedStyles": computed_styles,
            "includeDOMRects": include_dom_rects,
            "includePaintOrder": include_paint_order,
        },
    )
    cdp.detach()

    # if requested, remove temporary data stored in the ARIA attributes of each node
    if temp_data_cleanup:
        pop_bids_from_attribute(dom_snapshot, "aria-roledescription")
        pop_bids_from_attribute(dom_snapshot, "aria-description")

    return dom_snapshot


def pop_bids_from_attribute(dom_snapshot, attr: str):
    strings = dom_snapshot["strings"]
    try:
        target_attr_name_id = strings.index(attr)
    except ValueError:
        return
    # run the cleanup only if the target attribute string is present
    if target_attr_name_id < 0:
        return

    processed_string_ids: set[int] = set()
    empty_string_ids: set[int] = set()
    prefix = _DATA_PREFIX
    regexp_fullmatch = __DATA_REGEXP.fullmatch
    processed_add = processed_string_ids.add
    empty_add = empty_string_ids.add

    for document in dom_snapshot["documents"]:
        for node_attributes in document["nodes"]["attributes"]:
            if not node_attributes:
                continue
            keys = node_attributes[::2]
            if target_attr_name_id not in keys:
                continue
            i = keys.index(target_attr_name_id) << 1
            attr_value_id = node_attributes[i + 1]
            if attr_value_id in empty_string_ids:
                if i + 2 == len(node_attributes):
                    del node_attributes[i:]
                else:
                    del node_attributes[i : i + 2]
            elif attr_value_id not in processed_string_ids:
                attr_value = strings[attr_value_id]
                if attr_value == "":
                    empty_add(attr_value_id)
                    if i + 2 == len(node_attributes):
                        del node_attributes[i:]
                    else:
                        del node_attributes[i : i + 2]
                elif attr_value.startswith(prefix):
                    match = regexp_fullmatch(attr_value)
                    if match:
                        new_attr_value = match.group(2)
                        strings[attr_value_id] = new_attr_value
                        processed_add(attr_value_id)
                        if new_attr_value == "":
                            empty_add(attr_value_id)
                            if i + 2 == len(node_attributes):
                                del node_attributes[i:]
                            else:
                                del node_attributes[i : i + 2]
                    else:
                        processed_add(attr_value_id)
                else:
                    processed_add(attr_value_id)


def extract_dom_extra_properties(dom_snapshot, scale_factor):
    strings = dom_snapshot["strings"]

    # pre-locate important string ids
    try:
        bid_string_id = strings.index(BID_ATTR)
    except ValueError:
        return {}
    if bid_string_id < 0:
        return {}

    try:
        vis_string_id = strings.index(VIS_ATTR)
    except ValueError:
        vis_string_id = -1
    try:
        som_string_id = strings.index(SOM_ATTR)
    except ValueError:
        som_string_id = -1

    documents = dom_snapshot["documents"]

    # build the iframe tree (DFS from the first frame), preserving discovery order
    # doc_info[doc] = (parent_doc, parent_node, abs_x, abs_y)
    doc_info: dict[int, tuple[int | None, int, float, float]] = {0: (None, -1, 0.0, 0.0)}
    parent_layout_maps: dict[int, dict[int, int]] = {}

    docs_to_process = [0]
    while docs_to_process:
        doc = docs_to_process.pop()  # DFS
        document = documents[doc]

        children = document["nodes"]["contentDocumentIndex"]
        for node, child_doc in zip(children["index"], children["value"]):
            doc_info[child_doc] = (doc, node, 0.0, 0.0)
            docs_to_process.append(child_doc)

        parent_doc, parent_node, _, _ = doc_info[doc]
        if parent_doc is not None:
            parent_layout = documents[parent_doc]["layout"]
            layout_map = parent_layout_maps.get(parent_doc)
            if layout_map is None:
                layout_map = dict(
                    zip(parent_layout["nodeIndex"], range(len(parent_layout["nodeIndex"])))
                )
                parent_layout_maps[parent_doc] = layout_map
            node_layout_idx = layout_map.get(parent_node, -1)
            if node_layout_idx >= 0:
                node_bounds = parent_layout["bounds"][node_layout_idx]
                p_abs_x = doc_info[parent_doc][2]
                p_abs_y = doc_info[parent_doc][3]
                parent_node_abs_x = p_abs_x + node_bounds[0]
                parent_node_abs_y = p_abs_y + node_bounds[1]
            else:
                parent_node_abs_x = 0
                parent_node_abs_y = 0
        else:
            parent_node_abs_x = 0
            parent_node_abs_y = 0

        abs_x = parent_node_abs_x - document["scrollOffsetX"]
        abs_y = parent_node_abs_y - document["scrollOffsetY"]
        doc_info[doc] = (parent_doc, parent_node, abs_x, abs_y)

    extra_properties: dict[str, dict] = {}
    vis_cache: dict[int, float] = {}
    som_cache: dict[int, bool] = {}
    has_vis = vis_string_id >= 0
    has_som = som_string_id >= 0

    # Output dicts and bbox lists are strictly acyclic; deferring cyclic GC avoids
    # repeated full-heap scans over the live DOM snapshot during bulk extraction.
    gc_was_enabled = gc.isenabled()
    if gc_was_enabled:
        gc.disable()
    try:
        for doc in doc_info:
            abs_x = doc_info[doc][2]
            abs_y = doc_info[doc][3]
            document = documents[doc]
            nodes_dict = document["nodes"]
            clickable_indices = nodes_dict["isClickable"]["index"]
            clickable_set = set(clickable_indices) if clickable_indices else None

            layout = document["layout"]
            layout_node_idx = layout["nodeIndex"]
            layout_bounds = layout["bounds"]
            layout_client_rects = layout["clientRects"]
            layout_map = (
                dict(zip(layout_node_idx, range(len(layout_node_idx)))) if layout_node_idx else None
            )

            for node_idx, node_attrs in enumerate(nodes_dict["attributes"]):
                if not node_attrs:
                    continue

                keys = node_attrs[::2]
                try:
                    bid_val_id = node_attrs[(keys.index(bid_string_id) << 1) + 1]
                except ValueError:
                    continue

                if bid_val_id == -1:
                    continue
                bid = strings[bid_val_id]
                if not bid:
                    continue

                vis = None
                if has_vis and vis_string_id in keys:
                    vis_val_id = node_attrs[(keys.index(vis_string_id) << 1) + 1]
                    if vis_val_id == -1:
                        float(None)
                    else:
                        vis = vis_cache.get(vis_val_id)
                        if vis is None:
                            vis = float(strings[vis_val_id])
                            vis_cache[vis_val_id] = vis

                som = None
                if has_som and som_string_id in keys:
                    som_val_id = node_attrs[(keys.index(som_string_id) << 1) + 1]
                    if som_val_id == -1:
                        som = False
                    else:
                        som = som_cache.get(som_val_id)
                        if som is None:
                            som = strings[som_val_id] == "1"
                            som_cache[som_val_id] = som

                scaled_bbox = None
                if layout_map is not None:
                    lidx = layout_map.get(node_idx)
                    if lidx is not None and layout_client_rects[lidx]:
                        b = layout_bounds[lidx]
                        try:
                            b0, b1, b2, b3 = b
                            scaled_bbox = [
                                (b0 + abs_x) * scale_factor,
                                (b1 + abs_y) * scale_factor,
                                b2 * scale_factor,
                                b3 * scale_factor,
                            ]
                        except ValueError:
                            tmp = b.copy()
                            tmp[0] += abs_x
                            tmp[1] += abs_y
                            scaled_bbox = [coord * scale_factor for coord in tmp]

                if bid in extra_properties:
                    logger.warning(f"duplicate {BID_ATTR}={repr(bid)} attribute detected")

                extra_properties[bid] = {
                    "visibility": vis,
                    "bbox": scaled_bbox,
                    "clickable": clickable_set is not None and node_idx in clickable_set,
                    "set_of_marks": som,
                }
    finally:
        if gc_was_enabled:
            gc.enable()

    return extra_properties


def extract_all_frame_axtrees(page: playwright.sync_api.Page):
    """
    Extracts the AXTree of all frames (main document and iframes) of a Playwright page using Chrome DevTools Protocol.

    Args:
        page: the playwright page of which to extract the frame AXTrees.

    Returns:
        A dictionnary of AXTrees (as returned by Chrome DevTools Protocol) indexed by frame IDs.

    """
    cdp = page.context.new_cdp_session(page)

    # extract the frame tree
    frame_tree = cdp.send(
        "Page.getFrameTree",
        {},
    )

    # extract all frame IDs into a list
    # (breadth-first-search through the frame tree)
    frame_ids = []
    root_frame = frame_tree["frameTree"]
    frames_to_process = [root_frame]
    while frames_to_process:
        frame = frames_to_process.pop()
        frames_to_process.extend(frame.get("childFrames", []))
        # extract the frame ID
        frame_id = frame["frame"]["id"]
        frame_ids.append(frame_id)

    # extract the AXTree of each frame
    frame_axtrees = {
        frame_id: cdp.send(
            "Accessibility.getFullAXTree",
            {"frameId": frame_id},
        )
        for frame_id in frame_ids
    }

    cdp.detach()

    # extract browsergym data from ARIA attributes
    regexp_fullmatch = __DATA_REGEXP.fullmatch
    for ax_tree in frame_axtrees.values():
        for node in ax_tree["nodes"]:
            bid = None
            # look for data in the node's "roledescription" property
            props = node.get("properties")
            if props:
                for i, prop in enumerate(props):
                    if prop["name"] == "roledescription":
                        prop_dict = prop["value"]
                        val = prop_dict["value"]
                        if val == "":
                            del props[i]
                        else:
                            match = regexp_fullmatch(val)
                            if match:
                                bid, new_value = match.group(1, 2)
                                prop_dict["value"] = new_value
                                if new_value == "":
                                    del props[i]
                        break
            # look for data in the node's "description" (fallback plan)
            desc = node.get("description")
            if desc is not None:
                val = desc["value"]
                if val == "":
                    del node["description"]
                else:
                    match = regexp_fullmatch(val)
                    if match:
                        if bid is None:
                            bid = match.group(1)
                        new_value = match.group(2)
                        desc["value"] = new_value
                        if new_value == "":
                            del node["description"]
            # add the extracted "browsergym" data to the AXTree
            if bid is not None:
                node["browsergym_id"] = bid
    return frame_axtrees


def extract_merged_axtree(page: playwright.sync_api.Page):
    """
    Extracts the merged AXTree of a Playwright page (main document and iframes AXTrees merged) using Chrome DevTools Protocol.

    Args:
        page: the playwright page of which to extract the merged AXTree.

    Returns:
        A merged AXTree (same format as those returned by Chrome DevTools Protocol).

    """
    frame_axtrees = extract_all_frame_axtrees(page)

    cdp = page.context.new_cdp_session(page)

    # merge all AXTrees into one
    merged_axtree = {"nodes": []}
    for ax_tree in frame_axtrees.values():
        merged_axtree["nodes"].extend(ax_tree["nodes"])
        # connect each iframe node to the corresponding AXTree root node
        for node in ax_tree["nodes"]:
            if node["role"]["value"] == "Iframe":
                frame_id = (
                    cdp.send("DOM.describeNode", {"backendNodeId": node["backendDOMNodeId"]})
                    .get("node", {})
                    .get("frameId", None)
                )
                if not frame_id:
                    logger.warning(
                        f"AXTree merging: unable to recover frameId of node with backendDOMNodeId {repr(node['backendDOMNodeId'])}, skipping"
                    )
                # it seems Page.getFrameTree() from CDP omits certain Frames (empty frames?)
                # if a frame is not found in the extracted AXTrees, we just ignore it
                elif frame_id in frame_axtrees:
                    # root node should always be the first node in the AXTree
                    frame_root_node = frame_axtrees[frame_id]["nodes"][0]
                    assert frame_root_node["frameId"] == frame_id
                    node["childIds"].append(frame_root_node["nodeId"])
                else:
                    logger.warning(
                        f"AXTree merging: extracted AXTree does not contain frameId '{frame_id}', skipping"
                    )

    cdp.detach()

    return merged_axtree


def extract_focused_element_bid(page: playwright.sync_api.Page):
    # this JS code will dive through ShadowDOMs
    extract_focused_element_with_bid_script = """\
() => {
    // This recursive function traverses shadow DOMs
    function getActiveElement(root) {
        const active_element = root.activeElement;

        if (!active_element) {
            return null;
        }

        if (active_element.shadowRoot) {
            return getActiveElement(active_element.shadowRoot);
        } else {
            return active_element;
        }
    }
    return getActiveElement(document);
}"""
    # this playwright code will dive through iFrames
    frame = page
    focused_bid = ""
    try:
        while frame:
            focused_element = frame.evaluate_handle(
                extract_focused_element_with_bid_script, BID_ATTR
            ).as_element()
            if focused_element:
                frame = focused_element.content_frame()
                focused_bid = focused_element.get_attribute(BID_ATTR)
            else:
                frame = None
    except playwright.sync_api.TimeoutError:
        focused_bid = ""

    # convert null / None to empty string
    if not focused_bid:
        focused_bid = ""

    return focused_bid
