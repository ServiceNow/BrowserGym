import numpy as np
from PIL import Image

from browsergym.experiments.loop import ExpResult, StepInfo


def test_som_only_screenshots(tmp_path):
    pixels = np.full((2, 2, 3), 128, dtype=np.uint8)
    StepInfo(step=0, obs={"screenshot_som": pixels}).save_step_info(
        tmp_path, save_screenshot=False, save_som=True
    )
    result = ExpResult(tmp_path)

    assert len(result.screenshots_som) == 1
    np.testing.assert_array_equal(result.screenshots_som[0], pixels)
    assert result.screenshots == []


def test_screenshot_series_have_independent_step_numbers(tmp_path):
    Image.new("RGB", (2, 2), "red").save(tmp_path / "screenshot_step_0.png")
    Image.new("RGB", (2, 2), "green").save(tmp_path / "screenshot_som_step_2.jpg")
    (tmp_path / "screenshot_som_step_preview.png").touch()
    result = ExpResult(tmp_path)

    assert len(result.screenshots) == 1
    assert result.screenshots[0].getpixel((0, 0)) == (255, 0, 0)
    assert result.screenshots_som[:2] == [None, None]
    assert result.screenshots_som[2] is result.get_screenshot(2, som=True)
