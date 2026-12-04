"""Deterministic repo analyzer and ecosystem detector tests (plan 05)."""

from __future__ import annotations

import json

import pytest
from tests.context_helpers import build_fixture_repo

from devsandbox.common.types import CheckSpec, CommandConfidence
from devsandbox.context.analyzer import RepoAnalyzer, analyze_repo
from devsandbox.context.detectors import DEFAULT_DETECTORS, Detection, Detector, RepoFiles
from devsandbox.context.detectors.go import GoDetector
from devsandbox.context.detectors.java import JavaDetector
from devsandbox.context.detectors.node import NodeDetector
from devsandbox.context.detectors.python import PythonDetector
from devsandbox.context.detectors.rust import RustDetector


def _commands(profile, kind: str) -> dict[str, tuple[str, str]]:
    specs = getattr(profile, f"{kind}_command_specs")
    return {item.command: (item.source, item.confidence.value) for item in specs}


async def test_python_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "python-pytest")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert profile.revision == fixture.revision
    assert profile.primary_language == "Python"
    assert "Python" in profile.languages
    assert profile.file_count > 0
    assert profile.total_loc_estimate > 0
    assert "pyproject.toml" in profile.manifests
    assert "pip" in profile.package_managers
    assert "FastAPI" in profile.frameworks
    assert _commands(profile, "test")["pytest"] == (
        "pyproject.toml [tool.pytest.ini_options]",
        "high",
    )
    assert "python -m build" in _commands(profile, "build")
    assert "ruff check ." in _commands(profile, "lint")
    assert "mypy ." in _commands(profile, "lint")
    assert profile.ci_files == [".github/workflows/ci.yml"]
    assert "README.md" in profile.docs_found
    assert profile.environment_hints["python_version"] == "3.12"
    assert profile.suggested_validation_image == "devsandbox/validator-base:latest"
    assert any(line.startswith("src/") for line in profile.tree_summary)
    assert profile.readme_excerpt.startswith("# Fixture Python")


async def test_node_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "node-jest")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert {"JavaScript", "TypeScript"} <= set(profile.languages)
    assert {"React", "Jest"} <= set(profile.frameworks)
    assert profile.package_managers == ["npm"]
    assert _commands(profile, "test")["npm test"] == (
        "package.json scripts.test",
        "high",
    )
    assert "npm run build" in _commands(profile, "build")
    assert "npm run lint" in _commands(profile, "lint")
    assert profile.environment_hints["node_version"] == ">=20"
    assert "*.test.*" in profile.test_layout
    assert "tsconfig.json" in profile.key_files


async def test_go_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "go")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert profile.primary_language == "Go"
    assert profile.package_managers == ["go"]
    assert "Gin" in profile.frameworks
    assert _commands(profile, "test")["go test ./..."] == ("go.mod found", "high")
    assert "go vet ./..." in _commands(profile, "lint")
    assert profile.environment_hints["go_version"] == "1.22"
    assert "*_test.go" in profile.test_layout


async def test_rust_workspace_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "rust-workspace")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert profile.primary_language == "Rust"
    assert profile.package_managers == ["cargo"]
    assert {"Axum", "Tokio", "Serde"} <= set(profile.frameworks)
    assert _commands(profile, "test")["cargo test --workspace"] == (
        "Cargo.toml workspace",
        "high",
    )
    assert "cargo build --workspace" in _commands(profile, "build")
    assert "cargo clippy --workspace -- -D warnings" in _commands(profile, "lint")
    assert profile.environment_hints["rust_version"] == "1.79.0"
    assert profile.environment_hints["cargo_workspace"] == "crates/api, crates/core"
    assert {"tests/", "benches/"} <= set(profile.test_layout)
    assert {"rustfmt", "clippy"} <= set(profile.conventions)
    assert {"Cargo.toml", "crates/api/Cargo.toml", "crates/core/Cargo.toml"} <= set(
        profile.manifests
    )


def test_rust_detector_handles_single_crate_and_workspace_members() -> None:
    single = RepoFiles(
        paths=("Cargo.toml", "src/lib.rs"),
        contents={
            "Cargo.toml": (
                "[package]\nname='single'\nversion='0.1.0'\n[dependencies]\naxum='0.7'\n"
            )
        },
    )
    detection = RustDetector().detect(single)
    assert detection.test_commands[0].command == "cargo test"
    assert "Axum" in detection.frameworks

    workspace = RepoFiles(
        paths=("Cargo.toml", "crates/api/Cargo.toml"),
        contents={
            "Cargo.toml": (
                "[workspace]\nmembers=['crates/api']\n[workspace.dependencies]\naxum='0.7'\n"
            )
        },
    )
    detection = RustDetector().detect(workspace)
    assert detection.test_commands[0].command == "cargo test --workspace"
    assert detection.environment_hints["cargo_workspace"] == "crates/api"

    nested = RepoFiles(
        paths=("crates/engine/Cargo.toml", "crates/engine/src/lib.rs"),
        contents={"crates/engine/Cargo.toml": "[package]\nname='engine'\n"},
    )
    detection = RustDetector().detect(nested)
    assert detection.test_commands[0].command == "cd crates/engine && cargo test"
    assert detection.build_commands[0].command == "cd crates/engine && cargo build"


