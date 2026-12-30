import http.server
import importlib.resources
import json
import os
import threading
import types

import pytest

# Set mock WebArena environment variables before importing webarena if not already present
for var in ["REDDIT", "SHOPPING", "SHOPPING_ADMIN", "GITLAB", "WIKIPEDIA", "MAP", "HOMEPAGE"]:
    os.environ.setdefault(var, "http://localhost")

# Skip these tests if browsergym-webarena-verified is not installed
pytest.importorskip("webarena_verified")

from webarena.browser_env.actions import ActionTypes

from browsergym.webarena_verified.evaluators import WebArenaVerifiedEvaluator


class MockSite(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/wishlist/index/add/":
            self.send_response(302)
            self.send_header("Location", "/wishlist/")
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"subscribed": body == "subscribe=1"}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def site_url():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockSite)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


SPACE_POST = "/f/space/69581/the-moon-saturn-and-jupiter-through-my-4-telescope-and"


@pytest.mark.parametrize(
    "task_id, page_path, post_path, form, success",
    [
        # Add Tide PODS [...] to my wish list: checks the form in the request
        (465, "/", "/wishlist/index/add/", "product=71337", True),
        (465, "/", "/wishlist/index/add/", "product=1", False),
        # Subscribe to the "space" forum [...]: checks the JSON in the response
        (595, SPACE_POST, "/f/space/subscribe.json", "subscribe=1", True),
        (595, SPACE_POST, "/f/space/subscribe.json", "subscribe=0", False),
    ],
)
def test_bodies_in_playwright_trace(
    site_url, page, tmp_path, task_id, page_path, post_path, form, success
):
    """The evaluators must see the bodies of what the browser sends and receives."""
    dataset = (
        importlib.resources.files("webarena_verified") / "assets/dataset/webarena-verified.json"
    )
    task = next(t for t in json.loads(dataset.read_text()) if t["task_id"] == task_id)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(task))

    page.context.tracing.start(snapshots=True)  # like WebArenaVerifiedTask.setup
    page.goto(site_url + page_path)
    page.evaluate(
        "([path, form]) => fetch(path, {method: 'POST', body: new URLSearchParams(form)})"
        ".then(response => response.text())",
        [post_path, form],
    )

    sites = ["reddit", "gitlab", "shopping", "shopping_admin", "wikipedia", "map"]
    instance = types.SimpleNamespace(
        urls={site: site_url for site in sites}, home_url=site_url, credentials={}
    )
    answer = {"task_type": "MUTATE", "status": "SUCCESS", "retrieved_data": None}
    trajectory = [{}, {"action_type": ActionTypes.STOP, "answer": json.dumps(answer)}]
    score = WebArenaVerifiedEvaluator(instance)(trajectory, str(config_file), page)
    assert (score == 1.0) == success
