"""Node.js / TypeScript ecosystem detector."""

from __future__ import annotations

import json
import shlex
from typing import Any

import yaml

from ...common.types import CommandConfidence, DetectedCommand
from .base import Detection, RepoFiles

_FRAMEWORKS: dict[str, str] = {
    "react": "React",
    "react-dom": "React",
    "next": "Next.js",
    "vue": "Vue",
    "nuxt": "Nuxt",
    "svelte": "Svelte",
    "@sveltejs/kit": "SvelteKit",
    "express": "Express",
    "fastify": "Fastify",
    "koa": "Koa",
    "@nestjs/core": "NestJS",
    "angular": "Angular",
    "@angular/core": "Angular",
    "jest": "Jest",
    "vitest": "Vitest",
    "mocha": "Mocha",
}

_LOCKFILES = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock")


def _package_json(files: RepoFiles, path: str) -> dict[str, Any]:
    text = files.read(path)
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _dependencies(data: dict[str, Any]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        block = data.get(key)
        if isinstance(block, dict):
            merged.update({str(name): str(version) for name, version in block.items()})
    return merged


def _workspace_globs(files: RepoFiles, data: dict[str, Any]) -> tuple[list[str], str]:
    """Return workspace globs and the manifest that declared them."""
    globs: set[str] = set()
    source = ""
    workspaces = data.get("workspaces")
    if isinstance(workspaces, list):
        globs.update(str(item) for item in workspaces)
        source = source or "package.json workspaces"
    elif isinstance(workspaces, dict):
        packages = workspaces.get("packages")
        if isinstance(packages, list):
            globs.update(str(item) for item in packages)
            source = source or "package.json workspaces"
    text = files.read("pnpm-workspace.yaml")
    if text:
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("packages"), list):
            globs.update(str(item) for item in parsed["packages"])
            source = source or "pnpm-workspace.yaml"
    text = files.read("lerna.json")
    if text:
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("packages"), list):
            globs.update(str(item) for item in parsed["packages"])
            source = source or "lerna.json"
    return sorted(globs), source


def _workspace_command(manager: str, script: str) -> str:
    """Return the recursive workspace script command for ``manager``."""
    if manager == "pnpm":
        return "pnpm -r test" if script == "test" else f"pnpm -r run {script}"
    if manager == "yarn":
        return f"yarn workspaces run {script}"
    if manager == "bun":
        return f"bun run --filter '*' {script}"
    return "npm test --workspaces" if script == "test" else f"npm run {script} --workspaces"


def _package_command(manager: str, path: str, script: str) -> str:
    """Return a script command scoped to a nested package directory."""
    directory = shlex.quote(path.rsplit("/", 1)[0])
    if manager == "pnpm":
        suffix = "test" if script == "test" else f"run {script}"
        return f"pnpm --dir {directory} {suffix}"
    if manager == "yarn":
        suffix = "test" if script == "test" else f"run {script}"
        return f"yarn --cwd {directory} {suffix}"
    if manager == "bun":
        return f"bun --cwd {directory} run {script}"
    suffix = "test" if script == "test" else f"run {script}"
    return f"npm --prefix {directory} {suffix}"


def _manager(files: RepoFiles, data: dict[str, Any]) -> str:
    declared = data.get("packageManager")
    if isinstance(declared, str):
        prefix = declared.split("@", 1)[0].strip()
        if prefix:
            return prefix
    if files.exists("pnpm-workspace.yaml"):
        return "pnpm"
    for lock, manager in (
        ("pnpm-lock.yaml", "pnpm"),
        ("yarn.lock", "yarn"),
        ("bun.lockb", "bun"),
        ("bun.lock", "bun"),
        ("package-lock.json", "npm"),
    ):
        if files.by_name(lock):
            return manager
    return "npm"


def _script_command(manager: str, script: str) -> str:
    if script == "test":
        return f"{manager} test" if manager != "npm" else "npm test"
    return f"{manager} run {script}"


def _scripts(data: dict[str, Any]) -> dict[str, Any]:
    scripts = data.get("scripts")
    return scripts if isinstance(scripts, dict) else {}


