import dataclasses
from unittest.mock import MagicMock, patch

from browsergym.experiments.agent import AgentInfo
from browsergym.experiments.loop import (
    AbstractAgentArgs,
    EnvArgs,
    ExpArgs,
    ExpResult,
    StepInfo,
)


@dataclasses.dataclass
class _DummyAgentArgs(AbstractAgentArgs):
    agent_name: str = "DummyAgent"

    def make_agent(self):
        agent = MagicMock()
        agent.obs_preprocessor = None
        agent.action_set = MagicMock()
        agent.action_set.to_python_code = MagicMock(return_value="")
        agent.get_action.return_value = ("click('1')", AgentInfo(think="Click button"))
        return agent


class _FakeEnv:
    def __init__(self):
        self.unwrapped = MagicMock()
        self.unwrapped.chat = MagicMock()

    def reset(self, seed=None):
        return _make_obs(), _make_env_info()

    def step(self, action):
        return _make_obs(), 1.0, True, False, _make_env_info()

    def close(self):
        pass


@dataclasses.dataclass
class _DummyEnvArgs(EnvArgs):
    def make_env(self, action_mapping, exp_dir, exp_task_kwargs={}, use_raw_page_output=False):
        return _FakeEnv()


def _make_env_info():
    return {
        "task_info": {},
        "RAW_REWARD_GLOBAL": None,
        "action_exec_start": 0.0,
        "action_exec_stop": 0.0,
        "action_exec_timeout": 0.0,
    }


def _make_obs():
    return {"url": "about:blank", "goal": "test"}


def test_tape_with_agent_info_default_extra_info_none(tmp_path, monkeypatch):
    step0 = StepInfo(
        step=0,
        obs=_make_obs(),
        reward=0.0,
        terminated=True,
        truncated=False,
        action="click('1')",
        agent_info=vars(AgentInfo(think="Click button")).copy(),
        stats={},
    )
    exp_result = ExpResult(tmp_path)
    exp_result._exp_args = ExpArgs(agent_args=_DummyAgentArgs(), env_args=EnvArgs(task_name="mock"))
    monkeypatch.setattr(ExpResult, "steps_info", property(lambda self: [step0]))

    tape = exp_result.tape
    assert [s["kind"] for s in tape["steps"]] == [
        "browsergym_observation",
        "browsergym_thought",
        "browsergym_action",
    ]


def test_tape_with_missing_extra_info_and_terminal_none_action(tmp_path, monkeypatch):
    step0 = StepInfo(
        step=0,
        obs=_make_obs(),
        reward=0.0,
        terminated=False,
        truncated=False,
        action="click('1')",
        agent_info={"think": "Click button"},
        stats={},
    )
    step1 = StepInfo(
        step=1,
        obs=_make_obs(),
        reward=1.0,
        terminated=True,
        truncated=False,
        action=None,
        agent_info={},
        stats={},
    )

    exp_result = ExpResult(tmp_path)
    exp_result._exp_args = ExpArgs(agent_args=_DummyAgentArgs(), env_args=EnvArgs(task_name="mock"))
    monkeypatch.setattr(ExpResult, "steps_info", property(lambda self: [step0, step1]))

    tape = exp_result.tape
    kinds = [s["kind"] for s in tape["steps"]]
    assert kinds == [
        "browsergym_observation",
        "browsergym_thought",
        "browsergym_action",
        "browsergym_observation",
    ]
    assert tape["metadata"]["author"] == "browsergym_agent_[DummyAgent]"


def test_tape_reuses_explicit_tape_segment(tmp_path, monkeypatch):
    custom_segment = [{"kind": "custom_step", "value": 42}]
    step0 = StepInfo(
        step=0,
        obs=_make_obs(),
        reward=1.0,
        terminated=True,
        truncated=False,
        action="noop()",
        agent_info={"extra_info": {"tape_segment": custom_segment}},
        stats={},
    )

    exp_result = ExpResult(tmp_path)
    exp_result._exp_args = ExpArgs(agent_args=_DummyAgentArgs(), env_args=EnvArgs(task_name="mock"))
    monkeypatch.setattr(ExpResult, "steps_info", property(lambda self: [step0]))

    tape = exp_result.tape
    assert tape["steps"] == custom_segment


def test_tape_with_empty_string_action(tmp_path):
    step0 = StepInfo(
        step=0,
        obs=_make_obs(),
        reward=0.0,
        terminated=True,
        truncated=False,
        action="",
        agent_info={},
        stats={},
    )
    exp_result = ExpResult(tmp_path)
    segment = exp_result._create_tape_segment(step0)

    assert [s["kind"] for s in segment] == ["browsergym_observation"]


def test_tape_with_none_agent_info(tmp_path):
    step0 = StepInfo(
        step=0,
        obs=_make_obs(),
        reward=0.0,
        terminated=True,
        truncated=False,
        action="noop()",
        agent_info=None,
        stats={},
    )
    exp_result = ExpResult(tmp_path)
    segment = exp_result._create_tape_segment(step0)

    assert [s["kind"] for s in segment] == ["browsergym_observation", "browsergym_action"]


def test_tape_after_mock_exp_run(tmp_path):
    exp = ExpArgs(
        agent_args=_DummyAgentArgs(),
        env_args=_DummyEnvArgs(task_name="mock.task", task_seed=0, max_steps=5),
        exp_dir=tmp_path / "exp",
        save_screenshot=False,
    )
    exp.exp_name = "test_tape"

    with (
        patch("browsergym.experiments.loop.save_package_versions"),
        patch("browsergym.experiments.loop.count_tokens", return_value=0),
    ):
        exp.prepare(tmp_path)
        exp.run()

    assert exp.err_msg is None
    exp_result = ExpResult(exp.exp_dir)
    tape = exp_result.tape
    assert [s["kind"] for s in tape["steps"]] == [
        "browsergym_observation",
        "browsergym_thought",
        "browsergym_action",
        "browsergym_observation",
    ]
    assert tape["metadata"]["author"] == "browsergym_agent_[DummyAgent]"
