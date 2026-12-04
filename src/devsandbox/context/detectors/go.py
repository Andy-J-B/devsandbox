"""Go ecosystem detector."""

from __future__ import annotations

import re
import shlex

from ...common.types import CommandConfidence, DetectedCommand
from .base import Detection, RepoFiles

_FRAMEWORKS: dict[str, str] = {
    "github.com/gin-gonic/gin": "Gin",
    "github.com/go-chi/chi": "chi",
    "github.com/gofiber/fiber": "Fiber",
    "github.com/gorilla/mux": "gorilla/mux",
    "github.com/labstack/echo": "Echo",
    "github.com/spf13/cobra": "Cobra",
    "github.com/stretchr/testify": "Testify",
    "github.com/urfave/cli": "urfave/cli",
    "gorm.io/gorm": "GORM",
    "google.golang.org/grpc": "gRPC",
}

_MODULE_RE = re.compile(r"^\s*module\s+(\S+)", re.MULTILINE)
_GO_RE = re.compile(r"^\s*go\s+(\S+)", re.MULTILINE)


def _go_mod(files: RepoFiles, path: str) -> tuple[str, str, list[str]]:
    text = files.read(path) or ""
    module_match = _MODULE_RE.search(text)
    version_match = _GO_RE.search(text)
    requires: list[str] = []
    in_require = False
    for raw_line in text.splitlines():
        line = raw_line.split("//", 1)[0].strip()
        if line.startswith("require ("):
            in_require = True
            continue
        if in_require and line == ")":
            in_require = False
            continue
        if in_require and line:
            requires.append(line.split()[0])
        elif line.startswith("require "):
            parts = line.split()
            if len(parts) >= 2:
                requires.append(parts[1])
    return (
        module_match.group(1) if module_match else "",
        version_match.group(1) if version_match else "",
        requires,
    )


def _go_work_dirs(files: RepoFiles, path: str) -> list[str]:
    """Return the module directories listed by a ``go.work`` file."""
    text = files.read(path) or ""
    dirs: list[str] = []
    in_use = False
    for raw_line in text.splitlines():
        line = raw_line.split("//", 1)[0].strip()
        if line.startswith("use ("):
            in_use = True
            continue
        if in_use and line == ")":
            in_use = False
            continue
        if in_use and line:
            dirs.append(line.split()[0])
        elif line.startswith("use "):
            parts = line.split()
            if len(parts) >= 2:
                dirs.append(parts[1])
    return sorted({entry.strip("./") or "." for entry in dirs})


def _framework_for(module: str) -> str | None:
    for prefix, framework in _FRAMEWORKS.items():
        if module == prefix or module.startswith(f"{prefix}/") or module.startswith(f"{prefix}."):
            return framework
    return None


def _in_dir(directory: str, command: str) -> str:
    if directory in ("", "."):
        return command
    return f"cd {shlex.quote(directory)} && {command}"


class GoDetector:
    """Detect Go modules and standard Go commands."""

    name = "go"

    def detect(self, files: RepoFiles) -> Detection:
        """Return Go findings for ``files``."""
        has_go = any(path.endswith(".go") for path in files.paths)
        go_mods = files.by_name("go.mod")
        go_works = files.by_name("go.work")
        if not go_mods and not go_works and not has_go:
            return Detection(ecosystem=self.name)

        manifests: list[str] = [*go_mods, *files.by_name("go.sum"), *go_works]
        go_version = ""
        requires: list[str] = []
        module_dirs: list[tuple[str, str]] = []
        for path in go_mods:
            _module, version, deps = _go_mod(files, path)
            go_version = go_version or version
            requires.extend(deps)
            directory = path.rsplit("/", 1)[0] if "/" in path else ""
            module_dirs.append((directory, path))
        workspace_dirs: list[str] = []
        for path in go_works:
            workspace_dirs.extend(_go_work_dirs(files, path))
        if not module_dirs:
            module_dirs.extend((directory, "go.work") for directory in workspace_dirs)
        if not module_dirs:
            module_dirs.append(("", "Go source files"))
        frameworks = sorted(
            {framework for dep in requires if (framework := _framework_for(dep)) is not None}
        )

        test_commands: list[DetectedCommand] = []
        build_commands: list[DetectedCommand] = []
        lint_commands: list[DetectedCommand] = []
        has_golangci = bool(files.by_name(".golangci.yml", ".golangci.yaml"))
        for directory, manifest in dict.fromkeys(module_dirs):
            source = f"{manifest} found"
            test_commands.append(
                DetectedCommand(
                    command=_in_dir(directory, "go test ./..."),
                    source=source,
                    confidence=CommandConfidence.HIGH,
                )
            )
            build_commands.append(
                DetectedCommand(
                    command=_in_dir(directory, "go build ./..."),
                    source=source,
                    confidence=CommandConfidence.HIGH,
                )
            )
            if has_golangci:
                lint_commands.append(
                    DetectedCommand(
                        command=_in_dir(directory, "golangci-lint run"),
                        source=".golangci.yml config found",
                        confidence=CommandConfidence.HIGH,
                    )
                )
            else:
                lint_commands.append(
                    DetectedCommand(
                        command=_in_dir(directory, "go vet ./..."),
                        source=source,
                        confidence=CommandConfidence.MEDIUM,
                    )
                )

        test_layout: list[str] = []
        if any(path.endswith("_test.go") for path in files.paths):
            test_layout.append("*_test.go")
        for directory in ("tests", "test"):
            if any(path.startswith(f"{directory}/") for path in files.paths):
                test_layout.append(f"{directory}/")

        environment_hints: dict[str, str] = {}
        if go_version:
            environment_hints["go_version"] = go_version
        if workspace_dirs:
            environment_hints["go_workspace"] = ", ".join(workspace_dirs)

        return Detection(
            ecosystem=self.name,
            package_managers=["go"] if (manifests or has_go) else [],
            manifests=sorted(set(manifests)),
            frameworks=frameworks,
            build_commands=build_commands,
            test_commands=test_commands,
            lint_commands=lint_commands,
            test_layout=sorted(set(test_layout)),
            conventions=[],
            environment_hints=environment_hints,
            key_files=sorted(set(manifests)),
        )


__all__ = ["GoDetector"]
