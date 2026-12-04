"""Unit tests for the sandboxed validation check runner (plan 09)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.fakes.sandbox import FakeSandboxManager

from devsandbox.common.errors import SandboxError
from devsandbox.common.types import CheckSpec, NetworkPolicy, ResourceProfile
from devsandbox.config.policy import SecurityPolicy
from devsandbox.config.settings import DevSandboxSettings, SecurityConfig
from devsandbox.sandbox.interfaces import SandboxResult
from devsandbox.validation.config import ValidationConfig
from devsandbox.validation.models import FailureKind
from devsandbox.validation.runner import CheckRunner, safe_attempt_id


def _result(
    tmp_path: Path,
    *,
    stdout: str = "",
    stderr: str = "",
    exit_code: int | None = 0,
    timed_out: bool = False,
    oom_killed: bool = False,
    container_id: str = "container-1",
) -> SandboxResult:
    out = tmp_path / "stdout.log"
    err = tmp_path / "stderr.log"
    out.write_text(stdout)
    err.write_text(stderr)
    return SandboxResult(
        container_id=container_id,
        exit_code=exit_code,
        timed_out=timed_out,
        oom_killed=oom_killed,
        stdout_path=out,
        stderr_path=err,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        finished_at=datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC),
        peak_memory_mb=None,
    )


def _runner(
    sandbox: FakeSandboxManager,
    tmp_path: Path,
    *,
    config: ValidationConfig | None = None,
    policy: SecurityPolicy | None = None,
) -> CheckRunner:
    return CheckRunner(sandbox, config or ValidationConfig(), policy=policy)


@pytest.mark.asyncio
async def test_passing_check_maps_to_passed(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, stdout="ok"))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest -q", kind="test"), tmp_path, attempt_id="a1"
    )

    assert result.status == "passed"
    assert result.passed is True
    assert result.exit_code == 0
    assert result.duration_seconds == 1.0
    request = sandbox.calls[0]
    assert request.secret_files == {}
    assert request.network.mode == "none"
    assert request.image == "devsandbox/validator:latest"
    assert request.resources == ResourceProfile(
        cpu_cores=1.0, memory_mb=2048, disk_mb=4096, pids_limit=512
    )
    assert request.labels["devsandbox.check"] == "tests"
    assert sandbox.destroyed == ["container-1"]


@pytest.mark.asyncio
async def test_failing_check_maps_to_failed_kind(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, stderr="assertion failed", exit_code=1))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest -q", kind="test"), tmp_path, attempt_id="a1"
    )

    assert result.status == "failed"
    assert result.passed is False
    assert result.failure_kind is FailureKind.TEST_FAILURE
    assert "exit code 1" in result.reason
    assert "assertion failed" in result.stderr_tail


@pytest.mark.asyncio
async def test_expected_exit_codes_are_honoured(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, exit_code=5))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="migrations", run="check", expected_exit_codes=[0, 5]),
        tmp_path,
        attempt_id="a1",
    )

    assert result.status == "passed"


@pytest.mark.asyncio
async def test_timeout_maps_to_timeout(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_timeout()
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="sleep 600", timeout_seconds=1), tmp_path, attempt_id="a1"
    )

    assert result.status == "timeout"
    assert result.failure_kind is FailureKind.TIMEOUT


@pytest.mark.asyncio
async def test_sandbox_error_maps_to_infra_error(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.fail(SandboxError("docker unavailable"))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest -q"), tmp_path, attempt_id="a1"
    )

    assert result.status == "error"
    assert result.failure_kind is FailureKind.INFRA_ERROR
    assert "docker unavailable" in result.reason


@pytest.mark.asyncio
async def test_output_is_redacted_and_truncated(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    secret = "ghp_" + "a" * 30
    sandbox.queue_result(_result(tmp_path, stdout="x" * 5000 + "\n" + secret, stderr="err"))
    runner = _runner(sandbox, tmp_path, config=ValidationConfig(max_output_bytes=256))
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest -q"), tmp_path, attempt_id="a1"
    )

    assert "ghp_" not in result.stdout_tail
    assert "[REDACTED]" in result.stdout_tail
    assert "truncated" in result.stdout_tail
    assert len(result.output.encode("utf-8")) <= 256 + len(
        "\n[... output truncated by devsandbox ...]\n"
    )


@pytest.mark.asyncio
async def test_success_and_failure_regex(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, stdout="ALL GOOD"))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest", success_regex=r"ALL GOOD"), tmp_path, attempt_id="a1"
    )
    assert result.status == "passed"

    sandbox.queue_result(_result(tmp_path, stdout="1 failed"))
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest", failure_regex=r"\d+ failed"),
        tmp_path,
        attempt_id="a2",
    )
    assert result.status == "failed"


@pytest.mark.asyncio
async def test_invalid_regex_is_infra_error(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, exit_code=0))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest", success_regex="["), tmp_path, attempt_id="a1"
    )
    assert result.status == "error"
    assert result.failure_kind is FailureKind.INFRA_ERROR


@pytest.mark.asyncio
async def test_junit_results_are_parsed(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    reports.joinpath("junit.xml").write_text(
        '<testsuite tests="4" failures="1" errors="0" skipped="2"></testsuite>'
    )
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, exit_code=0))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest", junit_xml_path="reports/junit.xml"),
        tmp_path,
        attempt_id="a1",
    )

    assert result.tests_total == 4
    assert result.tests_failed == 1
    assert result.tests_skipped == 2
    assert result.tests_errors == 0


@pytest.mark.asyncio
async def test_junit_testcases_fill_missing_aggregate_counts(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    reports.joinpath("junit.xml").write_text(
        "<testsuites><testsuite>"
        "<testcase name='a'/>"
        "<testcase name='b'><failure/></testcase>"
        "<testcase name='c'><skipped/></testcase>"
        "</testsuite></testsuites>"
    )
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest", junit_xml_path="reports/junit.xml"),
        tmp_path,
        attempt_id="a1",
    )

    assert (result.tests_total, result.tests_failed, result.tests_skipped, result.tests_errors) == (
        3,
        1,
        1,
        0,
    )


@pytest.mark.asyncio
async def test_namespaced_junit_xml_is_parsed(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    reports.joinpath("junit.xml").write_text(
        '<testsuites xmlns="urn:junit"><testsuite>'
        "<testcase name='a'/>"
        "<testcase name='b'><failure/></testcase>"
        "</testsuite></testsuites>"
    )
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest", junit_xml_path="reports/junit.xml"),
        tmp_path,
        attempt_id="a1",
    )

    assert (result.tests_total, result.tests_failed) == (2, 1)


@pytest.mark.parametrize(
    ("filename", "content", "format_name", "percent", "total", "covered"),
    [
        (
            "cobertura.xml",
            '<coverage line-rate="0.75" lines-valid="100" lines-covered="75"/>',
            "cobertura",
            75.0,
            100,
            75,
        ),
        (
            "jacoco.xml",
            '<report><counter type="LINE" missed="2" covered="8"/></report>',
            "jacoco",
            80.0,
            10,
            8,
        ),
        (
            "lcov.info",
            "TN:\nSF:src/app.py\nLF:10\nLH:7\nend_of_record\n",
            "lcov",
            70.0,
            10,
            7,
        ),
    ],
)
async def test_coverage_reports_are_parsed(
    tmp_path: Path,
    filename: str,
    content: str,
    format_name: str,
    percent: float,
    total: int,
    covered: int,
) -> None:
    reports = tmp_path / "reports"
    reports.mkdir(exist_ok=True)
    reports.joinpath(filename).write_text(content)
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path))
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(
            name="tests",
            run="pytest",
            coverage_xml_path=f"reports/{filename}",
        ),
        tmp_path,
        attempt_id="a1",
    )

    assert result.coverage is not None
    assert result.coverage.format == format_name
    assert result.coverage.percent == percent
    assert result.coverage.lines_total == total
    assert result.coverage.lines_covered == covered


@pytest.mark.asyncio
async def test_test_selection_skips_unrelated_optional_checks(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path))
    runner = _runner(
        sandbox,
        tmp_path,
        config=ValidationConfig(test_selection_enabled=True),
    )
    checks = [
        CheckSpec(
            name="required-tests",
            run="pytest",
            required=True,
            only_if_changed=["**/*.py"],
        ),
        CheckSpec(
            name="docs-lint",
            run="markdownlint",
            required=False,
            only_if_changed=["docs/**"],
        ),
    ]
    results = await runner.run_checks(
        checks,
        tmp_path,
        attempt_id="a1",
        changed_paths=["README.md"],
    )

    assert results[0].status == "passed"
    assert results[1].status == "skipped"
    assert "test selection" in results[1].reason
    assert len(sandbox.calls) == 1


@pytest.mark.asyncio
async def test_identical_checks_can_reuse_results(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path))
    runner = _runner(
        sandbox,
        tmp_path,
        config=ValidationConfig(reuse_identical_checks=True),
    )
    checks = [
        CheckSpec(name="tests-a", run="pytest -q"),
        CheckSpec(name="tests-b", run="pytest -q"),
    ]
    results = await runner.run_checks(checks, tmp_path, attempt_id="a1")

    assert [result.status for result in results] == ["passed", "passed"]
    assert results[1].reason == "reused result from tests-a"
    assert len(sandbox.calls) == 1


@pytest.mark.asyncio
async def test_flaky_reruns_are_detected_without_hiding_the_failure(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, exit_code=1, stderr="flaky"))
    sandbox.queue_result(_result(tmp_path, exit_code=0))
    runner = _runner(
        sandbox,
        tmp_path,
        config=ValidationConfig(flaky_reruns=1),
    )
    results = await runner.run_checks(
        [CheckSpec(name="tests", run="pytest", kind="test")],
        tmp_path,
        attempt_id="a1",
    )
    result = results[0]

    assert result.status == "failed"
    assert result.flaky is True
    assert result.flaky_reruns == 1
    assert "failure stands" in result.reason
    assert len(sandbox.calls) == 2


@pytest.mark.asyncio
async def test_flaky_reruns_can_pass_when_explicitly_enabled(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, exit_code=1))
    sandbox.queue_result(_result(tmp_path, exit_code=0))
    runner = _runner(
        sandbox,
        tmp_path,
        config=ValidationConfig(flaky_reruns=1, flaky_pass_on_retry=True),
    )
    results = await runner.run_checks(
        [CheckSpec(name="tests", run="pytest", kind="test")],
        tmp_path,
        attempt_id="a1",
    )
    result = results[0]

    assert result.status == "passed"
    assert result.flaky is True
    assert result.flaky_reruns == 1
    assert "passed on flaky rerun" in result.reason


@pytest.mark.asyncio
async def test_working_dir_escape_is_rejected(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    runner = _runner(sandbox, tmp_path)
    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest", working_dir="../outside"),
        tmp_path,
        attempt_id="a1",
    )

    assert result.status == "error"
    assert result.failure_kind is FailureKind.INFRA_ERROR
    assert sandbox.calls == []


@pytest.mark.asyncio
async def test_allowlist_network_is_forwarded_to_sandbox(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path))
    settings = DevSandboxSettings(
        security=SecurityConfig(
            allow_network_allowlist=True,
            allowlist_hosts=["pypi.org"],
        )
    )
    runner = _runner(
        sandbox,
        tmp_path,
        config=ValidationConfig(
            network=NetworkPolicy(mode="allowlist", allowed_hosts=["pypi.org"])
        ),
        policy=SecurityPolicy(settings),
    )
    result = await runner.run_check(
        CheckSpec(
            name="setup",
            run="pip install x",
            network="allowlist",
            allowed_hosts=["pypi.org"],
            kind="setup",
        ),
        tmp_path,
        attempt_id="a1",
    )

    assert result.status == "passed"
    assert len(sandbox.calls) == 1
    assert sandbox.calls[0].network.mode == "allowlist"
    assert sandbox.calls[0].network.allowed_hosts == ["pypi.org"]


@pytest.mark.asyncio
async def test_policy_narrows_network_and_resources(tmp_path: Path) -> None:
    settings = DevSandboxSettings(security=SecurityConfig(allow_network_default=False))
    policy = SecurityPolicy(settings)
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path))
    runner = _runner(
        sandbox,
        tmp_path,
        config=ValidationConfig(network=NetworkPolicy(mode="full")),
        policy=policy,
    )
    await runner.run_check(
        CheckSpec(name="setup", run="pip install x", network="full", kind="setup"),
        tmp_path,
        attempt_id="a1",
    )

    assert sandbox.calls[0].network.mode == "none"


@pytest.mark.asyncio
async def test_unpinned_validation_image_is_rejected_before_docker(tmp_path: Path) -> None:
    settings = DevSandboxSettings(security=SecurityConfig(require_pinned_images=True))
    sandbox = FakeSandboxManager()
    runner = _runner(
        sandbox,
        tmp_path,
        config=ValidationConfig(image="devsandbox/validator:latest"),
        policy=SecurityPolicy(settings),
    )

    result = await runner.run_check(
        CheckSpec(name="tests", run="pytest -q", kind="test"),
        tmp_path,
        attempt_id="a1",
    )

    assert result.status == "error"
    assert result.failure_kind is FailureKind.INFRA_ERROR
    assert "not pinned by digest" in result.reason
    assert sandbox.calls == []


@pytest.mark.asyncio
async def test_optional_checks_can_be_short_circuited(tmp_path: Path) -> None:
    sandbox = FakeSandboxManager()
    sandbox.queue_result(_result(tmp_path, exit_code=1))
    runner = _runner(
        sandbox,
        tmp_path,
        config=ValidationConfig(short_circuit_on_required_failure=True),
    )
    checks = [
        CheckSpec(name="required-tests", run="pytest", required=True),
        CheckSpec(name="optional-lint", run="ruff", required=False),
    ]
    results = await runner.run_checks(checks, tmp_path, attempt_id="a1")

    assert results[0].status == "failed"
    assert results[1].status == "skipped"
    assert len(sandbox.calls) == 1


def test_flaky_reruns_are_bounded() -> None:
    with pytest.raises(ValueError, match="between 0 and 3"):
        ValidationConfig(flaky_reruns=4)
    with pytest.raises(ValueError, match="between 0 and 3"):
        ValidationConfig(flaky_reruns=-1)


def test_safe_attempt_id() -> None:
    assert safe_attempt_id("task-1/a1") == "task-1-a1"
    assert safe_attempt_id("...") == "validation"