def test_node_detector_supports_workspaces_and_nested_packages() -> None:
    files = RepoFiles(
        paths=(
            "package.json",
            "pnpm-workspace.yaml",
            "packages/a/package.json",
            "packages/b/package.json",
        ),
        contents={
            "package.json": json.dumps({"private": True, "workspaces": ["packages/*"]}),
            "pnpm-workspace.yaml": 'packages:\n  - "packages/*"\n',
            "packages/a/package.json": json.dumps({"scripts": {"test": "vitest"}}),
            "packages/b/package.json": json.dumps({"scripts": {"build": "vite build"}}),
        },
    )
    detection = NodeDetector().detect(files)
    assert detection.package_managers == ["pnpm"]
    assert detection.test_commands[0].command == "pnpm -r test"
    assert detection.build_commands[0].command == "pnpm -r run build"
    assert detection.environment_hints["workspaces"] == "packages/*"
    assert "workspaces" in detection.conventions

    nested = RepoFiles(
        paths=("apps/web/package.json",),
        contents={"apps/web/package.json": json.dumps({"scripts": {"test": "jest"}})},
    )
    detection = NodeDetector().detect(nested)
    assert detection.test_commands[0].command == "npm --prefix apps/web test"


def test_go_detector_scopes_nested_modules_and_reads_go_work() -> None:
    files = RepoFiles(
        paths=(
            "go.work",
            "services/api/go.mod",
            "services/api/main.go",
        ),
        contents={
            "go.work": "go 1.22\n\nuse ./services/api\n",
            "services/api/go.mod": (
                "module example.com/api\n\ngo 1.22\n\nrequire github.com/labstack/echo/v4 v4.12.0\n"
            ),
        },
    )
    detection = GoDetector().detect(files)
    assert detection.test_commands[0].command == "cd services/api && go test ./..."
    assert detection.environment_hints["go_workspace"] == "services/api"
    assert detection.frameworks == ["Echo"]


async def test_java_maven_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "java-maven")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert profile.primary_language == "Java"
    assert profile.package_managers == ["maven"]
    assert {"Spring Boot", "JUnit"} <= set(profile.frameworks)
    assert _commands(profile, "test")["./mvnw test"] == ("pom.xml found", "high")
    assert "./mvnw package" in _commands(profile, "build")
    assert "./mvnw verify" in _commands(profile, "lint")
    assert profile.environment_hints["java_version"] == "21"
    assert profile.environment_hints["package_manager"] == "maven"
    assert {"checkstyle", "maven-wrapper"} <= set(profile.conventions)
    assert "src/test/java/" in profile.test_layout


async def test_java_gradle_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "java-gradle")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert profile.primary_language == "Kotlin"
    assert profile.package_managers == ["gradle"]
    assert {"Spring Boot", "JUnit", "Kotlin"} <= set(profile.frameworks)
    assert _commands(profile, "test")["./gradlew test"] == (
        "build.gradle.kts found",
        "high",
    )
    assert "./gradlew build" in _commands(profile, "build")
    assert profile.environment_hints["java_version"] == "21"
    assert "gradle-wrapper" in profile.conventions
    assert "src/test/kotlin/" in profile.test_layout


def test_java_detector_reads_modules_and_wrappers() -> None:
    files = RepoFiles(
        paths=(
            "pom.xml",
            "mvnw",
            "module-a/pom.xml",
            "src/test/java/AppTest.java",
        ),
        contents={
            "pom.xml": (
                "<project><modules><module>module-a</module></modules>"
                "<properties><java.version>17</java.version></properties>"
                "<dependencies><dependency><artifactId>junit-jupiter</artifactId>"
                "</dependency></dependencies></project>"
            )
        },
    )
    detection = JavaDetector().detect(files)
    assert detection.test_commands[0].command == "./mvnw test"
    assert detection.environment_hints["java_version"] == "17"
    assert detection.environment_hints["maven_modules"] == "module-a"
    assert "JUnit" in detection.frameworks
    assert "maven-wrapper" in detection.conventions

    gradle = RepoFiles(
        paths=("build.gradle.kts", "settings.gradle.kts"),
        contents={
            "build.gradle.kts": (
                'plugins { id("org.springframework.boot") version "3.3.0" }\n'
                "kotlin { jvmToolchain(21) }\n"
            ),
            "settings.gradle.kts": 'include(":app", ":lib")\n',
        },
    )
    detection = JavaDetector().detect(gradle)
    assert detection.test_commands[0].command == "gradle test"
    assert detection.environment_hints["java_version"] == "21"
    assert detection.environment_hints["gradle_modules"] == "app, lib"
    assert "Spring Boot" in detection.frameworks


