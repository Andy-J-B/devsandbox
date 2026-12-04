"""Java ecosystem detector (Maven and Gradle)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence

from ...common.types import CommandConfidence, DetectedCommand
from .base import Detection, RepoFiles

_FRAMEWORKS: dict[str, str] = {
    "android": "Android",
    "jakarta.servlet": "Jakarta EE",
    "junit": "JUnit",
    "kotlin": "Kotlin",
    "ktor": "Ktor",
    "micronaut": "Micronaut",
    "quarkus": "Quarkus",
    "spring-boot": "Spring Boot",
    "spring-web": "Spring",
}

_GRADLE_FRAMEWORKS: tuple[tuple[str, str], ...] = (
    ("org.springframework.boot", "Spring Boot"),
    ("io.quarkus", "Quarkus"),
    ("io.micronaut", "Micronaut"),
    ("io.ktor", "Ktor"),
    ("org.junit", "JUnit"),
    ('kotlin("jvm")', "Kotlin"),
    ("org.jetbrains.kotlin", "Kotlin"),
)

_JVM_TOOLCHAIN_RE = re.compile(r"(?:jvmToolchain|JavaLanguageVersion\.of)\(\s*(\d+)\s*\)")
_JAVA_COMPAT_RE = re.compile(r"sourceCompatibility\s*=\s*(?:JavaVersion\.VERSION_)?['\"]?(\d+)")
_MAVEN_PROPERTY_NAMES = (
    "java.version",
    "maven.compiler.release",
    "maven.compiler.source",
    "maven.compiler.target",
)
_GRADLE_INCLUDE_RE = re.compile(r"include\s*\(?\s*(.+)")
_QUOTED_RE = re.compile(r"""["'](:?[^"']+)["']""")


def _junit_artifacts(text: str | None) -> list[str]:
    return [name for name in _FRAMEWORKS if text and name in text]


def _maven_java_version(files: RepoFiles, poms: Sequence[str]) -> str:
    for path in poms:
        text = files.read(path) or ""
        for name in _MAVEN_PROPERTY_NAMES:
            match = re.search(rf"<{re.escape(name)}>\s*([^<]+?)\s*</{re.escape(name)}>", text)
            if match:
                return match.group(1).strip()
    return ""


def _gradle_java_version(text: str) -> str:
    match = _JVM_TOOLCHAIN_RE.search(text) or _JAVA_COMPAT_RE.search(text)
    return match.group(1) if match else ""


def _gradle_modules(files: RepoFiles) -> list[str]:
    modules: set[str] = set()
    for path in files.by_name("settings.gradle", "settings.gradle.kts"):
        text = files.read(path) or ""
        for match in _GRADLE_INCLUDE_RE.finditer(text):
            for name in _QUOTED_RE.findall(match.group(1)):
                modules.add(name.lstrip(":"))
    return sorted(modules)


def _directory(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


def _in_dir(directory: str, command: str) -> str:
    if not directory:
        return command
    return f"cd {directory} && {command}"


def _wrapper(files: RepoFiles, directory: str, name: str, fallback: str) -> str:
    path = f"{directory}/{name}" if directory else name
    return f"./{name}" if files.exists(path) else fallback


def _maven_modules(files: RepoFiles, poms: Sequence[str]) -> list[str]:
    modules: set[str] = set()
    for path in poms:
        text = files.read(path) or ""
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            continue
        for element in root.iter():
            if element.tag.endswith("module") and element.text:
                modules.add(element.text.strip())
    return sorted(modules)


class JavaDetector:
    """Detect Maven/Gradle projects and their standard commands."""

    name = "java"

    def detect(self, files: RepoFiles) -> Detection:
        """Return Java findings for ``files``."""
        has_java = any(path.endswith((".java", ".kt", ".kts")) for path in files.paths)
        poms = files.by_name("pom.xml")
        gradles = files.by_name("build.gradle", "build.gradle.kts")
        if not poms and not gradles and not has_java:
            return Detection(ecosystem=self.name)

        manifests: list[str] = []
        frameworks: set[str] = set()
        test_commands: list[DetectedCommand] = []
        build_commands: list[DetectedCommand] = []
        lint_commands: list[DetectedCommand] = []
        package_managers: list[str] = []
        environment_hints: dict[str, str] = {}
        key_files: list[str] = []

        if poms:
            manifests.extend(poms)
            package_managers.append("maven")
            full_text = "\n".join(files.read(path) or "" for path in poms)
            artifact_ids: list[str] = []
            for path in poms:
                text = files.read(path) or ""
                try:
                    root = ET.fromstring(text)
                except ET.ParseError:
                    continue
                artifact_ids.extend(
                    element.text or ""
                    for element in root.iter()
                    if element.tag.endswith("artifactId")
                )
            joined = " ".join(artifact_ids)
            for artifact in _junit_artifacts(joined):
                frameworks.add(_FRAMEWORKS[artifact])
            pom_units = ["pom.xml"] if "pom.xml" in poms else list(poms)
            has_lint = "checkstyle" in full_text or "spotless" in full_text
            for path in pom_units:
                directory = _directory(path)
                mvn = _wrapper(files, directory, "mvnw", "mvn")
                test_commands.append(
                    DetectedCommand(
                        command=_in_dir(directory, f"{mvn} test"),
                        source=f"{path} found",
                        confidence=CommandConfidence.HIGH,
                    )
                )
                build_commands.append(
                    DetectedCommand(
                        command=_in_dir(directory, f"{mvn} package"),
                        source=f"{path} found",
                        confidence=CommandConfidence.HIGH,
                    )
                )
                if has_lint:
                    lint_commands.append(
                        DetectedCommand(
                            command=_in_dir(directory, f"{mvn} verify"),
                            source="pom.xml lint plugin found",
                            confidence=CommandConfidence.MEDIUM,
                        )
                    )
            version = _maven_java_version(files, poms)
            if version:
                environment_hints["java_version"] = version
            modules = _maven_modules(files, poms)
            if modules:
                environment_hints["maven_modules"] = ", ".join(modules)
            key_files.extend(poms)

        if gradles:
            manifests.extend(gradles)
            package_managers.append("gradle")
            text = "\n".join(files.read(path) or "" for path in gradles)
            for marker, framework in _GRADLE_FRAMEWORKS:
                if marker in text:
                    frameworks.add(framework)
            has_lint = any(marker in text for marker in ("checkstyle", "spotless", "ktlint"))
            gradle_units = (
                [next(path for path in gradles if "/" not in path)]
                if any("/" not in path for path in gradles)
                else list(gradles)
            )
            for path in gradle_units:
                directory = _directory(path)
                command = _wrapper(files, directory, "gradlew", "gradle")
                test_commands.append(
                    DetectedCommand(
                        command=_in_dir(directory, f"{command} test"),
                        source=f"{path} found",
                        confidence=CommandConfidence.HIGH,
                    )
                )
                build_commands.append(
                    DetectedCommand(
                        command=_in_dir(directory, f"{command} build"),
                        source=f"{path} found",
                        confidence=CommandConfidence.HIGH,
                    )
                )
                if has_lint:
                    lint_commands.append(
                        DetectedCommand(
                            command=_in_dir(directory, f"{command} check"),
                            source=f"{path} lint plugin found",
                            confidence=CommandConfidence.MEDIUM,
                        )
                    )
            version = _gradle_java_version(text)
            if version:
                environment_hints.setdefault("java_version", version)
            modules = _gradle_modules(files)
            if modules:
                environment_hints["gradle_modules"] = ", ".join(modules)
            key_files.extend(files.by_name("settings.gradle", "settings.gradle.kts"))
            key_files.extend(gradles)

        test_layout: list[str] = []
        if any(path.startswith("src/test/java/") for path in files.paths):
            test_layout.append("src/test/java/")
        if any(path.startswith("src/test/kotlin/") for path in files.paths):
            test_layout.append("src/test/kotlin/")

        conventions: list[str] = []
        if files.by_name("checkstyle.xml"):
            conventions.append("checkstyle")
        if files.by_name(".editorconfig"):
            conventions.append("editorconfig")
        if files.find("mvnw"):
            conventions.append("maven-wrapper")
        if files.find("gradlew"):
            conventions.append("gradle-wrapper")

        if package_managers:
            environment_hints["package_manager"] = sorted(set(package_managers))[0]

        key_files.extend(files.by_name("checkstyle.xml"))
        key_files.extend(files.find("mvnw", "gradlew"))

        return Detection(
            ecosystem=self.name,
            package_managers=sorted(set(package_managers)),
            manifests=sorted(set(manifests)),
            frameworks=sorted(frameworks),
            build_commands=build_commands,
            test_commands=test_commands,
            lint_commands=lint_commands,
            test_layout=test_layout,
            conventions=conventions,
            environment_hints=environment_hints,
            key_files=sorted(set(key_files)),
        )


__all__ = ["JavaDetector"]
