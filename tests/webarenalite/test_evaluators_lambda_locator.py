"""Offline unit tests for HTMLContentEvaluator lambda: locator prefix handling."""

import importlib.util
import pathlib
import sys
import types


def _load_evaluators_module():
    eval_path = (
        pathlib.Path(__file__).resolve().parents[2]
        / "browsergym"
        / "webarenalite"
        / "src"
        / "browsergym"
        / "webarenalite"
        / "evaluators.py"
    )
    # Lightweight stubs for optional heavy runtime dependencies not required for unit testing
    stubs = {}
    for mod_name in (
        "beartype",
        "nltk",
        "nltk.tokenize",
        "playwright",
        "playwright.sync_api",
        "webarena",
        "webarena.browser_env",
        "webarena.browser_env.utils",
        "browsergym",
        "browsergym.webarenalite",
        "browsergym.webarenalite.helper_functions",
    ):
        if mod_name not in sys.modules:
            m = types.ModuleType(mod_name)
            stubs[mod_name] = m
            sys.modules[mod_name] = m
    if "beartype" in stubs:
        stubs["beartype"].beartype = lambda fn: fn
    if "nltk.tokenize" in stubs:
        stubs["nltk.tokenize"].word_tokenize = lambda s: s.split()
    if "playwright.sync_api" in stubs:
        stubs["playwright.sync_api"].CDPSession = object
        stubs["playwright.sync_api"].Page = object
        stubs["playwright.sync_api"].TimeoutError = TimeoutError
    if "webarena.browser_env" in stubs:
        stubs["webarena.browser_env"].Action = dict
        stubs["webarena.browser_env"].StateInfo = dict
    if "webarena.browser_env.utils" in stubs:
        stubs["webarena.browser_env.utils"].StateInfo = dict
    if "browsergym.webarenalite.helper_functions" in stubs:
        hf = stubs["browsergym.webarenalite.helper_functions"]
        hf.PseudoPage = object
        for name in (
            "gitlab_get_project_memeber_role",
            "llm_fuzzy_match",
            "llm_ua_match",
            "reddit_get_post_url",
            "shopping_get_latest_order_url",
            "shopping_get_sku_latest_review_author",
            "shopping_get_sku_latest_review_rating",
        ):
            setattr(hf, name, lambda *a, **k: None)

    try:
        spec = importlib.util.spec_from_file_location("browsergym.webarenalite.evaluators", eval_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for mod_name in stubs:
            sys.modules.pop(mod_name, None)


def test_html_content_evaluator_lambda_locator_preserves_leading_chars(tmp_path):
    import json

    mod = _load_evaluators_module()

    recorded_exprs = []

    class _FakePage:
        url = "http://example.com"

        def evaluate(self, expr):
            recorded_exprs.append(expr)
            return "expected_value"

    params = {
        "eval": {
            "program_html": [
                {
                    "url": "last",
                    "locator": "lambda:document.querySelector('#result').textContent",
                    "required_contents": {"exact_match": "expected_value"},
                }
            ]
        }
    }
    cfg_path = tmp_path / "task_config.json"
    cfg_path.write_text(json.dumps(params), encoding="utf-8")

    evaluator = mod.HTMLContentEvaluator(params)
    score = evaluator(trajectory=[], config_file=cfg_path, page=_FakePage(), client=None)

    assert recorded_exprs == ["document.querySelector('#result').textContent"]
    assert score == 1.0