async def test_mixed_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "mixed")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert {"Python", "TypeScript"} <= set(profile.languages)
    assert {"FastAPI", "React", "Next.js"} <= set(profile.frameworks)
    assert {"npm", "pip"} <= set(profile.package_managers)
    assert any("multiple ecosystems" in warning for warning in profile.warnings)
    assert {"npm test", "pytest"} <= set(profile.test_commands)


async def test_empty_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "empty")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert profile.file_count == 0
    assert profile.languages == []
    assert profile.primary_language is None
    assert profile.manifests == []
    assert profile.test_commands == []
    assert profile.suggested_validation_image is None
    assert "repository has no tracked files" in profile.warnings


async def test_no_tests_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "no-tests")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert profile.primary_language == "Python"
    assert "setup.py" in profile.manifests
    assert profile.test_command_specs == []
    assert "no test command detected" in profile.warnings


async def test_monorepo_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "monorepo")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert {"Python", "TypeScript"} <= set(profile.languages)
    assert {"pnpm", "pip", "make"} <= set(profile.package_managers)
    assert "React" in profile.frameworks
    assert {"pnpm --dir apps/web test", "pytest", "make test"} <= set(profile.test_commands)
    assert "apps/web/package.json" in profile.manifests
    assert "services/api/pyproject.toml" in profile.manifests
    assert any("multiple ecosystems" in warning for warning in profile.warnings)


async def test_polyglot_monorepo_profile(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "monorepo-polyglot")
    profile = await analyze_repo(fixture.handle, fixture.revision)

    assert {"Go", "Java", "Rust", "TypeScript"} <= set(profile.languages)
    assert {"cargo", "go", "make", "maven", "pnpm"} <= set(profile.package_managers)
    assert {"Gin", "JUnit", "React", "Serde", "Vitest"} <= set(profile.frameworks)
    assert {
        "cd crates/engine && cargo test",
        "cd services/api && go test ./...",
        "cd services/billing && mvn test",
        "make test",
        "pnpm -r test",
    } <= set(profile.test_commands)
    assert "pnpm -r run build" in profile.build_commands
    assert "cd services/api && go vet ./..." in profile.lint_commands
    assert profile.environment_hints["workspaces"] == "packages/*"
    assert profile.environment_hints["java_version"] == "21"
    assert any("multiple ecosystems" in warning for warning in profile.warnings)


async def test_profile_is_byte_identical_for_same_revision(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "python-pytest")
    analyzer = RepoAnalyzer()
    first = await analyzer.analyze_repo(fixture.handle, fixture.revision)
    second = await analyzer.analyze_repo(fixture.handle, fixture.revision)

    assert first.model_dump_json() == second.model_dump_json()
    assert json.loads(first.model_dump_json()) == json.loads(second.model_dump_json())


async def test_spec_validation_commands_override_detected(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "python-pytest")
    override = CheckSpec(name="unit", run="python -m pytest -q", timeout_seconds=60)
    profile = await analyze_repo(fixture.handle, fixture.revision, validation_commands=[override])

    assert profile.test_commands == ["python -m pytest -q"]
    assert profile.effective_test_commands == ["python -m pytest -q"]
    assert "pytest" in {item.command for item in profile.test_command_specs}
    assert profile.spec_commands[0].source == "spec.validation.commands[0] (unit)"
    assert "spec validation commands override" in " ".join(profile.warnings)


async def test_analysis_never_executes_repo_code(tmp_path) -> None:
    fixture = build_fixture_repo(tmp_path, "python-pytest")
    await analyze_repo(fixture.handle, fixture.revision)

    assert not (fixture.source / "CONFTEST_CANARY_EXECUTED").exists()
    assert not (fixture.source / "SETUP_CANARY_EXECUTED").exists()
    assert list(tmp_path.rglob("*CANARY_EXECUTED")) == []


def test_builtin_detectors_conform_to_protocol() -> None:
    assert DEFAULT_DETECTORS
    assert all(isinstance(detector, Detector) for detector in DEFAULT_DETECTORS)


def test_python_detector_is_independently_testable() -> None:
    files = RepoFiles(
        paths=("pyproject.toml", "src/app.py", "tests/test_app.py"),
        contents={
            "pyproject.toml": (
                "[project]\nname='x'\ndependencies=['pytest']\n"
                "[tool.pytest.ini_options]\ntestpaths=['tests']\n"
            )
        },
    )
    detection = PythonDetector().detect(files)
    assert isinstance(detection, Detection)
    assert detection.detected
    assert detection.test_commands[0].command == "pytest"
    assert detection.test_commands[0].confidence is CommandConfidence.HIGH


@pytest.mark.parametrize(
    ("fixture_name", "expected_language"),
    [
        ("python-pytest", "Python"),
        ("node-jest", "TypeScript"),
        ("go", "Go"),
        ("rust-workspace", "Rust"),
        ("java-maven", "Java"),
        ("java-gradle", "Kotlin"),
    ],
)
async def test_primary_language_detection(tmp_path, fixture_name, expected_language) -> None:
    fixture = build_fixture_repo(tmp_path, fixture_name)
    profile = await analyze_repo(fixture.handle, fixture.revision)
    assert profile.primary_language == expected_language
