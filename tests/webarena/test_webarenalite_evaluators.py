import json
import os
import pathlib
import tempfile
from unittest.mock import MagicMock, patch

import importlib.util
import pytest
import playwright.sync_api

# Set mock WebArena environment variables before importing webarenalite if not already present
for var in ["REDDIT", "SHOPPING", "SHOPPING_ADMIN", "GITLAB", "WIKIPEDIA", "MAP", "HOMEPAGE"]:
    os.environ.setdefault(var, "http://localhost")

# Skip test if webarenalite is not installed or importable in this environment
webarenalite_installed = importlib.util.find_spec("browsergym.webarenalite") is not None
if webarenalite_installed:
    from browsergym.webarenalite.evaluators import evaluator_router


@pytest.fixture
def mock_page():
    # Use spec=playwright.sync_api.Page to satisfy @beartype validation on EvaluatorComb.__call__
    page = MagicMock(spec=playwright.sync_api.Page)
    page.url = "http://example.com"
    return page


@pytest.mark.skipif(not webarenalite_installed, reason="browsergym.webarenalite not installed")
class TestWebArenaLiteEvaluators:
    def _create_evaluator(self, config_dict, tmp_path):
        config_file = tmp_path / "eval_config.json"
        config_file.write_text(json.dumps(config_dict))
        return evaluator_router(str(config_file)), str(config_file)

    @pytest.mark.parametrize(
        "url, expected",
        [
            ("https://git.example/issues/8", 1.0),
            ("https://git.example/issues/8/?view=full", 1.0),
            ("https://git.example/issues/8/notes", 1.0),
            ("https://git.example/issues/80", 0.0),
            ("https://other.example/git.example/issues/8", 0.0),
        ],
    )
    def test_url_match_path_boundaries(self, mock_page, tmp_path, url, expected):
        config = {
            "eval": {"eval_types": ["url_match"], "reference_url": "https://git.example/issues/8"}
        }
        evaluator, config_file = self._create_evaluator(config, tmp_path)
        mock_page.url = url
        assert evaluator(trajectory=[], config_file=config_file, page=mock_page) == expected

    @pytest.mark.parametrize(
        "path, expected",
        [
            ("/a?x=1", 1.0),
            ("/b?y=2&extra=3", 1.0),
            ("/c?x=3", 1.0),
            ("/a?x=3&y=2", 0.0),
            ("/a?y=2", 0.0),
            ("/a?x=2&y=2", 0.0),
        ],
    )
    def test_url_match_independent_alternatives(self, mock_page, tmp_path, path, expected):
        config = {
            "eval": {
                "eval_types": ["url_match"],
                "reference_url": (
                    "https://shop.example/a?x=1 |OR| https://shop.example/b?y=2"
                    " |OR| https://shop.example/c?x=3"
                ),
            }
        }
        evaluator, config_file = self._create_evaluator(config, tmp_path)
        mock_page.url = "https://shop.example" + path
        assert evaluator(trajectory=[], config_file=config_file, page=mock_page) == expected

    def test_successful_locator_normal_scoring(self, mock_page, tmp_path):
        # 1. Locator returns normal non-empty text.
        config = {
            "eval": {
                "eval_types": ["program_html"],
                "program_html": [
                    {
                        "url": "last",
                        "locator": "document.querySelector('foo').innerText",
                        "required_contents": {"exact_match": "Hello World"},
                    }
                ],
            }
        }
        mock_page.evaluate.return_value = "Hello World"

        evaluator, config_file = self._create_evaluator(config, tmp_path)
        score = evaluator(
            trajectory=[{"action_type": "stop"}],
            config_file=config_file,
            page=mock_page,
        )

        assert score == 1.0
        mock_page.evaluate.assert_called_with("() => document.querySelector('foo').innerText")

    def test_legitimate_empty_value_normal_scoring(self, mock_page, tmp_path):
        # 2. Locator returns a legitimate empty string.
        config = {
            "eval": {
                "eval_types": ["program_html"],
                "program_html": [
                    {
                        "url": "last",
                        "locator": "document.querySelector('empty').innerText",
                        "required_contents": {"exact_match": ""},
                    }
                ],
            }
        }
        mock_page.evaluate.return_value = ""

        evaluator, config_file = self._create_evaluator(config, tmp_path)
        score = evaluator(
            trajectory=[{"action_type": "stop"}],
            config_file=config_file,
            page=mock_page,
        )

        assert score == 1.0

    def test_page_evaluate_exception_evaluator_failure(self, mock_page, tmp_path):
        # 4. page.evaluate() raises an exception (e.g. element missing).
        config = {
            "eval": {
                "eval_types": ["program_html"],
                "program_html": [
                    {
                        "url": "last",
                        "locator": "document.querySelector('missing').innerText",
                        "required_contents": {"exact_match": ""},
                    }
                ],
            }
        }
        mock_page.evaluate.side_effect = Exception("Element not found")

        evaluator, config_file = self._create_evaluator(config, tmp_path)
        score = evaluator(
            trajectory=[{"action_type": "stop"}],
            config_file=config_file,
            page=mock_page,
        )

        # Missing element results in score 0.0 because it's caught and guarded as None
        assert score == 0.0

    def test_slow_navigation_waits_appropriately(self, mock_page, tmp_path):
        # 5, 6, 8. Check that navigation waits for networkidle and tolerates timeouts.
        config = {
            "eval": {
                "eval_types": ["program_html"],
                "program_html": [
                    {
                        "url": "http://example.com/target",
                        "locator": "document.querySelector('foo').innerText",
                        "required_contents": {"exact_match": "Hello World"},
                    }
                ],
            }
        }

        # The evaluator opens its own tab for target urls
        eval_page = mock_page.context.new_page.return_value
        # Simulate wait_for_load_state throwing a TimeoutError
        eval_page.wait_for_load_state.side_effect = playwright.sync_api.TimeoutError(
            "Timeout exceeded"
        )
        eval_page.evaluate.return_value = "Hello World"

        evaluator, config_file = self._create_evaluator(config, tmp_path)
        score = evaluator(
            trajectory=[{"action_type": "stop"}],
            config_file=config_file,
            page=mock_page,
        )

        eval_page.goto.assert_called_with("http://example.com/target")
        eval_page.wait_for_load_state.assert_called_with("networkidle", timeout=3000)
        assert score == 1.0  # The timeout was tolerated and evaluation proceeded

    def test_target_url_does_not_navigate_agent_page(self, mock_page, tmp_path):
        # validate() runs after every step, so the evaluator must not move the agent's page.
        config = {
            "eval": {
                "eval_types": ["program_html"],
                "program_html": [
                    {
                        "url": "http://example.com/target",
                        "locator": "document.querySelector('foo').innerText",
                        "required_contents": {"exact_match": "Hello World"},
                    }
                ],
            }
        }
        eval_page = mock_page.context.new_page.return_value
        eval_page.evaluate.return_value = "Hello World"

        evaluator, config_file = self._create_evaluator(config, tmp_path)
        score = evaluator(
            trajectory=[{"action_type": "none"}],
            config_file=config_file,
            page=mock_page,
        )

        assert score == 1.0
        mock_page.goto.assert_not_called()
        mock_page.evaluate.assert_not_called()
        eval_page.goto.assert_called_once_with("http://example.com/target")
        eval_page.close.assert_called_once()

    def test_locator_exception_vs_content_mismatch_score(self, mock_page, tmp_path):
        # Documents evaluation-provenance limitation: both locator exception and
        # content mismatch evaluate to 0.0.
        config = {
            "eval": {
                "eval_types": ["program_html"],
                "program_html": [
                    {
                        "url": "last",
                        "locator": "document.querySelector('foo').innerText",
                        "required_contents": {"exact_match": "Expected Content"},
                    }
                ],
            }
        }

        evaluator, config_file = self._create_evaluator(config, tmp_path)

        # Case A: Content mismatch
        mock_page.evaluate.side_effect = None
        mock_page.evaluate.return_value = "Different Content"
        score_mismatch = evaluator(
            trajectory=[{"action_type": "stop"}],
            config_file=config_file,
            page=mock_page,
        )
        assert score_mismatch == 0.0

        # Case B: Locator exception
        mock_page.evaluate.side_effect = Exception("Locator query failed")
        score_exception = evaluator(
            trajectory=[{"action_type": "stop"}],
            config_file=config_file,
            page=mock_page,
        )
        assert score_exception == 0.0