def _first_scripts(packages: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Return the root scripts, or the first package that declares any."""
    root = packages.get("package.json")
    if root is not None and _scripts(root):
        return "package.json", _scripts(root)
    for path in sorted(packages):
        scripts = _scripts(packages[path])
        if scripts:
            return path, scripts
    return "package.json", {}


class NodeDetector:
    """Detect Node/TypeScript projects and package.json scripts."""

    name = "node"

    def detect(self, files: RepoFiles) -> Detection:
        """Return Node findings for ``files``."""
        package_paths = files.by_name("package.json")
        packages = {path: _package_json(files, path) for path in package_paths}
        manifests: list[str] = [*package_paths]
        manifests.extend(files.by_name(*_LOCKFILES))
        has_js = any(
            path.endswith((".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte"))
            for path in files.paths
        )
        manifests = sorted(set(manifests))
        if not manifests and not has_js:
            return Detection(ecosystem=self.name)

        root_data = packages.get("package.json", {})
        script_path, scripts = _first_scripts(packages)
        workspace_globs, workspace_source = _workspace_globs(files, root_data)
        workspace_source = workspace_source or "workspace configuration"
        root_scripts = _scripts(root_data)
        dependencies: dict[str, str] = {}
        for data in packages.values():
            dependencies.update(_dependencies(data))
        manager = _manager(files, root_data)
        frameworks = sorted({_FRAMEWORKS[name] for name in dependencies if name in _FRAMEWORKS})
        packages_with: dict[str, list[str]] = {
            script: sorted(path for path, data in packages.items() if script in _scripts(data))
            for script in ("build", "test", "lint", "format")
        }

        def _scoped(path: str, script: str) -> str:
            if path == "package.json":
                return _script_command(manager, script)
            return _package_command(manager, path, script)

        def _script_commands(script: str, confidence: CommandConfidence) -> list[DetectedCommand]:
            commands: list[DetectedCommand] = []
            if script in scripts and (not workspace_globs or script_path == "package.json"):
                commands.append(
                    DetectedCommand(
                        command=_scoped(script_path, script),
                        source=f"{script_path} scripts.{script}",
                        confidence=confidence,
                    )
                )
            if workspace_globs and script not in root_scripts and packages_with[script]:
                commands.append(
                    DetectedCommand(
                        command=_workspace_command(manager, script),
                        source=f"{workspace_source} scripts.{script}",
                        confidence=confidence,
                    )
                )
            if not workspace_globs and len(packages_with[script]) > 1:
                for path in packages_with[script][:20]:
                    commands.append(
                        DetectedCommand(
                            command=_scoped(path, script),
                            source=f"{path} scripts.{script}",
                            confidence=confidence,
                        )
                    )
            return commands

        build_commands = _script_commands("build", CommandConfidence.HIGH)

        test_commands = _script_commands("test", CommandConfidence.HIGH)
        if not test_commands and (
            files.glob("**/*.test.*")
            or files.glob("**/*.spec.*")
            or files.by_name("jest.config.js", "jest.config.ts", "vitest.config.ts")
        ):
            test_commands.append(
                DetectedCommand(
                    command=_script_command(manager, "test"),
                    source="test files found",
                    confidence=CommandConfidence.LOW,
                )
            )

        lint_commands = _script_commands("lint", CommandConfidence.HIGH)
        if not lint_commands and (
            files.by_name(".eslintrc", ".eslintrc.js", ".eslintrc.json")
            or files.glob("**/eslint.config.*")
        ):
            lint_commands.append(
                DetectedCommand(
                    command="npx eslint .",
                    source="eslint config found",
                    confidence=CommandConfidence.MEDIUM,
                )
            )
        lint_commands.extend(_script_commands("format", CommandConfidence.MEDIUM))

        test_layout: list[str] = []
        for directory in ("__tests__", "tests", "test", "spec"):
            if any(f"/{directory}/" in f"/{path}" for path in files.paths):
                test_layout.append(f"{directory}/")
        if files.glob("**/*.test.*"):
            test_layout.append("*.test.*")
        if files.glob("**/*.spec.*"):
            test_layout.append("*.spec.*")

        conventions: list[str] = []
        if files.by_name(".eslintrc", ".eslintrc.js", ".eslintrc.json") or files.glob(
            "**/eslint.config.*"
        ):
            conventions.append("eslint")
        if files.by_name(".prettierrc", ".prettierrc.json", ".prettierrc.js") or files.glob(
            "**/prettier.config.*"
        ):
            conventions.append("prettier")
        if files.by_name("tsconfig.json"):
            conventions.append("typescript")
        if files.by_name("package-lock.json", "yarn.lock", "pnpm-lock.yaml"):
            conventions.append("lockfile")
        if workspace_globs:
            conventions.append("workspaces")

        environment_hints: dict[str, str] = {}
        engines = root_data.get("engines")
        if isinstance(engines, dict) and isinstance(engines.get("node"), str):
            environment_hints["node_version"] = str(engines["node"])
        for version_file in files.by_name(".nvmrc", ".node-version"):
            text = files.read(version_file)
            if text and text.strip():
                environment_hints["node_version"] = text.strip().splitlines()[0].strip()
                break
        environment_hints["package_manager"] = manager
        if workspace_globs:
            environment_hints["workspaces"] = ", ".join(workspace_globs)

        key_files = [*manifests]
        key_files.extend(
            files.by_name(
                "tsconfig.json",
                "jest.config.js",
                "jest.config.ts",
                "vitest.config.ts",
                "eslint.config.js",
                "pnpm-workspace.yaml",
                "lerna.json",
                "turbo.json",
                "nx.json",
            )
        )

        return Detection(
            ecosystem=self.name,
            package_managers=[manager],
            manifests=manifests,
            frameworks=frameworks,
            build_commands=build_commands,
            test_commands=test_commands,
            lint_commands=lint_commands,
            test_layout=sorted(set(test_layout)),
            conventions=sorted(set(conventions)),
            environment_hints=environment_hints,
            key_files=sorted(set(key_files)),
        )


__all__ = ["NodeDetector"]
