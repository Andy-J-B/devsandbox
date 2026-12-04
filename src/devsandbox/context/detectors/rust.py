"""Rust ecosystem detector."""

from __future__ import annotations

import shlex
import tomllib
from typing import Any

from ...common.types import CommandConfidence, DetectedCommand
from .base import Detection, RepoFiles

_FRAMEWORKS: dict[str, str] = {
    "actix-web": "Actix Web",
    "axum": "Axum",
    "diesel": "Diesel",
    "poem": "Poem",
    "rocket": "Rocket",
    "salvo": "Salvo",
    "sea-orm": "SeaORM",
    "serde": "Serde",
    "sqlx": "SQLx",
    "tide": "Tide",
    "tokio": "Tokio",
    "tonic": "gRPC",
    "tower-http": "Tower",
    "warp": "Warp",
}


def _workspace(data: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return ``(is_workspace, members)`` for a parsed Cargo manifest."""
    workspace = data.get("workspace")
    if not isinstance(workspace, dict):
        return False, []
    members = workspace.get("members")
    if not isinstance(members, list):
        return True, []
    return True, sorted(str(member) for member in members)


def _toolchain_channel(files: RepoFiles, path: str) -> str:
    """Return the pinned Rust channel from a toolchain file."""
    text = files.read(path)
    if not text:
        return ""
    if path.endswith(".toml"):
        try:
            data = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, ValueError):
            return ""
        toolchain = data.get("toolchain")
        if isinstance(toolchain, dict):
            channel = toolchain.get("channel")
            if isinstance(channel, str):
                return channel.strip()
        return ""
    return text.strip().splitlines()[0].strip()


def _cargo(files: RepoFiles, path: str) -> dict[str, Any]:
    text = files.read(path)
    if not text:
        return {}
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class RustDetector:
    """Detect Cargo workspaces and standard Cargo commands."""

    name = "rust"

    def detect(self, files: RepoFiles) -> Detection:
        """Return Rust findings for ``files``."""
        has_rust = any(path.endswith(".rs") for path in files.paths)
        cargo_paths = files.by_name("Cargo.toml")
        if not cargo_paths and not has_rust:
            return Detection(ecosystem=self.name)

        manifests: list[str] = [*cargo_paths, *files.by_name("Cargo.lock")]
        dependencies: dict[str, Any] = {}
        members: list[str] = []
        parsed: list[tuple[str, dict[str, Any]]] = []
        workspace_roots: list[tuple[str, str]] = []
        for path in cargo_paths:
            data = _cargo(files, path)
            parsed.append((path, data))
            for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                block = data.get(key)
                if isinstance(block, dict):
                    dependencies.update(block)
            workspace = data.get("workspace")
            if isinstance(workspace, dict):
                if isinstance(workspace.get("dependencies"), dict):
                    dependencies.update(workspace["dependencies"])
                _found, found_members = _workspace(data)
                members.extend(found_members)
                directory = path.rsplit("/", 1)[0] if "/" in path else ""
                workspace_roots.append((directory, path))
        frameworks = sorted({_FRAMEWORKS[name] for name in dependencies if name in _FRAMEWORKS})

        units: list[tuple[str, bool, str]] = [
            (directory, True, path) for directory, path in workspace_roots
        ]
        if "Cargo.toml" in cargo_paths and not any(
            path == "Cargo.toml" for _, path in workspace_roots
        ):
            units.append(("", False, "Cargo.toml"))
        if not units:
            units = [(path.rsplit("/", 1)[0], False, path) for path, _data in parsed if "/" in path]
        if not units:
            units = [("", False, "Cargo.toml")]

        def _in_dir(directory: str, command: str) -> str:
            if not directory:
                return command
            return f"cd {shlex.quote(directory)} && {command}"

        test_commands: list[DetectedCommand] = []
        build_commands: list[DetectedCommand] = []
        lint_commands: list[DetectedCommand] = []
        for directory, is_workspace, manifest in dict.fromkeys(units):
            scope = " --workspace" if is_workspace else ""
            source = f"{manifest} workspace" if is_workspace else f"{manifest} found"
            test_commands.append(
                DetectedCommand(
                    command=_in_dir(directory, f"cargo test{scope}"),
                    source=source,
                    confidence=CommandConfidence.HIGH,
                )
            )
            build_commands.append(
                DetectedCommand(
                    command=_in_dir(directory, f"cargo build{scope}"),
                    source=source,
                    confidence=CommandConfidence.HIGH,
                )
            )
            lint_commands.append(
                DetectedCommand(
                    command=_in_dir(directory, f"cargo clippy{scope} -- -D warnings"),
                    source=source,
                    confidence=CommandConfidence.MEDIUM,
                )
            )

        test_layout: list[str] = []
        if any(path.startswith("tests/") or "/tests/" in path for path in files.paths):
            test_layout.append("tests/")
        if files.glob("**/benches/*.rs"):
            test_layout.append("benches/")

        environment_hints: dict[str, str] = {}
        for name in files.by_name("rust-toolchain", "rust-toolchain.toml"):
            channel = _toolchain_channel(files, name)
            if channel:
                environment_hints["rust_version"] = channel
                break
        if members:
            environment_hints["cargo_workspace"] = ", ".join(members)

        conventions: list[str] = []
        if files.by_name("rustfmt.toml", ".rustfmt.toml"):
            conventions.append("rustfmt")
        if files.by_name("clippy.toml", ".clippy.toml"):
            conventions.append("clippy")

        return Detection(
            ecosystem=self.name,
            package_managers=["cargo"] if manifests else [],
            manifests=sorted(manifests),
            frameworks=frameworks,
            build_commands=build_commands,
            test_commands=test_commands,
            lint_commands=lint_commands,
            test_layout=test_layout,
            conventions=conventions,
            environment_hints=environment_hints,
            key_files=sorted(manifests),
        )


__all__ = ["RustDetector"]
